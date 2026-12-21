"""Point-in-time backtest.

At each past as-of date (end of Feb/May/Aug/Nov), every company is scored with ONLY what was public on that date:
pit.view drops every filing whose `filed` date is later, prices are cut at the date, manual inputs count only from
their own as_of date, and the cross-sectional context (sector medians, RS ranks) is rebuilt from that date's view.
Forward returns vs the index (Nifty 500 / SPY) are then measured 1/3/5 years later.

Survivorship: companies that later stopped trading stay in (their return runs to their last traded price and is
flagged). Companies that were delisted before our lists were built are missing where NSE/SEC no longer list them —
reported in the summary. US horizons: 1 year only (Massive free tier = 2 years of prices).

Results only PROPOSE weights / thresholds (proposal.json). Nothing is applied until /growth approve.
"""

from __future__ import annotations

import logging
import statistics
from datetime import date, timedelta

from . import context, pipeline, scoring, store
from .config import data_path, now_ist
from .metrics import _close_on

logger = logging.getLogger("growth.backtest")


def as_of_dates(cfg: dict, mkt: str, today: date) -> list[date]:
    B = cfg["backtest"]
    start = B["start_year_in"] if mkt == "IN" else B["start_year_us"]
    hmin = min(B["horizons_in"] if mkt == "IN" else B["horizons_us"])
    out = []
    for y in range(start, today.year + 1):
        for mo in B["rebalance_months"]:
            d = date(y + (mo == 12), mo % 12 + 1, 1) - timedelta(days=1)  # last day of month `mo`
            if d + timedelta(days=365 * hmin) <= today:
                out.append(d)
    return out


def _fwd(mkt: str, sym: str, d: date, years: int) -> dict | None:
    """Return and index return from d to d + years (point-in-time entry price at d)."""
    px = store.load_prices(mkt, sym, adjusted=True)  # split / bonus adjusted: a 1:1 bonus is not a -50% return
    ix = store.load_prices(mkt, pipeline.INDEX)
    p0, i0 = _close_on(px, d), _close_on(ix, d)
    if not p0 or not i0:
        return None
    d1 = d + timedelta(days=round(365.25 * years))
    p1, i1 = _close_on(px, d1), _close_on(ix, d1)
    if i1 is None:
        return None  # the horizon is beyond our price data: no result yet (NOT "stopped trading")
    ended = False
    if p1 is None and px and d.isoformat() < px[-1][0] < d1.isoformat():
        p1, ended = px[-1][1], True  # stopped trading while the index went on: last traded price (survivorship)
        i1 = _close_on(ix, date.fromisoformat(px[-1][0]))
    if p1 is None or i1 is None:
        return None
    r, ri = (p1 / p0 - 1) * 100, (i1 / i0 - 1) * 100
    return {"ret": r, "idx": ri, "excess": r - ri, "ended_early": ended}


