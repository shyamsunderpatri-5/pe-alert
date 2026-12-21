"""Scores (0–100), verdict, listing prediction and confidence."""

from __future__ import annotations

from bisect import bisect_right
from dataclasses import asdict
from datetime import date

from . import allotment, rules
from .models import IPO, RuleResult

QIB_ONLY = "APPLY (QIB-only)"
LISTING_RULES = {"R18", "R20", "R21", "R22", "R23", "R24", "R25", "R26", "R28", "R29"}


def weighted(results: list[RuleResult], weights: dict) -> tuple[float | None, float]:
    """Weighted average of rule scores over rules with data. Returns (score 0..100 or None, coverage 0..1)."""
    tot_w = sum(weights.values()) or 1
    num = den = 0.0
    for r in results:
        w = weights.get(r.rid, 0)
        if w and r.status != "NA":
            num += w * r.score
            den += w
    return (round(100 * num / den, 1) if den else None), den / tot_w


def bucket_label(v: float, edges: list) -> str:
    i = max(0, min(bisect_right(edges, v) - 1, len(edges) - 2))
    hi = edges[i + 1]
    return f"{edges[i]:g}–{hi:g}" if hi < 1000 else f"≥{edges[i]:g}"


def bucket_stat(cal: dict | None, c: dict, qib: float | None, gmp_pct: float | None) -> dict | None:
    """Best calibration bucket with n >= min_bucket_n: joint(QIB, GMP) first, then the bigger single-signal bucket."""
    if not cal:
        return None
    p = c["prediction"]
    nmin = p["min_bucket_n"]
    b = cal.get("buckets", {})
    cands = []
    if qib is not None and gmp_pct is not None:
        k = f"{bucket_label(qib, p['qib_buckets'])}|{bucket_label(gmp_pct, p['gmp_buckets'])}"
        cands.append(("QIB×GMP", k, b.get("joint", {}).get(k)))
    singles = []
    if gmp_pct is not None:
        k = bucket_label(gmp_pct, p["gmp_buckets"])
        singles.append(("GMP", k, b.get("gmp", {}).get(k)))
    if qib is not None:
        k = bucket_label(qib, p["qib_buckets"])
        singles.append(("QIB", k, b.get("qib", {}).get(k)))
    cands += sorted(singles, key=lambda x: -(x[2] or {}).get("n", 0))
    for kind, key, s in cands:
        if s and s.get("n", 0) >= nmin:
            return {**s, "kind": kind, "bucket": key}
    return None


def predict(ipo: IPO, c: dict, stage_final: bool) -> dict:
    src, g = rules.pick_gmp(ipo)
    issue, lot = ipo.price_high, ipo.lot_size
    out: dict = {"gmp_source": src, "gmp": g}
    if not issue:
        return out
    h = rules.haircut(c)
    if g and g.get("value") is not None:
        gmp = g["value"]
        if gmp > 0:
            base, low, high = issue + gmp * (1 - h["base"]), issue + gmp * (1 - h["low"]), issue + gmp * (1 - h["high"])
        else:
            base, low, high = issue + gmp, issue + gmp - 0.05 * issue, issue
        out.update(base=round(base, 1), low=round(low, 1), high=round(high, 1), haircut_calibrated=h["calibrated"],
                   gmp_after_haircut_pct=round((base / issue - 1) * 100, 1))
        if lot:
            out["profit_low"], out["profit_base"], out["profit_high"] = (round((x - issue) * lot) for x in (low, base, high))
    cal = c.get("_calibration")
    b = bucket_stat(cal, c, ipo.subscription.get("qib") if stage_final else None, g.get("pct") if g else None)
    if b:
        out["p_above"] = b["hit_rate"]
        out["p_bucket"] = f"{b['kind']} {b['bucket']}, n={b['n']}"
        out["loss_pct"] = abs(b.get("avg_loss_pct") or c["prediction"]["default_loss_pct"])
    else:
        out["p_above"] = None
        out["p_bucket"] = "not enough history (n<%d) or calibration not approved" % c["prediction"]["min_bucket_n"]
        out["loss_pct"] = c["prediction"]["default_loss_pct"]
    return out


def confidence(ipo: IPO, res: list[RuleResult], lcov: float, qcov: float, pred: dict, final: bool) -> tuple[str, list[str]]:
    pts, why = 100, []
    by = {r.rid: r for r in res}
    if lcov < 0.7:
        pts -= 25; why.append("many listing signals missing")
    elif lcov < 0.9:
        pts -= 10; why.append("some listing signals missing")
    if qcov < 0.6:
        pts -= 15; why.append("fundamentals incomplete")
    if by["R27"].status == "WARN":
        pts -= 20; why.append("GMP sources disagree")
    elif not pred.get("gmp_source"):
        pts -= 10; why.append("no GMP")
    elif by["R27"].status == "NA":
        pts -= 10; why.append("single GMP source")
    if pred.get("gmp_source") == "manual":
        pts -= 15; why.append("GMP entered manually")
    if not final:
        pts -= 15; why.append("subscription not final")
    if by["R14"].status == "WARN":
        pts -= 5; why.append("no listed peers")
    level = "High" if pts >= 75 else "Medium" if pts >= 50 else "Low"
    if level == "High" and pred.get("gmp_source") == "manual":
        level = "Medium"  # a hand-entered GMP is never High confidence
    if pred.get("p_above") is None:
        level = "Low"; why.append("no backtest bucket with n≥20")
    return level, why


