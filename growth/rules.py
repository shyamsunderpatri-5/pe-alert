"""The 28 rules, the hard filters and the red flags.

Each rule returns {id, cat, name, status, frac, reason}:
  status PASS / WARN / FAIL  -> scored (frac of the rule's points: PASS 1.0 unless stated, WARN 0.5, FAIL 0)
  status NA                  -> data missing: left out of the score, counts against coverage
  status SKIP                -> rule does not apply to this company (e.g. Rule of 40 for a profitable company):
                                left out of the score AND of coverage
"""

from __future__ import annotations

import math
from datetime import date, timedelta

PASS, WARN, FAIL, NA, SKIP = "PASS", "WARN", "FAIL", "NA", "SKIP"

NAMES = {
    "r1": "Revenue CAGR 3 yr", "r2": "Last 4Q revenue YoY", "r3": "Growth steady / accelerating",
    "r4": "Down quarters (last 8)", "r5": "Operating leverage",
    "r6": "Industry growth", "r7": "Gaining share vs industry", "r8": "Demand proof",
    "r9": "Structural tailwind", "r10": "Runway vs addressable market (judgement)",
    "r11": "Gross margin", "r12": "Operating margin trend", "r13": "ROCE / ROE",
    "r14": "Loss-maker: Rule of 40 / losses shrinking / runway", "r15": "Operating cash flow",
    "r16": "Receivables & inventory vs revenue",
    "r17": "Debt / Equity", "r18": "Interest coverage", "r19": "Share count growth",
    "r20": "Promoter / insider holding", "r21": "Insider buying / selling", "r22": "Institutional holding trend",
    "r23": "Red flags",
    "r24": "PEG", "r25": "EV/Sales vs peers (loss-makers)", "r26": "Own valuation range",
    "r27": "Relative strength 6m & 12m", "r28": "Price vs 200-day average",
}
CAT = {}
for _c, _ids in {"growth": "r1 r2 r3 r4 r5", "demand": "r6 r7 r8 r9 r10", "quality": "r11 r12 r13 r14 r15 r16",
                 "balance": "r17 r18 r19", "management": "r20 r21 r22 r23", "valuation": "r24 r25 r26",
                 "momentum": "r27 r28"}.items():
    for _i in _ids.split():
        CAT[_i] = _c


def _r(rid: str, status: str, reason: str, frac: float | None = None) -> dict:
    if frac is None:
        frac = {PASS: 1.0, WARN: 0.5, FAIL: 0.0}.get(status)
    return {"id": rid, "cat": CAT[rid], "name": NAMES[rid], "status": status, "frac": frac, "reason": reason}


def _p(v, d=0) -> str:
    return "N/A" if v is None else f"{v:.{d}f}%"


def _x(v, d=1) -> str:
    if v is None:
        return "N/A"
    return "∞" if math.isinf(v) else f"{v:.{d}f}"


def _manual_ok(entry: dict | None, as_of: str) -> bool:
    """Manual inputs only count from their own as_of date (point-in-time for the backtest too)."""
    return bool(entry) and str(entry.get("as_of", "9999"))[:10] <= as_of


