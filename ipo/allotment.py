"""Chance of getting ONE lot (SEBI lottery rules) and expected value per application.

Retail: each successful applicant gets at most one minimum lot; when oversubscribed it is a lottery.
NII: each successful applicant gets the minimum sNII application size; lottery when oversubscribed.
"""

from __future__ import annotations

from .models import IPO


def _odds(lots: float | None, apps: float | None, sub_x: float | None, scale: float = 1.0,
          apps_upper: float | None = None) -> dict | None:
    """Exact when the category's application count is known. Otherwise a lower bound: the larger of
    1 ÷ subscription (assumes every bid was a minimum one — usually conservative) and lots ÷ total applications."""
    if lots and apps:
        p = min(1.0, lots / apps)
        return {"p": p, "lots": int(lots), "apps": int(apps), "rough": False, "basis": "applications"}
    cands = []
    if sub_x:
        cands.append((min(1.0, scale / sub_x) if sub_x > 0 else 1.0, "subscription"))
    if lots and apps_upper:
        cands.append((min(1.0, lots / apps_upper), "total_apps"))
    if not cands:
        return None
    p, basis = max(cands)
    return {"p": p, "lots": int(lots) if lots else None, "apps": None, "rough": True, "basis": basis}


def chances(ipo: IPO) -> dict:
    s, r, mx, mn = ipo.subscription, ipo.reserved_shares, ipo.max_allottees, ipo.min_app
    apps = ipo.applications
    out = {}
    lot = ipo.lot_size
    retail_lots = mx.get("retail") or (r.get("retail") / lot if r.get("retail") and lot else None)
    out["retail"] = _odds(retail_lots, apps.get("retail"), s.get("retail"), apps_upper=apps.get("total"))
    snii_min = mn.get("snii")
    snii_lots = mx.get("snii") or (r.get("snii") / snii_min if r.get("snii") and snii_min else None)
    out["snii"] = _odds(snii_lots, apps.get("snii"), s.get("snii"))
    bnii_lots = (r.get("bnii") / snii_min if r.get("bnii") and snii_min else None) or mx.get("bnii")
    # A minimum bHNI bid is several sHNI-sized tickets' worth of shares, so the rough odds scale up by that ratio.
    scale = (mn["bnii"] / snii_min) if mn.get("bnii") and snii_min else 1.0
    out["bnii"] = _odds(bnii_lots, apps.get("bnii"), s.get("bnii"), scale)
    for v in out.values():
        if v:
            n = 1 / v["p"] if v["p"] > 0 else None
            v["one_in"] = None if n is None else (round(n, 1) if n < 10 else round(n))
    return out


def expected_value(p_allot: float | None, gain_per_lot: float | None, p_up_pct: float | None,
                   loss_pct: float, lot_value: float | None) -> float | None:
    """EV = P(allot) × [P(up) × expected gain per lot − P(down) × expected loss per lot]."""
    if p_allot is None or gain_per_lot is None or p_up_pct is None or not lot_value:
        return None
    p_up = p_up_pct / 100
    loss = loss_pct / 100 * lot_value
    return p_allot * (p_up * max(gain_per_lot, 0) - (1 - p_up) * loss)
