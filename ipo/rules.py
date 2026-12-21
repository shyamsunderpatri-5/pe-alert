"""The 29 rule checks. Each returns RuleResult(status PASS/WARN/FAIL/NA, score 0..1, detail). NA = data missing.

Listing-gain rules: R18, R20–R29. Long-term quality rules: R1–R17, R19.
"""

from __future__ import annotations

import re
from datetime import date, timedelta
from statistics import median

from .models import IPO, RuleResult


def _r(rid, name, status, score, detail, red=False) -> RuleResult:
    return RuleResult(rid, name, status, score, detail, red)


def _na(rid, name, why="data not available") -> RuleResult:
    return _r(rid, name, "NA", 0.0, why)


def cagr(series: list) -> float | None:
    s = [x for x in series if x is not None]
    if len(s) < 2 or s[0] <= 0 or s[-1] <= 0:
        return None
    return ((s[-1] / s[0]) ** (1 / (len(s) - 1)) - 1) * 100


def fmt_x(v) -> str:
    return "N/A" if v is None else f"{v:,.1f}x" if v < 100 else f"{v:,.0f}x"


# ---------------------------------------------------------------------------
# A. Issue structure
# ---------------------------------------------------------------------------
def r1_ofs(ipo: IPO, c: dict) -> RuleResult:
    n = "OFS share of issue"
    total = (ipo.fresh_cr or 0) + (ipo.ofs_cr or 0)
    if ipo.ofs_cr is None or total <= 0:
        return _na("R1", n)
    pct = ipo.ofs_cr / total * 100
    t = c["rules"]["ofs_pct"]
    if pct < t["pass_below"]:
        return _r("R1", n, "PASS", 1, f"OFS {pct:.0f}% of issue")
    if pct <= t["fail_above"]:
        return _r("R1", n, "WARN", 0.5, f"OFS {pct:.0f}% of issue")
    return _r("R1", n, "FAIL", 0, f"OFS {pct:.0f}% — owners cashing out")


_GROWTH = re.compile(r"capital expenditure|capex|expansion|facilit|plant|machinery|equipment|setting up|new unit|"
                     r"working capital|acquisition|research|technology|investment in (?:our )?subsidiar|capacity|store|branch|"
                     r"augment|capital base|tier|onward lending|lending", re.I)
_DEBT = re.compile(r"repay|prepay|borrowing|debt|loan", re.I)
_GCP = re.compile(r"general corporate", re.I)


def classify_object(text: str) -> str:
    if _GCP.search(text):
        return "gcp"
    if _DEBT.search(text) and not re.search(r"onward lending", text, re.I):
        return "debt"
    if _GROWTH.search(text):
        return "growth"
    return "other"


def r2_objects(ipo: IPO, c: dict) -> RuleResult:
    n = "Use of funds"
    total = (ipo.fresh_cr or 0) + (ipo.ofs_cr or 0)
    if not total:
        return _na("R2", n)
    buckets = {"growth": 0.0, "debt": 0.0, "gcp": 0.0, "other": 0.0}
    for o in ipo.objects:
        buckets[classify_object(o["text"])] += o.get("amount_cr") or 0
    named = sum(buckets.values())
    # Whatever the fresh issue doesn't name is general corporate purposes / issue expenses
    buckets["gcp"] += max((ipo.fresh_cr or 0) - named, 0)
    weak = ((ipo.ofs_cr or 0) + buckets["gcp"] + buckets["other"]) / total * 100
    detail = (f"growth ₹{buckets['growth']:.0f} Cr, debt ₹{buckets['debt']:.0f} Cr, "
              f"GCP/other ₹{buckets['gcp'] + buckets['other']:.0f} Cr, OFS ₹{ipo.ofs_cr or 0:.0f} Cr")
    if not ipo.objects and (ipo.fresh_cr or 0) > 0:
        return _r("R2", n, "NA", 0, "objects of the issue not available")
    if weak > 50:
        return _r("R2", n, "FAIL", 0, f"mostly OFS/general purposes ({weak:.0f}%): {detail}")
    if buckets["debt"] >= buckets["growth"]:
        return _r("R2", n, "WARN", 0.5, f"mainly debt repayment: {detail}")
    return _r("R2", n, "PASS", 1, f"mainly growth: {detail}")