def run(cfg: dict, mkt: str, today: date, manual: dict | None = None, symbols: list[str] | None = None,
        pit: bool = False, drop: set[str] | None = None, dropped: list | None = None) -> list[dict]:
    """pit=True (India): universe = point-in-time pool stocks with filled or partial history (pit_universe), not
    today's list. drop + dropped: the same pass also appends to `dropped` the rows of a universe WITHOUT the `drop`
    symbols (their peer context rebuilt too)."""
    manual = manual or {}
    syms = symbols if symbols is not None else store.list_facts(mkt)
    if pit:
        from . import pit_universe
        filled = {r["symbol"] for r in pit_universe.load_pool()}
        syms = [s for s in syms if s in filled and pit_universe.usable(store.load_facts(mkt, s))]
    horizons = cfg["backtest"]["horizons_in" if mkt == "IN" else "horizons_us"]
    rows_out: list[dict] = []
    for d in as_of_dates(cfg, mkt, today):
        ctx_rows, kept_rows, members, mcaps = [], [], [], {}
        for s in syms:
            facts = store.load_facts(mkt, s)
            if not facts or facts.get("status") in ("excluded", "new"):
                continue
            _v, m = pipeline.metrics_for(mkt, facts, d, manual, cfg, backtest=True)
            if m.get("revenue_ttm") is None or (pit and sum(1 for p in _v["periods"] if p["months"] == 3) < 4):
                continue  # (pit) half-yearly filers = SME platform, not in the universe
            ok, _why = pipeline.in_universe(mkt, {**facts, "status": "full"}, m, cfg, None, d)
            mcaps[s] = m.get("mcap")
            ctx_rows.append(context.row(f"{mkt}:{s}", facts.get("sector"), m, ok))
            if drop and s not in drop:
                kept_rows.append(ctx_rows[-1])
            if ok:
                members.append(s)
        ctx = context.build(ctx_rows)
        ctx_kept = context.build(kept_rows) if drop and dropped is not None else None

        def scored(s, facts, v, m, fwd, ctx):
            a = scoring.analyze(v, [], [], pipeline.company_info(mkt, facts, cfg), ctx, cfg, d, m=m)
            # red flags were only fetched for live finalists: judge the past without that one reason (flagged)
            why = [w for w in a["not_qualified_because"] if w != "red flags not checked"]
            # announcements (step-change cause) were only fetched live: a pick blocked ONLY by an unchecked jump
            # is reported both ways (qualified strictly / step_unchecked)
            why_ns = [w for w in why if not (w.startswith("revenue step change") and "not checked" in w)]
            why_wo = [w for w in why_ns if not w.startswith("overall ")]  # for re-weighting (walk-forward)
            return {"key": a["key"], "symbol": s, "date": d.isoformat(), "overall": a["overall"],
                    "cats": {c: a["categories"][c]["score"] for c in a["categories"]},
                    "qualified": not why, "qualified_if_step_ok": not why_ns, "ok_wo_overall": not why_wo,
                    "gate": any(w.startswith("insufficient data") for w in why),
                    "rf_unverified": a["red_flags"] is None, "sector": facts.get("sector"),
                    "mcap": mcaps.get(s), "confidence": a["confidence"], "fwd": fwd}

        for s in members:
            facts = store.load_facts(mkt, s)
            v, m = pipeline.metrics_for(mkt, facts, d, manual, cfg, backtest=True)
            fwd = {f"h{h}": _fwd(mkt, s, d, h) for h in horizons}
            rows_out.append(scored(s, facts, v, m, fwd, ctx))
            if ctx_kept is not None and s not in drop:
                dropped.append(scored(s, facts, v, m, fwd, ctx_kept))
        logger.info("backtest %s %s: %d companies in universe", mkt, d, len(members))
    p = data_path(f"backtest_rows_{mkt}.jsonl")
    with open(p, "w", encoding="utf-8") as fh:
        import json
        for r in rows_out:
            fh.write(json.dumps(r) + "\n")
    return rows_out


def _stats(xs: list[dict]) -> dict:
    if not xs:
        return {"n": 0}
    ex = [x["excess"] for x in xs]
    return {"n": len(xs), "beat_pct": sum(1 for e in ex if e > 0) / len(ex) * 100,
            "avg_ret": statistics.mean(x["ret"] for x in xs), "avg_excess": statistics.mean(ex),
            "worst": min(x["ret"] for x in xs), "ended_early": sum(1 for x in xs if x["ended_early"])}


def _rank(xs: list[float]) -> list[float]:
    order = sorted(range(len(xs)), key=lambda i: xs[i])
    r = [0.0] * len(xs)
    i = 0
    while i < len(order):
        j = i
        while j + 1 < len(order) and xs[order[j + 1]] == xs[order[i]]:
            j += 1
        for k in range(i, j + 1):
            r[order[k]] = (i + j) / 2
        i = j + 1
    return r


def spearman(xs: list[float], ys: list[float]) -> float | None:
    if len(xs) < 5:
        return None
    rx, ry = _rank(xs), _rank(ys)
    mx, my = statistics.mean(rx), statistics.mean(ry)
    num = sum((a - mx) * (b - my) for a, b in zip(rx, ry))
    den = (sum((a - mx) ** 2 for a in rx) * sum((b - my) ** 2 for b in ry)) ** 0.5
    return num / den if den else None


def summarize(rows: list[dict], cfg: dict, mkt: str) -> dict:
    B = cfg["backtest"]
    horizons = B["horizons_in" if mkt == "IN" else "horizons_us"]
    q = [r for r in rows if r["qualified"]]
    out = {"market": mkt, "built": now_ist().isoformat(), "n_rows": len(rows), "n_dates": len({r["date"] for r in rows}),
           "qualified": {}, "bands": [], "horizons": horizons,
           "rf_unverified": sum(1 for r in q if r.get("rf_unverified"))}
    for h in horizons:
        out["qualified"][f"h{h}"] = _stats([r["fwd"][f"h{h}"] for r in q if r["fwd"].get(f"h{h}")])
        out.setdefault("all", {})[f"h{h}"] = _stats([r["fwd"][f"h{h}"] for r in rows if r["fwd"].get(f"h{h}")])
    for lo, hi in B["score_bands"]:
        band = {"lo": lo, "hi": hi}
        for h in horizons:
            band[f"h{h}"] = _stats([r["fwd"][f"h{h}"] for r in q if lo <= (r["overall"] or 0) < hi and r["fwd"].get(f"h{h}")])
        out["bands"].append(band)
    return out