# ---------------------------------------------------------------------------------------------------------------
def evaluate(m: dict, info: dict, ctx: dict, cfg: dict) -> list[dict]:
    """m: metrics; info: {market, sector, sector_cfg}; ctx: cross-sectional {sector_growth, sector_gm, ...}."""
    R = cfg["rules"]
    mkt, sector, scfg = info["market"], info.get("sector"), info.get("sector_cfg") or {}
    financial = bool(scfg.get("financial"))
    loss = m.get("loss_making")
    growth = m["cagr3"] if m.get("cagr3") is not None else m.get("ttm_yoy")
    man = m.get("manual") or {}
    out = []

    # A. Growth -------------------------------------------------------------------------------------------------
    c = m.get("cagr3")
    basis = f" ({m.get('cagr3_basis')})" if m.get("cagr3_basis") else ""
    if c is None:
        out.append(_r("r1", NA, "not enough history for a 3-yr CAGR"))
    elif c >= R["r1_cagr3_strong"]:
        out.append(_r("r1", PASS, f"{c:.0f}%/yr{basis} — strong"))
    elif c >= R["r1_cagr3_good"]:
        out.append(_r("r1", PASS, f"{c:.0f}%/yr{basis} — good", 0.8))
    elif c >= R["r1_cagr3_fail_below"]:
        out.append(_r("r1", WARN, f"{c:.0f}%/yr{basis} — below 20%"))
    else:
        out.append(_r("r1", FAIL, f"{c:.0f}%/yr{basis} — under {R['r1_cagr3_fail_below']}%"))

    t = m.get("ttm_yoy")
    if t is None:
        out.append(_r("r2", NA, "last 4 quarters not available"))
    elif t >= R["r2_ttm_yoy_min"]:
        out.append(_r("r2", PASS, f"last 4Q revenue {t:+.0f}% YoY"))
    elif t >= 15:
        out.append(_r("r2", WARN, f"last 4Q revenue {t:+.0f}% YoY (< {R['r2_ttm_yoy_min']}%)"))
    else:
        out.append(_r("r2", FAIL, f"last 4Q revenue {t:+.0f}% YoY"))

    s = m.get("slowdown_pp")
    if s is None:
        out.append(_r("r3", NA, "fewer than 4 quarters of YoY growth"))
    else:
        q = ", ".join(f"{g:+.0f}%" for g in m["yoy_q"][-4:])
        if s <= R["r3_max_slowdown_pp"]:
            out.append(_r("r3", PASS, f"{m['trend']} (quarterly YoY {q})"))
        elif s <= 2 * R["r3_max_slowdown_pp"]:
            out.append(_r("r3", WARN, f"slowing {s:.0f} pp (quarterly YoY {q})"))
        else:
            out.append(_r("r3", FAIL, f"sharp slowdown {s:.0f} pp (quarterly YoY {q})"))

    dq = m.get("down_quarters")
    if dq is None:
        out.append(_r("r4", NA, "fewer than 6 quarters of YoY growth"))
    elif dq <= R["r4_max_down_quarters"]:
        out.append(_r("r4", PASS, f"{dq} down quarter(s) of last {len(m['yoy_q'])}"))
    elif dq == R["r4_max_down_quarters"] + 1:
        out.append(_r("r4", WARN, f"{dq} down quarters of last {len(m['yoy_q'])}"))
    else:
        out.append(_r("r4", FAIL, f"{dq} down quarters of last {len(m['yoy_q'])}"))

    eg, pg, rg = m.get("ebitda_growth"), m.get("pat_growth"), m.get("ttm_yoy")
    if rg is None:
        out.append(_r("r5", NA, "revenue growth not available"))
    elif m.get("ebitda_turned_positive"):
        out.append(_r("r5", PASS, "EBITDA turned positive"))
    else:
        g, lbl = (eg, "EBITDA") if eg is not None else (pg, "PAT")
        if g is None:
            out.append(_r("r5", NA, "EBITDA/PAT growth not available"))
        elif g > rg + R["r5_leverage_margin_pp"]:
            out.append(_r("r5", PASS, f"{lbl} {g:+.0f}% vs revenue {rg:+.0f}%"))
        elif g > rg - 5:
            out.append(_r("r5", WARN, f"{lbl} {g:+.0f}% ≈ revenue {rg:+.0f}%"))
        else:
            out.append(_r("r5", FAIL, f"{lbl} {g:+.0f}% lags revenue {rg:+.0f}%"))

    # B. Market & demand ------------------------------------------------------------------------------------------
    sg = (ctx.get("sector_growth") or {}).get(sector)
    if not sector or sg is None or sg.get("n", 0) < R["r6_min_sector_peers"]:
        n = sg.get("n", 0) if sg else 0
        out.append(_r("r6", NA, f"sector unknown or too few peers in universe (n={n})"))
    else:
        med = sg["median"]
        lbl = f"{sector} median growth {med:.0f}%/yr (n={sg['n']}, our universe)"
        st = PASS if med >= R["r6_industry_growth_min"] else (WARN if med >= R["r6_industry_growth_min"] - 4 else FAIL)
        out.append(_r("r6", st, lbl))
    if sg is None or growth is None or sg.get("n", 0) < R["r6_min_sector_peers"]:
        out.append(_r("r7", NA, "industry growth or company growth not available"))
    else:
        gap = growth - sg["median"]
        st = PASS if gap >= R["r7_share_gain_min_pp"] else (WARN if gap >= -5 else FAIL)
        out.append(_r("r7", st, f"{'gaining' if gap >= 0 else 'losing'} share vs industry ({gap:+.0f} pp)"))

    dtype = scfg.get("demand", "none")
    as_of = m["as_of"]
    if dtype == "order_book":
        ob = man.get("order_book") if _manual_ok(man.get("order_book"), as_of) else None
        src = "manual"
        if not ob and m.get("order_book"):
            ob, src = m["order_book"], "NSE filing"
        rev = m.get("revenue_ttm")
        if not ob or not ob.get("value") or not rev:
            out.append(_r("r8", NA, "order book not available (add to manual_inputs.yaml)"))
        else:
            x = ob["value"] / rev
            infl = ob.get("inflow_growth")
            txt = f"order book {x:.1f}× revenue" + (f", inflow {infl:+.0f}%" if infl is not None else ", inflow N/A") + \
                f" ({src}, {str(ob.get('date') or ob.get('as_of'))[:10]})"
            if x >= R["r8_order_book_min_x"] and (infl or 0) > 0:
                out.append(_r("r8", PASS, txt))
            elif x >= R["r8_order_book_min_x"] * 0.75:
                out.append(_r("r8", WARN, txt))
            else:
                out.append(_r("r8", FAIL, txt))
    elif dtype == "saas":
        sa = man.get("saas") if _manual_ok(man.get("saas"), as_of) else None
        if not sa or (sa.get("nrr") is None and sa.get("customer_growth") is None):
            out.append(_r("r8", NA, "NRR / customer count not available (add to manual_inputs.yaml)"))
        else:
            ok_nrr = sa.get("nrr") is not None and sa["nrr"] >= R["r8_nrr_min"]
            ok_c = (sa.get("customer_growth") or 0) > 0
            txt = f"NRR {sa.get('nrr', 'N/A')}%, customers {sa.get('customer_growth', 'N/A')}% YoY (manual)"
            out.append(_r("r8", PASS if ok_nrr and ok_c else (WARN if ok_nrr or ok_c else FAIL), txt))
    elif dtype == "consumer":
        co = man.get("consumer") if _manual_ok(man.get("consumer"), as_of) else None
        if not co or co.get("volume_growth") is None:
            out.append(_r("r8", NA, "volume growth not available (add to manual_inputs.yaml)"))
        else:
            v = co["volume_growth"]
            out.append(_r("r8", PASS if v > 5 else (WARN if v > 0 else FAIL), f"volume growth {v:+.0f}% (manual)"))
    else:
        out.append(_r("r8", SKIP, "no sector-specific demand proof defined"))

    tw = scfg.get("tailwind")
    if not sector:
        out.append(_r("r9", NA, "sector unknown"))
    else:
        out.append(_r("r9", PASS if tw else WARN, f"tailwind: {tw}" if tw else "no structural tailwind tag"))

    tam = man.get("tam") if _manual_ok(man.get("tam"), as_of) else None
    if not tam or not tam.get("value") or not m.get("mcap"):
        out.append(_r("r10", NA, "addressable market not set (judgement field in manual_inputs.yaml)"))
    else:
        ratio = m["mcap"] / tam["value"]
        st = PASS if ratio <= R["r10_runway_max_mcap_to_tam"] else (WARN if ratio <= 0.25 else FAIL)
        out.append(_r("r10", st, f"m-cap is {ratio * 100:.0f}% of addressable market (judgement)"))

    # C. Quality --------------------------------------------------------------------------------------------------
    gm, gm0 = m.get("gm"), m.get("gm_prev")
    if financial:
        out.append(_r("r11", SKIP, "financial company"))
    elif gm is None:
        out.append(_r("r11", NA, "gross margin not reported"))
    else:
        smed = ((ctx.get("sector_gm") or {}).get(sector) or {}).get("median")
        stable = gm0 is None or gm - gm0 >= -R["r11_gm_drop_max_pp"]
        trend = "" if gm0 is None else (" ↑" if gm > gm0 + 0.5 else (" ↓" if gm < gm0 - 0.5 else " →"))
        txt = f"gross margin {gm:.0f}%{trend}" + (f" (sector median {smed:.0f}%)" if smed is not None else "")
        high = smed is None or gm >= smed
        out.append(_r("r11", PASS if high and stable else (WARN if high or stable else FAIL), txt))

    om, om0 = m.get("opm"), m.get("opm_prev")
    if om is None or om0 is None:
        out.append(_r("r12", NA, "operating margin trend not available"))
    else:
        d = om - om0
        out.append(_r("r12", PASS if d >= 0 else (WARN if d >= -2 else FAIL), f"operating margin {om0:.0f}% → {om:.0f}%"))

    if loss is None:
        out.append(_r("r13", NA, "profit not available"))
    elif loss:
        out.append(_r("r13", SKIP, "loss-making (see Rule of 40)"))
    else:
        v, lbl = (m.get("roe"), "ROE") if financial else (m.get("roce"), "ROCE")
        if v is None:
            out.append(_r("r13", NA, f"{lbl} not available (no balance sheet)"))
        else:
            st = PASS if v >= R["r13_roce_min"] else (WARN if v >= R["r13_roce_min"] - 5 else FAIL)
            out.append(_r("r13", st, f"{lbl} {v:.0f}%"))

    if loss is None:
        out.append(_r("r14", NA, "profit not available"))
    elif not loss:
        out.append(_r("r14", SKIP, "profitable"))
    else:
        checks = [(m.get("rule40"), lambda v: v >= R["r14_rule_of_40"], f"Rule of 40 = {_x(m.get('rule40'), 0)}"),
                  (m.get("loss_shrinking_q"), lambda v: v >= R["r14_shrinking_quarters"],
                   f"losses shrinking {m.get('loss_shrinking_q')} quarters"),
                  (m.get("runway_months"), lambda v: v >= R["r14_min_runway_months"],
                   f"cash runway {_x(m.get('runway_months'), 0)} months")]
        known = [(v, f, t) for v, f, t in checks if v is not None]
        if len(known) < 2:
            out.append(_r("r14", NA, "not enough data for loss-maker checks"))
        else:
            ok = sum(1 for v, f, _t in known if f(v))
            txt = "; ".join(t for _v, _f, t in known)
            out.append(_r("r14", PASS if ok == len(known) else (WARN if ok >= len(known) - 1 else FAIL), txt))

    ocf, ocf0, op = m.get("ocf"), m.get("ocf_prev"), m.get("ocf_pat")
    if ocf is None:
        out.append(_r("r15", NA, "cash flow not available"))
    else:
        improving = ocf0 is not None and ocf > ocf0
        txt = f"OCF {'positive' if ocf > 0 else 'negative'}" + (f", OCF/PAT {op:.2f}" if op is not None else "") + \
            (" ↑" if improving else "")
        if ocf > 0 and (op is None or op >= R["r15_ocf_pat_min"]):
            out.append(_r("r15", PASS, txt))
        elif ocf > 0 or improving:
            out.append(_r("r15", WARN, txt))
        else:
            out.append(_r("r15", FAIL, txt))

    rg_, ig = m.get("rec_growth"), m.get("inv_growth")
    if rg is None or (rg_ is None and ig is None):
        out.append(_r("r16", NA, "receivables/inventory history not available"))
    else:
        worst = max(v for v in (rg_, ig) if v is not None)
        gap = worst - rg
        txt = f"receivables {_p(rg_)} / inventory {_p(ig)} vs revenue {rg:+.0f}%"
        st = PASS if gap <= R["r16_wc_gap_max_pp"] else (WARN if gap <= 2 * R["r16_wc_gap_max_pp"] else FAIL)
        out.append(_r("r16", st, txt))

    # D. Balance sheet & dilution ----------------------------------------------------------------------------------
    de = m.get("de")
    if financial:
        out.append(_r("r17", SKIP, "financial company (leverage is the business)"))
    elif de is None:
        out.append(_r("r17", NA, "debt/equity not available"))
    else:
        st = PASS if de < R["r17_de_good"] else (WARN if de <= R["r17_de_warn"] else FAIL)
        out.append(_r("r17", st, f"D/E {_x(de, 2)}"))

    icr = m.get("icr")
    if financial:
        out.append(_r("r18", SKIP, "financial company"))
    elif icr is None:
        out.append(_r("r18", NA, "interest cover not available"))
    elif math.isinf(icr):
        out.append(_r("r18", PASS, "no meaningful interest cost"))
    else:
        st = PASS if icr > R["r18_icr_min"] else (WARN if icr >= 2 else FAIL)
        out.append(_r("r18", st, f"interest cover {icr:.1f}×"))

    sgw = m.get("share_growth")
    if sgw is None:
        out.append(_r("r19", NA, "share count history not available"))
    else:
        st = PASS if sgw < R["r19_dilution_max"] else (WARN if sgw <= 2 * R["r19_dilution_max"] else FAIL)
        out.append(_r("r19", st, f"share count {sgw:+.1f}%/yr"))

    # E. Management & smart money ----------------------------------------------------------------------------------
    if mkt == "IN":
        pr, pl = m.get("promoter"), m.get("pledged")
        if pr is None:
            out.append(_r("r20", NA, "shareholding not available"))
        elif pl:
            out.append(_r("r20", FAIL, f"promoter {pr:.0f}%, shares PLEDGED"))
        else:
            pl_txt = "no pledge" if pl is False else "pledge N/A"
            st = PASS if pr >= R["r20_promoter_min_in"] and pl is False else (WARN if pr >= 25 else FAIL)
            out.append(_r("r20", st, f"promoter {pr:.0f}%, {pl_txt}"))
        pc = m.get("promoter_change")
        if pc is None:
            out.append(_r("r21", NA, "promoter holding trend not available"))
        else:
            st = PASS if pc >= -0.5 else (WARN if pc >= -3 else FAIL)
            out.append(_r("r21", st, f"promoter holding {pc:+.1f} pp in 12 months" +
                          (" (no heavy selling)" if st == PASS else "")))
    else:
        ip = m.get("insider_pct")
        if ip is None:
            out.append(_r("r20", NA, "insider ownership not available"))
        else:
            st = PASS if ip >= R["r20_insider_min_us"] else (WARN if ip >= 1 else FAIL)
            out.append(_r("r20", st, f"insiders hold ~{ip:.1f}% (Form 4, approximate)"))
        nv, mc = m.get("insider_net_value"), m.get("mcap")
        if nv is None or not mc:
            out.append(_r("r21", NA, "Form 4 insider trades not checked"))
        elif nv > 0:
            out.append(_r("r21", PASS, f"insiders net buyers (${nv / 1e6:,.1f}M in 12 months)"))
        else:
            pct = -nv / mc * 100
            st = PASS if pct <= R["r21_heavy_sell_pct_mcap"] else FAIL
            out.append(_r("r21", st, f"insiders net sold {pct:.2f}% of m-cap in 12 months" +
                          (" (no heavy selling)" if st == PASS else " — heavy selling")))
    ir = m.get("inst_rising_q")
    if ir is None:
        what = "MF/FII holding history" if mkt == "IN" else "institutional (13F) holding history"
        out.append(_r("r22", NA, f"{what} not available"))
    else:
        lbl = "MF+FII" if mkt == "IN" else "institutional"
        if ir >= R["r22_rising_quarters"]:
            out.append(_r("r22", PASS, f"{lbl} holding ↑ {ir} quarters"))
        elif (m.get("inst_trend") or 0) >= 0:
            out.append(_r("r22", WARN, f"{lbl} holding flat/mixed ({m.get('inst_trend'):+.1f} pp)"))
        else:
            out.append(_r("r22", FAIL, f"{lbl} holding falling ({m.get('inst_trend'):+.1f} pp)"))
    flags = info.get("red_flags")
    if flags is None:
        out.append(_r("r23", NA, "filings/announcements not checked"))
    elif flags:
        out.append(_r("r23", FAIL, "; ".join(f["text"] for f in flags)[:300]))
    else:
        out.append(_r("r23", PASS, "none found in filings/announcements (12 months)"))

    # F. Valuation --------------------------------------------------------------------------------------------------
    if loss:
        out.append(_r("r24", SKIP, "loss-making"))
    elif m.get("peg") is None:
        why = "P/E N/A" if m.get("pe") is None else "earnings not growing"
        st = FAIL if m.get("pe") is not None and (m.get("peg_growth") or 0) <= 0 else NA
        out.append(_r("r24", st, f"PEG N/A ({why})"))
    else:
        p = m["peg"]
        st = PASS if p < R["r24_peg_good"] else (WARN if p <= R["r24_peg_warn"] else FAIL)
        basis = f" on {m['peg_basis']} {m['peg_growth']:.0f}%" if m.get("peg_basis") else ""
        out.append(_r("r24", st, f"P/E {m['pe']:.0f}, PEG {p:.1f}{basis}"))
    if not loss:
        out.append(_r("r25", SKIP, "profitable (PEG used)"))
    else:
        evs = m.get("ev_sales")
        med = ((ctx.get("sector_ev_sales") or {}).get(sector) or {}).get("median")
        if evs is None or med is None:
            out.append(_r("r25", NA, "EV/Sales or sector peers not available"))
        else:
            ratio = evs / med if med > 0 else float("inf")
            st = PASS if ratio <= 1.0 else (WARN if ratio <= R["r25_ev_sales_vs_peer_max"] else FAIL)
            out.append(_r("r25", st, f"EV/Sales {evs:.1f} vs sector median {med:.1f}, growth {_p(growth)}"))
    pr_ = m.get("ps_pct_rank")
    if pr_ is None:
        out.append(_r("r26", NA, f"not enough valuation history (n={m.get('ps_hist_n', 0)})"))
    else:
        st = PASS if pr_ < 70 else (WARN if pr_ < R["r26_range_top_pct"] else FAIL)
        out.append(_r("r26", st, f"P/S at {pr_:.0f}th percentile of its own 5-yr range"))

    # G. Price strength -----------------------------------------------------------------------------------------------
    rs = (ctx.get("rs_rank") or {}).get(info.get("key"))
    if not rs or rs.get("r6") is None or rs.get("r12") is None:
        out.append(_r("r27", NA, "relative strength not available"))
    else:
        top = 100 - R["r27_rs_top_pct"]
        hits = sum(1 for k in ("r6", "r12") if rs[k] >= top)
        txt = f"RS percentile 6m {rs['r6']:.0f}, 12m {rs['r12']:.0f} vs index ({_p(m.get('rs_6m'))}/{_p(m.get('rs_12m'))})"
        out.append(_r("r27", PASS if hits == 2 else (WARN if hits == 1 else FAIL), txt))
    a = m.get("above_200dma")
    if a is None:
        out.append(_r("r28", NA, "fewer than 200 days of prices"))
    elif a > R["r28_max_above_200dma"]:
        out.append(_r("r28", FAIL, f"overheated: {a:.0f}% above 200-DMA"))
    elif a >= 0:
        out.append(_r("r28", PASS, f"{a:.0f}% above 200-DMA (not overheated)"))
    else:
        out.append(_r("r28", WARN, f"{-a:.0f}% below 200-DMA"))
    return out


