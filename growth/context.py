"""Cross-sectional context from our own universe: sector median growth (rule 6/7), sector gross margin (rule 11),
sector EV/Sales (rule 25) and relative-strength percentiles (rule 27). Built from compact per-company rows, so it
works the same for the live scan (latest rows) and the backtest (rows computed at one past date)."""

from __future__ import annotations

import math
import statistics


def row(key: str, sector: str | None, m: dict, in_universe: bool) -> dict:
    g = m.get("cagr3") if m.get("cagr3") is not None else m.get("ttm_yoy")
    r = {"key": key, "sector": sector, "u": in_universe, "growth": g, "gm": m.get("gm"),
         "ev_sales": m.get("ev_sales") if m.get("loss_making") else None,
         "rs_6m": m.get("rs_6m"), "rs_12m": m.get("rs_12m")}
    for f in ("growth", "gm", "ev_sales", "rs_6m", "rs_12m"):
        if r[f] is not None:
            math.isnan(r[f])  # TypeError for a non-real value: fails this company here, not the whole universe in build()
    return r


def _pct_ranks(vals: dict[str, float]) -> dict[str, float]:
    items = sorted(vals.items(), key=lambda kv: kv[1])
    n = len(items)
    if n == 0:
        return {}
    if n == 1:
        return {items[0][0]: 50.0}
    return {k: i / (n - 1) * 100 for i, (k, _v) in enumerate(items)}


def build(rows: list[dict]) -> dict:
    by_sector: dict[str, dict[str, list]] = {}
    for r in rows:
        if not r.get("u") or not r.get("sector"):
            continue
        s = by_sector.setdefault(r["sector"], {"growth": [], "gm": [], "ev_sales": []})
        for f in ("growth", "gm", "ev_sales"):
            v = r.get(f)
            if v is not None and not math.isinf(v):
                s[f].append(v)
    ctx = {"sector_growth": {}, "sector_gm": {}, "sector_ev_sales": {}}
    for sec, d in by_sector.items():
        for f, k in (("growth", "sector_growth"), ("gm", "sector_gm"), ("ev_sales", "sector_ev_sales")):
            if d[f]:
                ctx[k][sec] = {"median": statistics.median(d[f]), "n": len(d[f])}
    r6 = _pct_ranks({r["key"]: r["rs_6m"] for r in rows if r.get("u") and r.get("rs_6m") is not None})
    r12 = _pct_ranks({r["key"]: r["rs_12m"] for r in rows if r.get("u") and r.get("rs_12m") is not None})
    ctx["rs_rank"] = {k: {"r6": r6.get(k), "r12": r12.get(k)} for k in set(r6) | set(r12)}
    ctx["n_universe"] = sum(1 for r in rows if r.get("u"))
    return ctx