def r3_promoter(ipo: IPO, c: dict) -> RuleResult:
    n = "Promoter holding / pledge"
    if ipo.pledged:
        return _r("R3", n, "FAIL", 0, "promoter shares are pledged", red=True)
    if ipo.promoter_post is None:
        return _na("R3", n)
    t = c["rules"]["promoter_post_pct"]
    d = f"post-issue promoter {ipo.promoter_post:.1f}%, " + ("no pledge" if ipo.pledged is False else "pledge status N/A")
    if ipo.promoter_post >= t["pass_min"]:
        return _r("R3", n, "PASS", 1, d)
    if ipo.promoter_post >= t["warn_min"]:
        return _r("R3", n, "WARN", 0.5, d)
    return _r("R3", n, "FAIL", 0, d)


def r4_size_vs_networth(ipo: IPO, c: dict) -> RuleResult:
    n = "Issue size vs net worth"
    nw = ipo.net_worth[-1] if ipo.net_worth else None
    if not ipo.issue_size_cr or not nw or nw <= 0:
        return _na("R4", n)
    ratio = ipo.issue_size_cr / nw
    t = c["rules"]["issue_to_networth"]
    st = "PASS" if ratio <= t["warn_above"] else "WARN" if ratio <= t["fail_above"] else "FAIL"
    return _r("R4", n, st, {"PASS": 1, "WARN": 0.5, "FAIL": 0}[st], f"issue ₹{ipo.issue_size_cr:,.0f} Cr = {ratio:.1f}× net worth")


# ---------------------------------------------------------------------------
# B. Financial quality
# ---------------------------------------------------------------------------
def r5_revenue(ipo: IPO, c: dict) -> RuleResult:
    n = "Revenue growth"
    g = cagr(ipo.revenue)
    if g is None:
        return _na("R5", n)
    yrs = len([x for x in ipo.revenue if x is not None]) - 1
    t = c["rules"]["revenue_cagr_pct"]
    falling = ipo.revenue[-1] < ipo.revenue[-2]
    if g >= t["pass_min"] and not falling:
        return _r("R5", n, "PASS", 1, f"revenue CAGR {g:.0f}% ({yrs} yr)")
    if g >= t["warn_min"]:
        return _r("R5", n, "WARN", 0.5, f"revenue CAGR {g:.0f}% ({yrs} yr){', fell last year' if falling else ''}")
    return _r("R5", n, "FAIL", 0, f"revenue CAGR {g:.0f}% ({yrs} yr)")


def r6_profit(ipo: IPO, c: dict) -> RuleResult:
    n = "Profit track record"
    p = [x for x in ipo.pat if x is not None]
    if len(p) < 2:
        return _na("R6", n)
    if p[-1] <= 0:
        return _r("R6", n, "FAIL", 0, f"loss-making (latest PAT ₹{p[-1]:.1f} Cr)")
    if any(x <= 0 for x in p):
        return _r("R6", n, "WARN", 0.4, "loss in an earlier year")
    if all(b > a for a, b in zip(p, p[1:])):
        return _r("R6", n, "PASS", 1, f"PAT positive and growing ({' → '.join(f'{x:.0f}' for x in p)} Cr)")
    return _r("R6", n, "WARN", 0.5, f"PAT positive but uneven ({' → '.join(f'{x:.0f}' for x in p)} Cr)")


def r7_profit_jump(ipo: IPO, c: dict) -> RuleResult:
    n = "Pre-IPO profit jump"
    p = [x for x in ipo.pat if x is not None]
    if len(p) < 3 or p[-3] <= 0 or p[-2] <= 0:
        return _na("R7", n, "needs 3 profitable years")
    g_last = (p[-1] / p[-2] - 1) * 100
    g_prev = (p[-2] / p[-3] - 1) * 100
    t = c["rules"]["profit_jump"]
    if g_last >= t["min_growth_pct"] and g_last > t["ratio"] * max(g_prev, 10):
        return _r("R7", n, "WARN", 0.3, f"PAT jumped {g_last:.0f}% vs {g_prev:.0f}% the year before (window dressing?)")
    return _r("R7", n, "PASS", 1, f"PAT growth {g_prev:.0f}% then {g_last:.0f}%")


def r8_cashflow(ipo: IPO, c: dict) -> RuleResult:
    n = "Operating cash flow"
    if not ipo.ocf:
        return _na("R8", n, "cash flow not found in RHP")
    k = min(len(ipo.ocf), len(ipo.pat))
    ocf, pat = sum(ipo.ocf[-k:]), sum(x or 0 for x in ipo.pat[-k:]) if k else 0
    if ipo.ocf[-1] < 0 or ocf < 0:
        return _r("R8", n, "FAIL", 0, f"negative operating cash flow (latest ₹{ipo.ocf[-1]:.0f} Cr)")
    if pat <= 0:
        return _r("R8", n, "WARN", 0.5, f"OCF ₹{ocf:.0f} Cr over {k} yr, profits not positive")
    ratio = ocf / pat
    if ratio >= c["rules"]["ocf_to_pat"]["pass_min"]:
        return _r("R8", n, "PASS", 1, f"OCF/PAT {ratio:.2f} over {k} yr")
    return _r("R8", n, "WARN", 0.5, f"OCF/PAT only {ratio:.2f} over {k} yr (profits not turning into cash)")