# ---------------------------------------------------------------------------------------------------------------
RED_FLAG_TYPES = {
    "auditor_resignation": "auditor resigned", "auditor_change": "auditor changed",
    "qualified_opinion": "qualified/adverse audit opinion", "restatement": "restatement / non-reliance",
    "regulatory_action": "SEBI/SEC action", "going_concern": "going-concern doubt", "late_filing": "late filing (NT)",
}


def red_flags(view: dict, as_of: date, cfg: dict, checked: bool) -> list[dict] | None:
    """Red flags in the last 12 months (equity raises: more than the allowed count). None = never checked."""
    if not checked:
        return None
    since = (as_of - timedelta(days=365)).isoformat()
    out, raises = [], []
    for e in view.get("events") or []:
        if str(e.get("date"))[:10] < since:
            continue
        if e["type"] in RED_FLAG_TYPES:
            out.append({"type": e["type"], "date": e["date"],
                        "text": f"{RED_FLAG_TYPES[e['type']]} ({str(e['date'])[:10]})", "url": e.get("url")})
        elif e["type"] == "equity_raise":
            raises.append(e)
    if len(raises) > cfg["rules"]["r23_max_equity_raises_12m"]:
        out.append({"type": "equity_raises", "date": raises[-1]["date"],
                    "text": f"{len(raises)} equity raises in 12 months", "url": raises[-1].get("url")})
    return out


