"""Category scores (0-100), coverage gate, overall score, confidence and the alert condition."""

from __future__ import annotations

from datetime import date

from . import metrics as mt
from . import rules as rl


def category_scores(results: list[dict], cfg: dict) -> dict:
    pts = cfg["rule_points"]
    out = {}
    for cat, c in cfg["categories"].items():
        rs = [r for r in results if r["id"] in c["rules"]]
        applicable = [r for r in rs if r["status"] != rl.SKIP]
        scored = [r for r in applicable if r["status"] in (rl.PASS, rl.WARN, rl.FAIL)]
        maxp = sum(pts[r["id"]] for r in scored)
        got = sum(pts[r["id"]] * r["frac"] for r in scored)
        coverage = len(scored) / len(applicable) if applicable else 0.0
        out[cat] = {"score": round(got / maxp * 100) if maxp else None, "coverage": round(coverage, 2),
                    "n_data": len(scored), "n_applicable": len(applicable),
                    "sufficient": coverage >= cfg["alert"]["coverage_min"] and maxp > 0}
    return out


def overall(cats: dict, cfg: dict) -> int | None:
    num = den = 0.0
    for cat, c in cfg["categories"].items():
        s = cats[cat]["score"]
        if s is None:
            continue
        num += s * c["weight"]
        den += c["weight"]
    return round(num / den) if den else None


def confidence(results: list[dict], cats: dict, unknown_hard: list[str], cfg: dict) -> tuple[str, float]:
    applicable = [r for r in results if r["status"] != rl.SKIP]
    share = sum(1 for r in applicable if r["status"] != rl.NA) / len(applicable) if applicable else 0.0
    A = cfg["alert"]
    gates_ok = all(cats[c]["sufficient"] for c in A["gate_categories"])
    if share >= A["confidence_high"] and gates_ok and not unknown_hard:
        lvl = "High"
    elif share >= A["confidence_medium"] and gates_ok:
        lvl = "Medium"
    else:
        lvl = "Low"
    return lvl, round(share, 2)


def qualify(a: dict, cfg: dict) -> tuple[bool, list[str]]:
    """The alert condition. Returns (qualified, reasons it is not)."""
    A, cats, why = cfg["alert"], a["categories"], []
    for c in A["gate_categories"]:
        if not cats[c]["sufficient"]:
            why.append(f"insufficient data: {cfg['categories'][c]['label']} "
                       f"({cats[c]['n_data']}/{cats[c]['n_applicable']} rules with data)")
    if a["overall"] is None or a["overall"] < A["overall_min"]:
        why.append(f"overall {a['overall']} < {A['overall_min']}")
    for c, k in (("growth", "growth_min"), ("demand", "demand_min"), ("quality", "quality_min")):
        s = cats[c]["score"]
        if s is None or s < A[k]:
            why.append(f"{cfg['categories'][c]['label']} {s} < {A[k]}")
    if a["hard_failed"]:
        why.append("hard filter: " + "; ".join(a["hard_failed"]))
    if a["red_flags"] is None:
        why.append("red flags not checked")
    elif a["red_flags"]:
        why.append(f"{len(a['red_flags'])} red flag(s)")
    if a["confidence"] not in A["confidence_allowed"]:
        why.append(f"confidence {a['confidence']}")
    blocks = [c for c in a.get("data_checks") or [] if c["severity"] == "block"]
    if blocks and not a.get("data_verified"):
        why.append("data check failed: " + "; ".join(f"{c['check']} ({c['period']})" for c in blocks) +
                   " — fix or confirm (/growth verifydata SYMBOL note)")
    st = a.get("step")
    if st and not a.get("step_verified"):
        head = f"revenue step change +{st['jump']:.0f}% in one quarter ({st['quarter']})"
        if st["status"] == "acquisition":
            ev = st["evidence"][0]
            why.append(f"{head}: acquisition/merger announced {ev['date']} — inorganic growth, blocked")
        elif st["status"] == "orders":
            why.append(f"{head}: likely organic ({st['n_orders']} order win(s) announced, no acquisition) — needs your "
                       f"OK (step_verified in manual_inputs.yaml)")
        elif st.get("n_internal"):
            why.append(f"{head}: UNCLEAR — merger of own subsidiaries announced (can move revenue into standalone "
                       f"figures), {st['n_orders']} order win(s); please check and confirm (step_verified)")
        else:
            why.append(f"{head}: UNCLEAR — " + ("no acquisition or order-win announcement found" if st["checked"] else
                       "announcements not checked yet") + "; please check and confirm (step_verified)")
    return (not why), why


def analyze(view: dict, prices: list, index_prices: list, info: dict, ctx: dict, cfg: dict, as_of: date,
            manual: dict | None = None, m: dict | None = None) -> dict:
    """Full analysis of one company at `as_of` (all inputs already point-in-time)."""
    if m is None:
        m = mt.compute(view, prices, index_prices, as_of, manual)
    info = dict(info)
    info["red_flags"] = rl.red_flags(view, as_of, cfg, bool(info.get("events_checked")))
    results = rl.evaluate(m, info, ctx, cfg)
    failed, unknown = rl.hard_filters(m, view, info, cfg, as_of)
    cats = category_scores(results, cfg)
    a = {
        "key": info["key"], "market": info["market"], "symbol": info["symbol"], "name": info.get("name"),
        "exchange": info.get("exchange"), "sector": info.get("sector"), "listed": info.get("listed"),
        "as_of": as_of.isoformat(), "data_date": m.get("data_date"), "price_date": m.get("price_date"),
        "metrics": {k: v for k, v in m.items() if k != "manual"},
        "rules": results, "categories": cats, "overall": overall(cats, cfg),
        "hard_failed": failed, "hard_unknown": unknown, "red_flags": info["red_flags"],
        "risks": info.get("risks") or [],
    }
    from . import validate
    a["data_checks"] = validate.run(view, cfg)
    a["step"] = rl.step_check(m, view, as_of, cfg, bool(info.get("events_checked")))
    # an acquisition stays blocked even with a manual OK (inorganic growth is not what this scanner looks for)
    own = manual if manual is not None else (m.get("manual") or {})  # this company's manual_inputs entry
    a["data_verified"] = rl._manual_ok(own.get("data_verified"), as_of.isoformat())
    a["step_verified"] = rl._manual_ok(own.get("step_verified"), as_of.isoformat()) and \
        not (a["step"] and a["step"]["status"] == "acquisition")
    a["confidence"], a["data_share"] = confidence(results, cats, unknown, cfg)
    a["qualified"], a["not_qualified_because"] = qualify(a, cfg)
    return a