def is_financial(ipo: IPO, c: dict) -> bool:
    words = c["rules"]["financial_name_words"]
    name = ipo.name.lower()
    return any(re.search(r"\b" + re.escape(w), name) for w in words)


def r9_debt(ipo: IPO, c: dict) -> RuleResult:
    n = "Debt / equity"
    de = ipo.debt_equity
    if de is None and ipo.borrowing and ipo.net_worth and ipo.net_worth[-1] > 0:
        de = ipo.borrowing[-1] / ipo.net_worth[-1]
    if de is None:
        return _na("R9", n)
    fin = is_financial(ipo, c)
    t = c["rules"]["debt_equity_financials" if fin else "debt_equity"]
    tag = " (lender thresholds)" if fin else ""
    if de < t["pass_below"]:
        return _r("R9", n, "PASS", 1, f"D/E {de:.2f}{tag}")
    if de <= t["fail_above"]:
        return _r("R9", n, "WARN", 0.5, f"D/E {de:.2f}{tag}")
    return _r("R9", n, "FAIL", 0, f"D/E {de:.2f}{tag}")


def r10_returns(ipo: IPO, c: dict) -> RuleResult:
    n = "ROE / ROCE"
    vals = [v for v in (ipo.roe, ipo.roce) if v is not None]
    if not vals:
        return _na("R10", n)
    t = c["rules"]["roe_roce_pct"]
    worst = min(vals)
    d = f"ROE {ipo.roe if ipo.roe is not None else 'N/A'}%, ROCE {ipo.roce if ipo.roce is not None else 'N/A'}%"
    if worst >= t["pass_min"]:
        return _r("R10", n, "PASS", 1, d)
    if worst >= t["warn_min"]:
        return _r("R10", n, "WARN", 0.5, d)
    return _r("R10", n, "FAIL", 0, d)


def r11_working_capital(ipo: IPO, c: dict) -> RuleResult:
    n = "Receivables / inventory"
    notes, status = [], "PASS"
    rd = [x for x in ipo.receivable_days if x]
    if len(rd) >= 2:
        if rd[-1] > rd[0] * c["rules"]["receivable_days_growth"]:
            status = "WARN"
            notes.append(f"receivable days {rd[0]:.0f} → {rd[-1]:.0f}")
        else:
            notes.append(f"receivable days {rd[0]:.0f} → {rd[-1]:.0f}")
    inv_g, rev_g = cagr(ipo.inventory), cagr(ipo.revenue[-len(ipo.inventory):] if ipo.inventory else [])
    if inv_g is not None and rev_g is not None:
        if inv_g > rev_g + c["rules"]["inventory_vs_revenue_cagr_pp"]:
            status = "WARN"
        notes.append(f"inventory CAGR {inv_g:.0f}% vs revenue {rev_g:.0f}%")
    if not notes:
        return _na("R11", n, "not found in RHP")
    return _r("R11", n, status, 1 if status == "PASS" else 0.4, ", ".join(notes))


# ---------------------------------------------------------------------------
# C. Valuation
# ---------------------------------------------------------------------------
def valuation(ipo: IPO) -> dict:
    """Post-issue market cap at the upper band, P/E on latest full-year PAT, P/S, EV/EBITDA, PEG."""
    v: dict = {}
    if ipo.price_high and ipo.shares_post:
        v["mcap_cr"] = ipo.price_high * ipo.shares_post / 1e7
    if v.get("mcap_cr") and ipo.pat and ipo.pat[-1] and ipo.pat[-1] > 0:
        v["pe"] = v["mcap_cr"] / ipo.pat[-1]
    if v.get("mcap_cr") and ipo.revenue and ipo.revenue[-1]:
        v["ps"] = v["mcap_cr"] / ipo.revenue[-1]
    if v.get("mcap_cr") and ipo.ebitda and ipo.ebitda[-1] and ipo.ebitda[-1] > 0:
        debt = ipo.borrowing[-1] if ipo.borrowing else 0
        v["ev_ebitda"] = (v["mcap_cr"] + (debt or 0)) / ipo.ebitda[-1]
    g = cagr(ipo.pat)
    if v.get("pe") and g and g > 0:
        v["peg"] = v["pe"] / g
    peers = [p["pe"] for p in ipo.peers if p.get("pe") and p["pe"] > 0]
    if peers:
        v["peer_pe_median"] = median(peers)
        v["peer_n"] = len(peers)
    return v