def hard_filters(m: dict, view: dict, info: dict, cfg: dict, as_of: date) -> tuple[list[str], list[str]]:
    """(failed, unknown) hard filters. Failed -> removed regardless of score. Unknown -> lowers confidence."""
    H = cfg["hard_filters"]
    failed, unknown = [], []
    financial = bool((info.get("sector_cfg") or {}).get("financial"))
    ev = view.get("events") or []
    if any(e["type"] == "going_concern" for e in ev):
        failed.append("going-concern warning")
    elif not info.get("events_checked"):
        unknown.append("going concern")
    if info["market"] == "IN":
        if m.get("pledged"):
            failed.append("promoter shares pledged")
        elif m.get("pledged") is None:
            unknown.append("promoter pledge")
    since = (as_of - timedelta(days=30 * H["auditor_resignation_months"])).isoformat()
    if any(e["type"] == "auditor_resignation" and str(e["date"])[:10] >= since for e in ev):
        failed.append("auditor resigned in last 12 months")
    elif not info.get("events_checked"):
        unknown.append("auditor resignation")
    if not financial:
        if m.get("de") is None:
            unknown.append("debt/equity")
        elif m["de"] > H["max_debt_equity"]:
            failed.append(f"D/E {_x(m['de'], 1)} > {H['max_debt_equity']}")
    if m.get("share_growth") is None:
        unknown.append("share count growth")
    elif m["share_growth"] > H["max_share_growth"]:
        failed.append(f"share count +{m['share_growth']:.0f}%/yr")
    hy = m.get("history_years")
    if hy is None or hy < H["min_history_years"] - 0.1:
        failed.append(f"under {H['min_history_years']} years of financial history ({_x(hy, 1)} yrs)")
    return failed, unknown


