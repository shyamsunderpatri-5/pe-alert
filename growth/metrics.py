"""Metrics from a point-in-time view + prices. Every value that cannot be computed from real data stays None."""

from __future__ import annotations

import statistics
from datetime import date, timedelta


def _d(s: str) -> date:
    return date.fromisoformat(str(s)[:10])


def _g(now, prev) -> float | None:
    """Growth in % (None when not meaningful)."""
    if now is None or prev is None or prev <= 0:
        return None
    return (now / prev - 1) * 100


def _sum(vals):
    return None if any(v is None for v in vals) else sum(vals)


def share_basis(prices: list, adj: list | None):
    """R(d) = adjusted close / traded close on the last trading day <= d = product of the split / bonus / rights
    factors with an ex-date after d. A count (or per-share figure) valid at d1 is put on the share basis of d2 by
    R(d2) / R(d1) (shares) or R(d1) / R(d2) (per share). Without adjusted prices every ratio is 1."""
    if not prices or not adj:
        return lambda d: 1.0
    raw = {r[0]: r[1] for r in prices}
    pts = [(r[0], r[1] / raw[r[0]]) for r in adj if raw.get(r[0])]
    if not pts:
        return lambda d: 1.0

    def R(d) -> float:
        iso = str(d)[:10]
        best = pts[0][1]
        for day, v in pts:
            if day > iso:
                break
            best = v
        return best
    return R


def quarters(view: dict) -> list[dict]:
    return [p for p in view.get("periods") or [] if p.get("months") == 3 and p.get("revenue") is not None]


def annuals(view: dict) -> list[dict]:
    return [p for p in view.get("periods") or [] if p.get("months") == 12 and p.get("revenue") is not None]


def _find(rows: list[dict], end: date, tol: int = 25) -> dict | None:
    best, gap = None, tol + 1
    for r in rows:
        g = abs((_d(r["end"]) - end).days)
        if g < gap:
            best, gap = r, g
    return best


def _ttm(qs: list[dict], end: date, field: str) -> float | None:
    """Sum of the 4 quarters ending at `end` (each must exist)."""
    vals = []
    for k in range(4):
        q = _find(qs, end - timedelta(days=91 * k), 20)
        if q is None:
            return None
        vals.append(q.get(field))
    return _sum(vals)


def _yoy_series(qs: list[dict], field: str = "revenue", n: int = 8) -> list[tuple[str, float]]:
    out = []
    for q in qs[-n:]:
        prev = _find(qs, _d(q["end"]) - timedelta(days=365), 25)
        if prev is None or prev is q:
            continue
        g = _g(q.get(field), prev.get(field))
        if g is not None:
            out.append((q["end"], g))
    return out


def _bal_at(bal: list[dict], when: date, field: str, tol: int = 60):
    best, gap = None, tol + 1
    for b in bal:
        if b.get(field) is None:
            continue
        g = abs((_d(b["date"]) - when).days)
        if g < gap:
            best, gap = b, g
    return best


def _latest(bal: list[dict], field: str):
    for b in reversed(bal):
        if b.get(field) is not None:
            return b
    return None


def _close_on(prices: list, when: date):
    """Last close on or before `when` (within 10 days)."""
    iso = when.isoformat()
    best = None
    for d, c, _v in prices:
        if d <= iso:
            best = (d, c)
        else:
            break
    if best and (when - _d(best[0])).days <= 10:
        return best[1]
    return None


def _ret(prices: list, days: int):
    if not prices:
        return None
    end = _d(prices[-1][0])
    then = _close_on(prices, end - timedelta(days=days))
    return None if not then else (prices[-1][1] / then - 1) * 100


def step_change(qs: list[dict]) -> tuple[float | None, str | None]:
    """Biggest quarter-on-quarter revenue jump (%) within the last 4 quarters, and that quarter's end."""
    best, qend = None, None
    last5 = [q for q in qs if q.get("revenue")][-5:]
    for a, b in zip(last5, last5[1:]):
        if a["revenue"] > 0:
            g = (b["revenue"] / a["revenue"] - 1) * 100
            if best is None or g > best:
                best, qend = round(g, 1), b["end"]
    return best, qend