def r12_pe(ipo: IPO, c: dict, v: dict) -> RuleResult:
    n = "P/E vs peers"
    if not v.get("pe"):
        return _na("R12", n, "P/E not computable (loss or missing data)")
    if not v.get("peer_pe_median"):
        return _na("R12", n, f"P/E {v['pe']:.0f}, no listed peers")
    prem = (v["pe"] / v["peer_pe_median"] - 1) * 100
    t = c["rules"]["pe_premium_pct"]
    d = f"P/E {v['pe']:.0f} vs peer median {v['peer_pe_median']:.0f} ({prem:+.0f}%)"
    if v.get("peg") is not None:
        d += f", PEG {v['peg']:.2f}"
    if prem <= t["pass_max"]:
        return _r("R12", n, "PASS", 1, d)
    if prem <= t["warn_max"]:
        return _r("R12", n, "WARN", 0.5, d)
    if v.get("peg") is not None and v["peg"] <= c["rules"]["peg_rescue_max"]:
        return _r("R12", n, "WARN", 0.4, d + " — premium backed by growth")
    return _r("R12", n, "FAIL", 0, d)


def r13_ev(ipo: IPO, c: dict, v: dict) -> RuleResult:
    n = "EV/EBITDA & P/S"
    if not v.get("ev_ebitda"):
        return _na("R13", n)
    t = c["rules"]["ev_ebitda"]
    d = f"EV/EBITDA {v['ev_ebitda']:.1f}, P/S {v.get('ps', 0):.1f} (peer EV/EBITDA not published by free sources)"
    st = "PASS" if v["ev_ebitda"] <= t["pass_max"] else "WARN" if v["ev_ebitda"] <= t["warn_max"] else "FAIL"
    return _r("R13", n, st, {"PASS": 1, "WARN": 0.5, "FAIL": 0}[st], d)


def r14_peers(ipo: IPO, c: dict, v: dict) -> RuleResult:
    n = "Listed peers"
    if "peers" in ipo.missing or "fundamentals" in ipo.missing:
        return _na("R14", n)
    if v.get("peer_n"):
        return _r("R14", n, "PASS", 1, f"{v['peer_n']} listed peers")
    return _r("R14", n, "WARN", 0.5, "no listed peers — valuation harder to judge")


# ---------------------------------------------------------------------------
# D. Governance & risk
# ---------------------------------------------------------------------------
def r15_litigation(ipo: IPO, c: dict) -> RuleResult:
    n = "Litigation / regulatory"
    if not ipo.litigation:
        return _na("R15", n, "litigation table not found in RHP")
    co = ipo.litigation.get("against_company", {})
    pr = ipo.litigation.get("against_promoters", {})
    reg = pr.get("regulatory", 0) + pr.get("sebi_disciplinary", 0)
    crim = co.get("criminal", 0) + pr.get("criminal", 0)
    d = (f"against company: criminal {co.get('criminal', 'N/A')}, tax {co.get('tax', 'N/A')}, regulatory {co.get('regulatory', 'N/A')}; "
         f"against promoters: criminal {pr.get('criminal', 'N/A')}, regulatory/SEBI {reg}")
    if reg > 0:
        return _r("R15", n, "FAIL", 0, d, red=True)
    if crim > 0 or co.get("regulatory", 0) > 0:
        return _r("R15", n, "WARN", 0.5, d)
    return _r("R15", n, "PASS", 1, d)


def r16_rpt(ipo: IPO, c: dict) -> RuleResult:
    n = "Related-party transactions"
    if ipo.rpt_pct is None:
        return _na("R16", n, "not found in RHP")
    t = c["rules"]["rpt_pct"]
    st = "PASS" if ipo.rpt_pct <= t["pass_max"] else "WARN" if ipo.rpt_pct <= t["warn_max"] else "FAIL"
    return _r("R16", n, st, {"PASS": 1, "WARN": 0.5, "FAIL": 0}[st], f"RPT {ipo.rpt_pct:.1f}% of revenue")