def step_check(m: dict, view: dict, as_of: date, cfg: dict, checked: bool) -> dict | None:
    """A one-quarter revenue jump >= alert.step_jump_max_pct: look in the company's own NSE announcements (only those
    public at `as_of`) for the cause. acquisition -> inorganic, blocked; only order wins -> likely organic, needs the
    user's OK; nothing found / not checked -> unclear, ask. None = no step change."""
    S = cfg["alert"]
    lim, jump, q = S.get("step_jump_max_pct"), m.get("step_jump"), m.get("step_quarter")
    if lim is None or jump is None or jump < lim or not q:
        return None
    qe = date.fromisoformat(q)
    acq_from = (qe - timedelta(days=S.get("step_acq_lookback_days", 365))).isoformat()
    ord_from = (qe - timedelta(days=S.get("step_order_lookback_days", 540))).isoformat()
    until = min(qe + timedelta(days=S.get("step_after_days", 75)), as_of).isoformat()
    ev = view.get("events") or []
    acq = [e for e in ev if e["type"] == "acquisition" and acq_from <= str(e["date"])[:10] <= until]
    orders = [e for e in ev if e["type"] == "order_win" and ord_from <= str(e["date"])[:10] <= until]
    internal = [e for e in ev if e["type"] == "internal_merger" and acq_from <= str(e["date"])[:10] <= until]
    status = ("acquisition" if acq else "unclear" if internal else "orders" if orders else "unclear")
    shown = acq or (internal + orders) or orders
    evidence = [{"date": str(e["date"])[:10], "type": e["type"], "text": e.get("text") or "", "url": e.get("url")}
                for e in sorted(shown, key=lambda e: str(e["date"]), reverse=True)]
    return {"jump": jump, "quarter": q, "status": status, "checked": checked, "evidence": evidence,
            "n_acq": len(acq), "n_orders": len(orders), "n_internal": len(internal)}