def verdict(c: dict, lscore: float | None, qib: float | None, adj_gmp: float | None, trend: dict | None,
            gmp_pct: float | None, red_flags: list[str], qib_final: bool) -> tuple[str, str]:
    v = c["verdict"]
    reasons = []
    if red_flags:
        reasons.append("governance red flag")
    if lscore is None:
        return "PENDING", "no demand/GMP data yet"
    if lscore < v["avoid_below"]:
        reasons.append(f"listing score {lscore:.0f} < {v['avoid_below']}")
    if qib_final and qib is not None and qib < v["avoid_qib_below"]:
        reasons.append(f"QIB only {qib:.1f}x")
    if trend and trend["dir"].startswith("falling") and gmp_pct is not None and gmp_pct < v["avoid_gmp_falling_below_pct"]:
        reasons.append("GMP falling toward 0")
    if reasons:
        return "AVOID", "; ".join(reasons)
    s = v["strong_apply"]
    if lscore >= s["listing_min"] and (qib or 0) >= s["qib_min"] and (adj_gmp or 0) >= s["haircut_gmp_min"]:
        return "STRONG APPLY", f"score {lscore:.0f}, QIB {qib:.0f}x, haircut GMP {adj_gmp:.0f}%"
    qo = v.get("apply_qib_only")
    if qo and adj_gmp is None and gmp_pct is None and qib is not None and qib >= qo["qib_min"]:
        return QIB_ONLY, f"QIB {qib:.0f}x, no valid GMP"
    ap = v.get("apply")
    if (ap and qib is not None and qib >= ap["qib_min"] and adj_gmp is not None
            and adj_gmp >= ap["haircut_gmp_min"] and adj_gmp < ap.get("haircut_gmp_max", float("inf"))):
        return "APPLY", f"QIB {qib:.0f}x, haircut GMP {adj_gmp:.0f}% (lower expected gain than STRONG APPLY)"
    if lscore >= v["apply_min"]:
        return "APPLY SMALL", f"score {lscore:.0f}"
    return "NEUTRAL", f"score {lscore:.0f} (between {v['avoid_below']} and {v['apply_min']})"


def long_term(c: dict, qscore: float | None, red_flags: list[str], res: list[RuleResult] | None = None) -> tuple[str, str | None]:
    """'Yes' / 'Maybe' / 'No' from the quality score. Expensive valuation or high debt caps 'Yes' at 'Maybe'."""
    if red_flags:
        return "No", None
    if qscore is None:
        return "N/A", None
    lt = c["verdict"]["long_term"]
    label = "Yes" if qscore >= lt["yes_min"] else "Maybe" if qscore >= lt["maybe_min"] else "No"
    caps = []
    for r in res or []:
        if r.rid in ("R12", "R13") and r.status == "FAIL":
            caps.append(r.detail.split(" (peer EV")[0])
        if r.rid == "R9" and r.status in ("WARN", "FAIL"):  # D/E above 1 (lender thresholds for NBFCs/banks)
            caps.append(r.detail)
    if label == "Yes" and caps:
        return "Maybe", "; ".join(caps)
    return label, None


def analyze(ipo: IPO, ctx: dict, c: dict, brlm_stats: dict, today: date, final: bool, now=None) -> dict:
    """Full analysis. `final` = the final-day QIB number is in (or bidding closed)."""
    res, val = rules.run_all(ipo, ctx, c, brlm_stats, final)
    lscore, lcov = weighted(res, c["weights"]["listing"])
    qscore, qcov = weighted(res, c["weights"]["quality"])
    pred = predict(ipo, c, final)
    red = [f"{r.name}: {r.detail}" for r in res if r.red_flag and r.status == "FAIL"]
    warn_flags = [f"{r.name}: {r.detail}" for r in res if r.status == "FAIL" and not r.red_flag and r.rid not in LISTING_RULES]
    _, g = rules.pick_gmp(ipo)
    trend = rules.gmp_trend(ipo, c)
    v, why = verdict(c, lscore, ipo.subscription.get("qib"), pred.get("gmp_after_haircut_pct"), trend,
                     g.get("pct") if g else None, red, final)
    conf, conf_why = confidence(ipo, res, lcov, qcov, pred, final)
    lt, lt_cap = long_term(c, qscore, red, res)
    ch = allotment.chances(ipo)
    lot_value = ipo.lot_size * ipo.price_high if ipo.lot_size and ipo.price_high else None
    ev = None
    if ch.get("retail"):
        ev = allotment.expected_value(ch["retail"]["p"], pred.get("profit_base"), pred.get("p_above"),
                                      pred.get("loss_pct", c["prediction"]["default_loss_pct"]), lot_value)
    return {
        "ipo": ipo.to_json(), "stage": ipo.status(today), "final": final, "date": today.isoformat(),
        "rules": [asdict(r) for r in res], "valuation": {k: round(x, 2) for k, x in val.items()},
        "listing_score": lscore, "listing_coverage": round(lcov, 2), "quality_score": qscore, "quality_coverage": round(qcov, 2),
        "verdict": v, "verdict_why": why, "long_term": lt, "long_term_cap": lt_cap, "red_flags": red, "other_fails": warn_flags,
        "prediction": pred, "gmp_trend": trend, "confidence": conf, "confidence_why": conf_why, "allotment": ch,
        "ev_per_application": round(ev) if ev is not None else None, "lot_value": lot_value,
        "ts": now.isoformat() if now else None, "sub_note": ipo.sub_updated,
    }