def r17_customers(ipo: IPO, c: dict) -> RuleResult:
    n = "Customer concentration"
    tc = ipo.top_customers
    if not tc:
        return _na("R17", n, "not found in RHP")
    lim = c["rules"]["top_customers_pct"]["warn_above"]
    d = f"top {tc['n']} customers = {tc['pct']:.1f}% of revenue"
    if tc["pct"] > lim:
        return _r("R17", n, "WARN", 0.5, d)
    return _r("R17", n, "PASS", 1, d)


def brlm_key(name: str) -> str:
    s = re.sub(r"\b(limited|ltd|private|pvt|india|\(india\))\b\.?", " ", name.lower())
    s = re.sub(r"[^a-z0-9 ]+", " ", s).split()
    return " ".join(s[:2])


def r18_brlm(ipo: IPO, c: dict, brlm_stats: dict) -> RuleResult:
    n = "Lead manager record"
    t = c["rules"]["brlm"]
    if not ipo.brlms:
        return _na("R18", n, "lead managers not known")
    found = [(b, brlm_stats.get(brlm_key(b))) for b in ipo.brlms]
    found = [(b, s) for b, s in found if s and s["n"] >= t["min_ipos"]]
    if not found:
        return _na("R18", n, "no BRLM history in backtest data")
    n_all = sum(s["n"] for _, s in found)
    avg = sum(s["avg_gain"] * s["n"] for _, s in found) / n_all
    below = sum(s["below_pct"] * s["n"] for _, s in found) / n_all
    d = f"{len(found)} BRLM(s), {n_all} past IPOs: avg listing {avg:+.1f}%, {below:.0f}% listed below issue"
    if avg >= t["pass_avg_gain"] and below <= t["pass_max_below_pct"]:
        return _r("R18", n, "PASS", 1, d)
    if avg < t["fail_avg_gain"] or below > t["fail_below_pct"]:
        return _r("R18", n, "FAIL", 0, d)
    return _r("R18", n, "WARN", 0.5, d)


def r19_anchors(ipo: IPO, c: dict) -> RuleResult:
    n = "Anchor quality"
    if not ipo.anchors:
        return _na("R19", n, "anchor list not available")
    reputed = [w.upper() for w in c["rules"]["reputed_anchors"]]
    total = sum(a.get("amount_cr") or 0 for a in ipo.anchors)
    good = sum(a.get("amount_cr") or 0 for a in ipo.anchors
               if any(w in f"{a.get('name', '')} {a.get('group', '')}".upper() for w in reputed))
    if total <= 0:
        return _na("R19", n)
    share = good / total * 100
    lock = f"; lock-in ends {ipo.anchor_lockin_30 or 'N/A'} (50%) and {ipo.anchor_lockin_90 or 'N/A'} (rest)"
    if share >= c["rules"]["anchor_reputed_share_pct"]["pass_min"]:
        return _r("R19", n, "PASS", 1, f"{share:.0f}% of anchor book from reputed MFs/insurers/FIIs{lock}")
    return _r("R19", n, "WARN", 0.5, f"only {share:.0f}% of anchor book from reputed names{lock}")


# ---------------------------------------------------------------------------
# E. Demand
# ---------------------------------------------------------------------------
def _graded(rid, name, v, t, label, final: bool) -> RuleResult:
    if v is None:
        return _na(rid, name, "subscription not available")
    tag = "" if final else " (bidding still on)"
    if v >= t["strong"]:
        return _r(rid, name, "PASS", 1, f"{label} {fmt_x(v)} — strong{tag}")
    if v >= t["good"]:
        return _r(rid, name, "PASS", 0.75, f"{label} {fmt_x(v)} — good{tag}")
    if v >= t["weak"]:
        return _r(rid, name, "WARN", 0.35, f"{label} {fmt_x(v)} — weak{tag}")
    return _r(rid, name, "FAIL", 0, f"{label} {fmt_x(v)} — very weak{tag}")


def r20_qib(ipo, c, final) -> RuleResult:
    return _graded("R20", "QIB demand", ipo.subscription.get("qib"), c["rules"]["qib_x"], "QIB", final)


def r21_nii(ipo, c, final) -> RuleResult:
    s = ipo.subscription
    v, lab = (s.get("bnii"), "bNII") if s.get("bnii") is not None else (s.get("nii"), "NII")
    return _graded("R21", "NII / bHNI demand", v, c["rules"]["nii_x"], lab, final)