def compute(view: dict, prices: list, index_prices: list, as_of: date, manual: dict | None = None,
            adj_prices: list | None = None) -> dict:
    """prices: closes as traded (market cap, own P/S range); adj_prices: split/bonus-adjusted closes (returns,
    momentum, 200-DMA). Without adj_prices the traded closes are used for both."""
    adj = adj_prices if adj_prices is not None else prices
    m: dict = {"as_of": as_of.isoformat(), "data_date": view.get("data_date")}
    qs, ans, bal = quarters(view), annuals(view), view.get("balance") or []
    m["n_quarters"] = len(qs)

    # -- history -----------------------------------------------------------------------------------------------
    rev_periods = [p for p in view.get("periods") or [] if p.get("revenue") is not None]
    if rev_periods:
        first = min(_d(p["start"]) for p in rev_periods if p.get("start"))
        last = max(_d(p["end"]) for p in rev_periods)
        m["history_years"] = round((last - first).days / 365.25, 2)
        m["latest_period"] = last.isoformat()
    else:
        m["history_years"], m["latest_period"] = None, None

    # -- growth ------------------------------------------------------------------------------------------------
    end = _d(qs[-1]["end"]) if qs else None
    m["revenue_ttm"] = _ttm(qs, end, "revenue") if end else None
    m["revenue_ttm_prev"] = _ttm(qs, end - timedelta(days=365), "revenue") if end else None
    if m["revenue_ttm"] is None and ans:  # no quarterly data: fall back to the latest full year
        m["revenue_ttm"] = ans[-1]["revenue"]
        prev = _find(ans, _d(ans[-1]["end"]) - timedelta(days=365), 40)
        m["revenue_ttm_prev"] = prev["revenue"] if prev and prev is not ans[-1] else None
    m["ttm_yoy"] = _g(m["revenue_ttm"], m["revenue_ttm_prev"])

    m["cagr3"], m["cagr3_basis"] = None, None
    if ans:
        a0 = ans[-1]
        a3 = _find(ans, _d(a0["end"]) - timedelta(days=3 * 365), 45)
        if a3 and a3 is not a0 and a3["revenue"] and a3["revenue"] > 0 and a0["revenue"] > 0:
            yrs = (_d(a0["end"]) - _d(a3["end"])).days / 365.25
            m["cagr3"] = ((a0["revenue"] / a3["revenue"]) ** (1 / yrs) - 1) * 100
            m["cagr3_basis"] = f"FY{_d(a3['end']).year}→FY{_d(a0['end']).year}"
    if m["cagr3"] is None and end:
        t3 = _ttm(qs, end - timedelta(days=3 * 365), "revenue")
        if t3 and t3 > 0 and (m["revenue_ttm"] or 0) > 0:   # negative ** (1/3) is a complex number
            m["cagr3"] = ((m["revenue_ttm"] / t3) ** (1 / 3) - 1) * 100
            m["cagr3_basis"] = "TTM vs 3 yrs earlier"

    # one-quarter step change (acquisition, a single huge order, or a filing error): the alert waits for a manual OK
    m["step_jump"], m["step_quarter"] = step_change(qs)

    yoy = _yoy_series(qs, "revenue", 8)
    m["yoy_q"] = [round(g, 1) for _e, g in yoy]
    m["down_quarters"] = sum(1 for g in m["yoy_q"] if g < 0) if len(m["yoy_q"]) >= 6 else None
    if len(m["yoy_q"]) >= 4:
        recent, before = m["yoy_q"][-2:], m["yoy_q"][-4:-2]
        m["slowdown_pp"] = round(statistics.mean(before) - statistics.mean(recent), 1)
        m["trend"] = "accelerating" if m["slowdown_pp"] < -2 else ("slowing" if m["slowdown_pp"] > 2 else "steady")
    else:
        m["slowdown_pp"], m["trend"] = None, None

    for f in ("ebitda", "pat", "ebit", "gross_profit", "interest", "da"):
        m[f + "_ttm"] = _ttm(qs, end, f) if end else None
        m[f + "_ttm_prev"] = _ttm(qs, end - timedelta(days=365), f) if end else None
    if m["ebitda_ttm"] is None and ans:
        for f in ("ebitda", "pat", "ebit", "gross_profit", "interest"):
            m[f + "_ttm"] = ans[-1].get(f)
            prev = _find(ans, _d(ans[-1]["end"]) - timedelta(days=365), 40)
            m[f + "_ttm_prev"] = prev.get(f) if prev and prev is not ans[-1] else None
    m["ebitda_growth"] = _g(m["ebitda_ttm"], m["ebitda_ttm_prev"])
    m["pat_growth"] = _g(m["pat_ttm"], m["pat_ttm_prev"])
    m["ebitda_turned_positive"] = bool(m["ebitda_ttm"] is not None and m["ebitda_ttm_prev"] is not None
                                       and m["ebitda_ttm"] > 0 >= m["ebitda_ttm_prev"])
    m["pat_cagr3"] = None
    if ans:
        a0 = ans[-1]
        a3 = _find(ans, _d(a0["end"]) - timedelta(days=3 * 365), 45)
        if a3 and a3 is not a0 and (a3.get("pat") or 0) > 0 and (a0.get("pat") or 0) > 0:
            yrs = (_d(a0["end"]) - _d(a3["end"])).days / 365.25
            m["pat_cagr3"] = ((a0["pat"] / a3["pat"]) ** (1 / yrs) - 1) * 100

    # diluted EPS growth (annual), each EPS put on the share basis of the latest one: a filing's EPS already
    # reflects splits / bonuses before it was filed (Ind AS 33 / ASC 260), so the factors between the two filing
    # dates are applied
    R = share_basis(prices, adj_prices)
    eps = [a for a in ans if a.get("eps")]          # 0.00 is a filing placeholder, not a real EPS
    m["eps"] = eps[-1]["eps"] if eps else None
    m["eps_cagr3"] = m["eps_yoy"] = None
    if eps:
        e0 = eps[-1]

        def on_basis(a):
            return a["eps"] * R(a.get("filed") or a["end"]) / R(e0.get("filed") or e0["end"])

        def consistent(a):
            """implied diluted share count PAT / EPS may not change more than 2x between the two years: a bigger
            jump is a split the prices do not show (US) or a unit error, and the EPS pair is not used"""
            if not (a.get("pat") and e0.get("pat") and on_basis(a) and e0["eps"]):
                return True
            ratio = (e0["pat"] / e0["eps"]) / (a["pat"] / on_basis(a))
            return ratio > 0 and 0.5 <= ratio <= 2.0
        e3 = _find(eps, _d(e0["end"]) - timedelta(days=3 * 365), 45)
        if e3 and e3 is not e0 and on_basis(e3) > 0 and e0["eps"] > 0 and consistent(e3):
            yrs = (_d(e0["end"]) - _d(e3["end"])).days / 365.25
            m["eps_cagr3"] = ((e0["eps"] / on_basis(e3)) ** (1 / yrs) - 1) * 100
        e1 = _find(eps, _d(e0["end"]) - timedelta(days=365), 40)
        if e1 and e1 is not e0 and consistent(e1):
            m["eps_yoy"] = _g(e0["eps"], on_basis(e1))
        if m["eps_cagr3"] is None and m["eps_yoy"] is None:
            m["eps"] = None                       # no usable EPS pair: PEG falls back to PAT

    # -- margins -------------------------------------------------------------------------------------------------
    def margin(num, den):
        return None if num is None or not den else num / den * 100
    m["gm"] = margin(m["gross_profit_ttm"], m["revenue_ttm"])
    m["gm_prev"] = margin(m["gross_profit_ttm_prev"], m["revenue_ttm_prev"])
    m["opm"] = margin(m["ebit_ttm"], m["revenue_ttm"])
    m["opm_prev"] = margin(m["ebit_ttm_prev"], m["revenue_ttm_prev"])
    m["ebitda_margin"] = margin(m["ebitda_ttm"], m["revenue_ttm"])

    # -- balance sheet -----------------------------------------------------------------------------------------
    lb = _latest(bal, "equity")
    eq = lb.get("equity") if lb else None
    debt = lb.get("debt") if lb else None
    cash = lb.get("cash") if lb else None
    m["equity"], m["debt"], m["cash"] = eq, debt, cash
    m["de"] = None if eq is None or debt is None else (debt / eq if eq > 0 else float("inf"))
    m["loss_making"] = None if m["pat_ttm"] is None else m["pat_ttm"] < 0
    cap = (eq or 0) + (debt or 0) if eq is not None else None
    m["roce"] = margin(m["ebit_ttm"], cap) if cap and cap > 0 else None
    m["roe"] = margin(m["pat_ttm"], eq) if eq and eq > 0 else None
    if m["ebit_ttm"] is not None and m["interest_ttm"] is not None:
        m["icr"] = float("inf") if m["interest_ttm"] <= 0 else m["ebit_ttm"] / m["interest_ttm"]
    else:
        m["icr"] = None

    # working capital vs revenue
    m["rec_growth"] = m["inv_growth"] = None
    for f, key in (("receivables", "rec_growth"), ("inventory", "inv_growth")):
        b1 = _latest(bal, f)
        if b1:
            b0 = _bal_at(bal, _d(b1["date"]) - timedelta(days=365), f)
            if b0 and b0 is not b1:
                m[key] = _g(b1[f], b0[f])
    # revenue growth over the same 12 months as the balance sheets
    m["wc_rev_growth"] = m["ttm_yoy"]

    # shares / dilution
    # filed share count = shares on the balance-sheet date; a split / bonus after that date (ex-date up to the price
    # date) multiplies it, or market cap, P/E, P/S would be understated by the split ratio
    sb = _latest(bal, "shares")
    m["shares_filed"] = sb["shares"] if sb else None
    last_px = prices[-1][0] if prices else as_of.isoformat()
    m["shares_factor"] = R(last_px) / R(sb["date"]) if sb else None
    m["shares"] = sb["shares"] * m["shares_factor"] if sb else None
    m["share_growth"] = None
    if sb:
        for yrs in (3, 2, 1):
            s0 = _bal_at(bal, _d(sb["date"]) - timedelta(days=365 * yrs), "shares", 75)
            if s0 and s0 is not sb and s0["shares"]:
                s0_now = s0["shares"] * R(sb["date"]) / R(s0["date"])      # bonus / split is not dilution
                m["share_growth"] = ((sb["shares"] / s0_now) ** (1 / yrs) - 1) * 100
                m["share_growth_years"] = yrs
                break

    # -- cash flow (annual) ------------------------------------------------------------------------------------
    cf = [a for a in ans if a.get("ocf") is not None]
    m["ocf"] = cf[-1]["ocf"] if cf else None
    m["ocf_prev"] = cf[-2]["ocf"] if len(cf) >= 2 else None
    last3 = cf[-3:]
    pats = [a.get("pat") for a in last3]
    if last3 and all(p is not None for p in pats) and sum(pats) > 0:
        m["ocf_pat"] = sum(a["ocf"] for a in last3) / sum(pats)
    else:
        m["ocf_pat"] = None
    capex = cf[-1].get("capex") if cf else None
    m["fcf"] = None if m["ocf"] is None else m["ocf"] - (capex or 0)
    m["fcf_margin"] = margin(m["fcf"], cf[-1]["revenue"]) if cf and cf[-1].get("revenue") else None
    m["rule40"] = None if m["fcf_margin"] is None or m["ttm_yoy"] is None else m["ttm_yoy"] + m["fcf_margin"]
    if m["fcf"] is not None and cash is not None:
        m["runway_months"] = float("inf") if m["fcf"] >= 0 else cash / (-m["fcf"] / 12)
    else:
        m["runway_months"] = None
    shrink = 0
    for q in reversed(qs[-8:]):
        prev = _find(qs, _d(q["end"]) - timedelta(days=365), 25)
        if prev is None or q.get("pat") is None or prev.get("pat") is None or prev is q:
            break
        if q["pat"] > prev["pat"]:
            shrink += 1
        else:
            break
    m["loss_shrinking_q"] = shrink if qs else None

    # -- holdings / insiders ----------------------------------------------------------------------------------
    hold = view.get("holdings") or []
    m["promoter"] = m["pledged"] = m["insider_pct"] = None
    m["promoter_change"], m["inst_rising_q"], m["inst_trend"] = None, None, None
    if hold:
        h = hold[-1]
        m["promoter"] = h.get("promoter")
        m["pledged"] = h.get("pledged")
        m["insider_pct"] = h.get("insider_pct")
        h4 = [x for x in hold if x.get("promoter") is not None]
        if len(h4) >= 2:
            old = _bal_at(h4, _d(h4[-1]["date"]) - timedelta(days=365), "promoter", 100) or h4[0]
            m["promoter_change"] = h4[-1]["promoter"] - old["promoter"]
        inst = [(x["date"], x.get("inst_pct")) for x in hold if x.get("inst_pct") is not None]
        if len(inst) >= 3:
            rising = 0
            for i in range(len(inst) - 1, 0, -1):
                if inst[i][1] > inst[i - 1][1] + 0.05:
                    rising += 1
                else:
                    break
            m["inst_rising_q"] = rising
            m["inst_trend"] = round(inst[-1][1] - inst[-4 if len(inst) >= 4 else 0][1], 2)
            m["inst_pct"] = inst[-1][1]
    ins = [x for x in view.get("insider") or [] if (as_of - _d(x["date"])).days <= 365]
    m["insider_net_value"] = (sum(x.get("buy_value") or 0 for x in ins) - sum(x.get("sell_value") or 0 for x in ins)) \
        if view.get("insider_checked") else None

    # -- price, valuation, momentum -----------------------------------------------------------------------------
    m["price"] = prices[-1][1] if prices else None
    m["price_date"] = prices[-1][0] if prices else None
    m["mcap"] = m["price"] * m["shares"] if m["price"] and m["shares"] else None
    m["liquidity"] = statistics.median([v for _d0, _c, v in prices[-60:]]) if len(prices) >= 20 else None
    m["pe"] = m["mcap"] / m["pat_ttm"] if m["mcap"] and m["pat_ttm"] and m["pat_ttm"] > 0 else None
    # PEG growth: diluted EPS (3-yr CAGR, else last year's), PAT only when the filings carry no EPS
    if m["eps"] is not None:
        eps_growth, m["peg_basis"] = ((m["eps_cagr3"], "EPS 3-yr CAGR") if m["eps_cagr3"] and m["eps_cagr3"] > 0
                                      else (m["eps_yoy"], "EPS 1-yr"))
    else:
        eps_growth, m["peg_basis"] = ((m["pat_cagr3"], "PAT 3-yr CAGR") if m["pat_cagr3"] and m["pat_cagr3"] > 0
                                      else (m["pat_growth"], "PAT 1-yr"))
    m["peg_growth"] = eps_growth
    m["peg"] = m["pe"] / eps_growth if m["pe"] and eps_growth and eps_growth > 0 else None
    m["ev"] = m["mcap"] + (debt or 0) - (cash or 0) if m["mcap"] else None
    m["ev_sales"] = m["ev"] / m["revenue_ttm"] if m["ev"] and m["revenue_ttm"] else None
    m["ps"] = m["mcap"] / m["revenue_ttm"] if m["mcap"] and m["revenue_ttm"] else None
    # own valuation range: P/S at each past quarter end (last 5 yrs) using that quarter's TTM revenue + shares
    hist = []
    if prices and qs:
        for q in qs:
            qe = _d(q["end"])
            if (as_of - qe).days > 5 * 365 or qe >= as_of:
                continue
            t = _ttm(qs, qe, "revenue")
            sh = _bal_at(bal, qe, "shares", 200)
            px = _close_on(prices, qe)
            if t and t > 0 and sh and px:
                hist.append(px * sh["shares"] * R(qe) / R(sh["date"]) / t)
    m["ps_hist_n"] = len(hist)
    m["ps_pct_rank"] = (sum(1 for x in hist if x < m["ps"]) / len(hist) * 100) if m["ps"] and len(hist) >= 8 else None

    m["ret_6m"], m["ret_12m"] = _ret(adj, 182), _ret(adj, 365)
    m["idx_6m"], m["idx_12m"] = _ret(index_prices, 182), _ret(index_prices, 365)
    m["rs_6m"] = None if m["ret_6m"] is None or m["idx_6m"] is None else m["ret_6m"] - m["idx_6m"]
    m["rs_12m"] = None if m["ret_12m"] is None or m["idx_12m"] is None else m["ret_12m"] - m["idx_12m"]
    if len(adj) >= 200:
        dma = statistics.mean(c for _d0, c, _v in adj[-200:])
        m["above_200dma"] = (adj[-1][1] / dma - 1) * 100
    else:
        m["above_200dma"] = None

    # -- order book / manual ------------------------------------------------------------------------------------
    ob = (view.get("order_book") or [])
    m["order_book"] = ob[-1] if ob else None
    m["manual"] = manual or {}
    return m