def propose(rows: list[dict], cfg: dict, mkt: str) -> dict:
    """Category weights nudged by each category's rank correlation with forward excess return; overall_min that
    maximises the hit rate with n >= min_n. A PROPOSAL only."""
    B = cfg["backtest"]
    h = B["alert_horizon_in"] if mkt == "IN" else B["alert_horizon_us"]
    usable = [r for r in rows if r["fwd"].get(f"h{h}")]
    rho = {}
    for c in cfg["categories"]:
        pairs = [(r["cats"][c], r["fwd"][f"h{h}"]["excess"]) for r in usable if r["cats"].get(c) is not None]
        rho[c] = spearman([p[0] for p in pairs], [p[1] for p in pairs]) if pairs else None
    w = {c: cfg["categories"][c]["weight"] * (1 + max(-0.5, min(0.5, 2 * (rho[c] or 0)))) for c in cfg["categories"]}
    tot = sum(w.values())
    weights = {c: round(v / tot * 100) for c, v in w.items()}
    best = None
    for thr in (70, 75, 80, 85, 90):
        sel = [r["fwd"][f"h{h}"] for r in usable if (r["overall"] or 0) >= thr and r["qualified"]]
        s = _stats(sel)
        if s["n"] >= B["min_n"] and (best is None or s["beat_pct"] > best[1]["beat_pct"]):
            best = (thr, s)
    return {"market": mkt, "horizon_years": h, "rank_correlation": rho, "weights": weights,
            "overall_min": best[0] if best else None, "overall_min_stats": best[1] if best else None,
            "n_usable": len(usable)}


def build_proposal(summaries: dict, proposals: dict, cfg: dict) -> dict:
    """Merged proposal across markets (weights averaged; threshold the stricter of the two)."""
    ws = [p["weights"] for p in proposals.values() if p.get("n_usable")]
    overrides: dict = {}
    if ws:
        overrides["categories"] = {c: {"weight": round(statistics.mean(w[c] for w in ws))} for c in cfg["categories"]}
    thr = [p["overall_min"] for p in proposals.values() if p.get("overall_min")]
    if thr:
        overrides["alert"] = {"overall_min": max(thr)}
    prop = {"proposed_at": now_ist().isoformat(), "overrides": overrides, "summaries": summaries, "detail": proposals}
    # The point-in-time walk-forward verdict (auto_backtest) owns proposal.json: this backtest runs on today's
    # universe (survivor-biased), so it must never replace that verdict behind /growth approve.
    if (store.load_json("proposal.json", None) or {}).get("source") == "pit_walk_forward":
        store.save_json("proposal_monthly.json", prop)
    else:
        store.save_json("proposal.json", prop)
    store.save_json("backtest_summary.json", {m: s for m, s in summaries.items()})
    return prop


def approve() -> dict | None:
    prop = store.load_json("proposal.json", None)
    if not prop or not prop.get("overrides"):
        return None
    prop["approved_at"] = now_ist().isoformat()
    store.save_json("approved_calibration.json", prop)
    return prop


def render(summaries: dict, prop: dict | None, cfg: dict) -> str:
    lines = ["Backtest summary (point-in-time; filing dates only)"]
    for mkt, s in summaries.items():
        lines.append(f"\n{mkt}: {s['n_rows']} company-dates over {s['n_dates']} dates")
        for h in s["horizons"]:
            q, a = s["qualified"].get(f"h{h}", {}), s.get("all", {}).get(f"h{h}", {})
            if q.get("n"):
                lines.append(f"  {h}y alert picks: n={q['n']}, beat index {q['beat_pct']:.0f}%, avg {q['avg_ret']:+.1f}% "
                             f"(excess {q['avg_excess']:+.1f}%), worst {q['worst']:+.1f}%, stopped trading {q['ended_early']}")
            else:
                lines.append(f"  {h}y alert picks: n=0")
            if a.get("n"):
                lines.append(f"  {h}y all scored: n={a['n']}, beat index {a['beat_pct']:.0f}%")
        if mkt == "US":
            lines.append("  US backtest: 1 yr only (2 years of prices on the free tier)")
    if prop and prop.get("overrides"):
        lines.append(f"\nPROPOSED (not applied; /growth approve): {prop['overrides']}")
    return "\n".join(lines)