def r22_retail(ipo, c, final) -> RuleResult:
    n = "Retail demand"
    r, q = ipo.subscription.get("retail"), ipo.subscription.get("qib")
    if r is None:
        return _na("R22", n, "subscription not available")
    t = c["rules"]["retail_x"]
    if final and r >= t["hype_retail"] and q is not None and q < t["hype_qib_below"]:
        return _r("R22", n, "WARN", 0.3, f"retail {fmt_x(r)} but QIB only {fmt_x(q)} — hype-driven")
    if r >= t["good"]:
        return _r("R22", n, "PASS", 1, f"retail {fmt_x(r)}")
    if r >= t["weak"]:
        return _r("R22", n, "WARN", 0.5, f"retail {fmt_x(r)}")
    return _r("R22", n, "FAIL" if final else "WARN", 0 if final else 0.3, f"retail {fmt_x(r)}")


def r23_total(ipo, c, final) -> RuleResult:
    return _graded("R23", "Total subscription", ipo.subscription.get("total"), c["rules"]["total_x"], "total", final)


# ---------------------------------------------------------------------------
# F. Grey market
# ---------------------------------------------------------------------------
_HAS_TIME = re.compile(r"\d{1,2}:\d{2}")


_MON = {m: i for i, m in enumerate(("jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"), 1)}


def gmp_day(updated) -> tuple[int, int] | None:
    """(month, day) from '14-Dec 18:00', '14 Dec 2026', '2026-12-14T..'; None if unknown."""
    t = str(updated or "")
    m = re.match(r"\d{4}-(\d{2})-(\d{2})", t)
    if m:
        return int(m.group(1)), int(m.group(2))
    m = re.search(r"(\d{1,2})[- ]([A-Za-z]{3})", t)
    if m and m.group(2).lower() in _MON:
        return _MON[m.group(2).lower()], int(m.group(1))
    return None


def gmp_level_error(value: float, ipo: IPO, c: dict) -> str | None:
    """A number that cannot be a GMP: the issue / price-band price itself, or >= the whole issue price."""
    if any(p and abs(value - p) < 0.005 for p in (ipo.price_low, ipo.price_high)):
        return f"₹{value:g} is the issue price"
    if ipo.price_high and value / ipo.price_high * 100 >= c["rules"]["gmp_guard"]["max_pct"]:
        return f"₹{value:g} is >= {c['rules']['gmp_guard']['max_pct']:g}% of the issue price"
    return None


def gmp_reject_reason(value: float, updated, previous: float | None, ipo: IPO, c: dict, today: date) -> str | None:
    """Why a scraped GMP reading must not be used (None = usable)."""
    g = c["rules"]["gmp_guard"]
    err = gmp_level_error(value, ipo, c)
    if err:
        return err
    if previous is not None and ipo.price_high:
        jump = abs(value - previous) / ipo.price_high * 100
        if jump > g["max_jump_pp"]:
            return f"jumped {jump:.0f} pp from ₹{previous:g}"
    if not has_time(updated):
        md = gmp_day(updated)
        if not md:
            return "no date or time"
        d = date(today.year, *md)
        if d > today + timedelta(days=1):  # a December date read in January
            d = d.replace(year=today.year - 1)
        if (today - d).days > g["date_only_max_age_days"]:
            return f"date-only and old ({updated})"
    return None


def has_time(updated) -> bool:
    return bool(updated) and bool(_HAS_TIME.search(str(updated)))


def pick_gmp(ipo: IPO) -> tuple[str | None, dict | None]:
    """GMP used for scoring. Sources that give a time are preferred: a source that gives only a date (time unknown)
    is used only when no source gives a time. Among the sources used: 1 -> it; 2 -> the LOWER; 3+ -> the median.
    Manual only if all sources failed.

    Returns (method label, {value, pct, updated, from, sources: {name: {value, updated, timed, used}}}).
    """
    live = {k: v for k, v in ipo.gmp.items() if k != "manual" and v.get("value") is not None}
    if not live:
        m = ipo.gmp.get("manual")
        if m and m.get("value") is not None:
            pct = round(m["value"] / ipo.price_high * 100, 2) if ipo.price_high else m.get("pct")
            return "manual", {**m, "pct": pct, "sources": {"manual": {"value": m["value"], "updated": m.get("updated"),
                                                                      "timed": True, "used": True}}}
        return None, None
    timed = {k: v for k, v in live.items() if has_time(v.get("updated"))}
    days = {gmp_day(v.get("updated")) for v in timed.values()} - {None}
    # a date-only source is used when it is from the same day as a timestamped one (then the lower value wins)
    pool = {k: v for k, v in live.items() if k in timed or gmp_day(v.get("updated")) in days} if timed else live
    srcs = {k: {"value": v["value"], "updated": v.get("updated"), "timed": k in timed, "used": k in pool}
            for k, v in live.items()}
    ordered = sorted(pool.items(), key=lambda kv: kv[1]["value"])
    if len(ordered) == 1:
        name, g = ordered[0]
        label = name + (" (has a time; others date only/older)" if len(live) > 1 else "")
    elif len(ordered) == 2:
        label, (name, g) = "lower of 2", ordered[0]
    else:
        label, (name, g) = f"median of {len(ordered)}", ordered[(len(ordered) - 1) // 2]
    pct = round(g["value"] / ipo.price_high * 100, 2) if ipo.price_high else g.get("pct")
    return label, {"value": g["value"], "pct": pct, "updated": g.get("updated"), "from": name, "sources": srcs}


def r24_gmp(ipo: IPO, c: dict) -> RuleResult:
    n = "GMP level"
    src, g = pick_gmp(ipo)
    if not g or g.get("pct") is None:
        return _na("R24", n, "GMP not available")
    t = c["rules"]["gmp_pct"]
    p = g["pct"]
    d = f"GMP ₹{g['value']:g} ({p:.1f}%) [{src}]"
    if p >= t["strong"]:
        return _r("R24", n, "PASS", 1, d)
    if p >= t["good"]:
        return _r("R24", n, "PASS", 0.75, d)
    if p >= t["weak"]:
        return _r("R24", n, "WARN", 0.35, d)
    return _r("R24", n, "FAIL", 0, d)


def gmp_trend(ipo: IPO, c: dict) -> dict | None:
    """Trend over the last N days of daily GMP: {dir, change_pct, first, last, days}."""
    days = c["rules"]["gmp_trend"]["days"]
    hist = []
    for src in ("investorgain", "ipocentral", "ipowatch"):
        h = (ipo.gmp.get(src) or {}).get("history") or []
        if len(h) >= 2:
            hist = h
            break
    if len(hist) < 2:
        return None
    window = sorted(hist, key=lambda x: x[0])[-(days + 1):]
    first, last = window[0][1], window[-1][1]
    base = max(abs(first), (ipo.price_high or 100) * 0.01)
    chg = (last - first) / base * 100
    t = c["rules"]["gmp_trend"]
    direction = ("falling sharply" if chg <= t["falling_sharp_pct"] else "falling" if chg <= t["falling_pct"]
                 else "rising" if chg >= t["rising_pct"] else "stable")
    # a GMP that spiked and came back is not "rising" just because it is above where the window started
    peak = max(v for _d, v in window)
    off_peak = (peak - last) / max(abs(peak), (ipo.price_high or 100) * 0.01) * 100 if peak > 0 else 0.0
    if off_peak > t.get("off_peak_pct", 15) and direction in ("rising", "stable"):
        direction = "falling from peak"
    return {"dir": direction, "change_pct": round(chg, 1), "first": first, "last": last, "days": len(window) - 1,
            "peak": peak, "off_peak_pct": round(off_peak, 1)}


def r25_trend(ipo: IPO, c: dict) -> RuleResult:
    n = "GMP trend"
    tr = gmp_trend(ipo, c)
    if not tr:
        return _na("R25", n, "not enough GMP history")
    d = f"{tr['dir']}: ₹{tr['first']:g} → ₹{tr['last']:g} over {tr['days']} days"
    if tr["dir"] == "falling from peak":
        d += f" (peak ₹{tr['peak']:g}, {tr['off_peak_pct']:.0f}% below)"
    score = {"rising": 1, "stable": 0.7, "falling": 0.3, "falling sharply": 0, "falling from peak": 0.3}[tr["dir"]]
    st = "PASS" if score >= 0.7 else "WARN" if score > 0 else "FAIL"
    return _r("R25", n, st, score, d)


def haircut(c: dict) -> dict:
    cal = c.get("_calibration") or {}
    h = cal.get("haircut") or {}
    p = c["prediction"]
    base = h.get("base", p["default_haircut"])
    floor = p.get("min_haircut")
    if floor is not None and base < floor:  # an approved calibration never lowers the haircut below the floor
        base = floor
    return {"base": base, "low": max(h.get("low", p["default_low_haircut"]), base),
            "high": h.get("high", p["default_high_haircut"]), "calibrated": bool(h)}


def r26_haircut(ipo: IPO, c: dict) -> RuleResult:
    n = "GMP after haircut"
    src, g = pick_gmp(ipo)
    if not g or g.get("pct") is None:
        return _na("R26", n, "GMP not available")
    h = haircut(c)
    adj = g["pct"] * (1 - h["base"]) if g["pct"] > 0 else g["pct"]
    t = c["rules"]["haircut_gmp_pct"]
    d = f"~{adj:.1f}% after {h['base'] * 100:.0f}% haircut{'' if h['calibrated'] else ' (default)'}"
    if adj >= t["pass_min"]:
        return _r("R26", n, "PASS", 1, d)
    if adj >= t["warn_min"]:
        return _r("R26", n, "WARN", 0.4, d)
    return _r("R26", n, "FAIL", 0, d)


def r27_agreement(ipo: IPO, c: dict) -> RuleResult:
    n = "GMP source agreement"
    vals = {k: v["pct"] for k, v in ipo.gmp.items() if k != "manual" and v.get("pct") is not None}
    if len(vals) < 2:
        return _na("R27", n, f"only {len(vals)} GMP source")
    spread = max(vals.values()) - min(vals.values())
    d = ", ".join(f"{k} {v:.1f}%" for k, v in vals.items())
    if spread > c["rules"]["gmp_disagree_pp"]:
        return _r("R27", n, "WARN", 0.3, f"sources disagree ({d})")
    return _r("R27", n, "PASS", 1, f"sources agree ({d})")


# ---------------------------------------------------------------------------
# G. Market context
# ---------------------------------------------------------------------------
def r28_market(ctx: dict, c: dict) -> RuleResult:
    n = "Market mood"
    ix = ctx.get("indices") or {}
    nifty, small, vix = ix.get("nifty"), ix.get("smallcap"), ix.get("vix")
    if not nifty or not vix:
        return _na("R28", n, "index data not available")
    t = c["rules"]["market"]
    d = (f"Nifty {nifty['chg_1w_pct']:+.1f}% 1w / {nifty['chg_30d_pct']:+.1f}% 30d, "
         f"Smallcap {small['chg_30d_pct']:+.1f}% 30d, VIX {vix['last']:.1f}") if small else f"VIX {vix['last']:.1f}"
    if vix["last"] > t["vix_stress"] or (small and small["chg_30d_pct"] is not None and small["chg_30d_pct"] < t["smallcap_30d_fail"]):
        return _r("R28", n, "FAIL", 0, d)
    if vix["last"] <= t["vix_calm"] and (nifty["chg_1w_pct"] or 0) >= 0 and (nifty["chg_30d_pct"] or 0) >= 0:
        return _r("R28", n, "PASS", 1, d)
    return _r("R28", n, "WARN", 0.5, d)


def r29_recent(ctx: dict, c: dict) -> RuleResult:
    n = "Recent IPO listings"
    r = ctx.get("recent")
    if not r:
        return _na("R29", n, "recent listings not available")
    t = c["rules"]["recent_listings"]
    d = f"last {r['n']} mainboard: avg {r['avg_gain']:+.1f}% at open, {r['positive_pct']:.0f}% above issue"
    if r["avg_gain"] >= t["hot_avg_gain"] and r["positive_pct"] >= t["hot_positive_pct"]:
        return _r("R29", n, "PASS", 1, "hot — " + d)
    if r["avg_gain"] < t["cold_avg_gain"] or r["positive_pct"] < t["cold_positive_pct"]:
        return _r("R29", n, "FAIL", 0, "cold — " + d)
    return _r("R29", n, "WARN", 0.5, "mixed — " + d)


def run_all(ipo: IPO, ctx: dict, c: dict, brlm_stats: dict, final: bool) -> tuple[list[RuleResult], dict]:
    v = valuation(ipo)
    res = [r1_ofs(ipo, c), r2_objects(ipo, c), r3_promoter(ipo, c), r4_size_vs_networth(ipo, c),
           r5_revenue(ipo, c), r6_profit(ipo, c), r7_profit_jump(ipo, c), r8_cashflow(ipo, c), r9_debt(ipo, c),
           r10_returns(ipo, c), r11_working_capital(ipo, c), r12_pe(ipo, c, v), r13_ev(ipo, c, v), r14_peers(ipo, c, v),
           r15_litigation(ipo, c), r16_rpt(ipo, c), r17_customers(ipo, c), r18_brlm(ipo, c, brlm_stats),
           r19_anchors(ipo, c), r20_qib(ipo, c, final), r21_nii(ipo, c, final), r22_retail(ipo, c, final),
           r23_total(ipo, c, final), r24_gmp(ipo, c), r25_trend(ipo, c), r26_haircut(ipo, c), r27_agreement(ipo, c),
           r28_market(ctx, c), r29_recent(ctx, c)]
    return res, v
