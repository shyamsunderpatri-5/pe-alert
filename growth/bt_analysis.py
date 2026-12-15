"""Backtest analysis on point-in-time rows (backtest.run(pit=True)).

- Benchmark: the equal-weighted average forward return of ALL universe stocks on the same date (removes sample and
  size bias; the index is also shown).
- Each company counts once per calendar year in every group (the first row of that year), so a stock that keeps
  qualifying (NCC 3x in a year) does not dominate.
- Components: each category score, quintiles formed within each date; per-date rank correlation (IC) with excess
  return over the universe average.
- Walk-forward: weights + overall threshold chosen on as-of dates up to train_end, tested on later dates only.
"""

from __future__ import annotations

import math
import statistics
from collections import defaultdict

from .backtest import spearman

CATS = ("growth", "demand", "quality", "balance", "management", "valuation", "momentum")


def wilson(k: int, n: int, z: float = 1.96) -> tuple[float, float]:
    if not n:
        return 0.0, 0.0
    p = k / n
    d = 1 + z * z / n
    c = p + z * z / (2 * n)
    h = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n))
    return (c - h) / d * 100, (c + h) / d * 100


def add_universe_excess(rows: list[dict], horizons: list[int]) -> None:
    """row["xu"][h] = return minus the equal-weighted average of all universe rows on the same date."""
    by = defaultdict(list)
    for r in rows:
        by[r["date"]].append(r)
    for _d, rs in by.items():
        for h in horizons:
            k = f"h{h}"
            vals = [r["fwd"][k]["ret"] for r in rs if r["fwd"].get(k)]
            avg = statistics.mean(vals) if vals else None
            for r in rs:
                r.setdefault("xu", {})[k] = (r["fwd"][k]["ret"] - avg) if (avg is not None and r["fwd"].get(k)) else None
                r.setdefault("uavg", {})[k] = avg


def once_per_year(rows: list[dict]) -> list[dict]:
    seen, out = set(), []
    for r in sorted(rows, key=lambda r: r["date"]):
        k = (r["symbol"], r["date"][:4])
        if k not in seen:
            seen.add(k)
            out.append(r)
    return out


def stats(rows: list[dict], h: int) -> dict:
    k = f"h{h}"
    rs = [r for r in once_per_year(rows) if r.get("xu", {}).get(k) is not None]
    if not rs:
        return {"n": 0}
    xu = [r["xu"][k] for r in rs]
    xi = [r["fwd"][k]["excess"] for r in rs]
    beat = sum(1 for x in xu if x > 0)
    lo, hi = wilson(beat, len(rs))
    return {"n": len(rs), "median_xu": statistics.median(xu), "mean_xu": statistics.mean(xu),
            "beat_u": beat / len(rs) * 100, "ci": (lo, hi), "median_xi": statistics.median(xi),
            "beat_i": sum(1 for x in xi if x > 0) / len(rs) * 100}


def quintiles(rows: list[dict], key) -> dict[int, list[dict]]:
    """Quintile (1 = lowest score) within each date."""
    by = defaultdict(list)
    for r in rows:
        v = key(r)
        if v is not None:
            by[r["date"]].append((v, r))
    out = defaultdict(list)
    for _d, vs in by.items():
        vs.sort(key=lambda t: t[0])
        n = len(vs)
        if n < 10:
            continue
        for i, (_v, r) in enumerate(vs):
            out[min(5, 1 + i * 5 // n)].append(r)
    return out


def mean_ic(rows: list[dict], key, h: int) -> tuple[float | None, int]:
    k = f"h{h}"
    by = defaultdict(list)
    for r in rows:
        v = key(r)
        if v is not None and r.get("xu", {}).get(k) is not None:
            by[r["date"]].append((v, r["xu"][k]))
    ics = [ic for vs in by.values() if len(vs) >= 10 and (ic := spearman([a for a, _ in vs], [b for _, b in vs])) is not None]
    return (statistics.mean(ics) if ics else None), len(ics)


def score_with(r: dict, w: dict) -> float | None:
    num = den = 0.0
    for c, wt in w.items():
        s = r["cats"].get(c)
        if s is None or wt <= 0:
            continue
        num += s * wt
        den += wt
    return num / den if den else None


def train_weights(rows: list[dict], h: int) -> dict:
    """Non-negative weights proportional to each category's mean IC on the training rows (a category with a
    negative IC gets 0: no sign flips, to limit over-fitting)."""
    w = {}
    for c in CATS:
        ic, _n = mean_ic(rows, lambda r, c=c: r["cats"].get(c), h)
        w[c] = max(0.0, ic or 0.0)
    tot = sum(w.values())
    return {c: round(v / tot * 100, 1) for c, v in w.items()} if tot else {}


def alert_group(rows: list[dict], w: dict, thr: float) -> list[dict]:
    return [r for r in rows if r.get("ok_wo_overall") and (s := score_with(r, w)) is not None and s >= thr]


def walk_forward(rows: list[dict], cfg: dict, train_end: str = "2022-12-31", h: int = 1, min_n: int = 15) -> dict:
    train = [r for r in rows if r["date"] <= train_end]
    test = [r for r in rows if r["date"] > train_end]
    w = train_weights(train, h) or {c: cfg["categories"][c]["weight"] for c in CATS}
    best = None
    for thr in range(50, 91, 5):
        s = stats(alert_group(train, w, thr), h)
        if s["n"] >= min_n and (best is None or s["median_xu"] > best[1]["median_xu"]):
            best = (thr, s)
    thr = best[0] if best else 80
    cur_w = {c: cfg["categories"][c]["weight"] for c in CATS}
    out = {"train_end": train_end, "h": h, "weights": w, "threshold": thr, "train": best[1] if best else {"n": 0},
           "test_alert": stats(alert_group(test, w, thr), h),
           "test_current_rules": stats([r for r in test if r.get("qualified_if_step_ok")], h),
           "test_current_weights_same_thr": stats(alert_group(test, cur_w, thr), h)}
    # top decile by the trained score, no other gates (does the score itself rank?)
    dec = []
    by = defaultdict(list)
    for r in test:
        if (s := score_with(r, w)) is not None:
            by[r["date"]].append((s, r))
    for vs in by.values():
        vs.sort(key=lambda t: -t[0])
        dec += [r for _s, r in vs[: max(1, len(vs) // 10)]]
    out["test_top_decile"] = stats(dec, h)
    out["passes"] = _passes(out["test_alert"])
    return out


def _passes(s: dict) -> bool:
    """Alerts may be switched on only if the out-of-sample alert group beats the universe average convincingly:
    median excess > 0 and the 95% CI of the beat rate above 50%."""
    return bool(s.get("n")) and s["median_xu"] > 0 and s["ci"][0] > 50


def _line(name: str, s: dict) -> str:
    if not s.get("n"):
        return f"  {name:<34} n=0"
    return (f"  {name:<34} n={s['n']:<4} median vs universe {s['median_xu']:+6.1f}%  beat universe {s['beat_u']:3.0f}% "
            f"(CI {s['ci'][0]:.0f}-{s['ci'][1]:.0f}%)  median vs index {s['median_xi']:+6.1f}%")


def report(rows: list[dict], cfg: dict, coverage: dict | None = None) -> str:
    horizons = cfg["backtest"]["horizons_in"]
    add_universe_excess(rows, horizons)
    L = [f"Point-in-time India backtest: {len(rows)} company-dates, {len({r['date'] for r in rows})} dates, "
         f"{len({r['symbol'] for r in rows})} companies (each counted once per year in every group below)"]
    if coverage:
        sp = [v["filled"] / v["screen_passed"] * 100 for v in coverage.values() if v["screen_passed"]]
        if sp:
            L.append(f"Sample: {statistics.mean(sp):.0f}% of the stocks passing the price/liquidity screen have filled "
                     f"history (range {min(sp):.0f}-{max(sp):.0f}% across dates)")
    for h in horizons:
        L.append(f"\n== {h}-year forward (benchmark: equal-weighted universe average on the same date) ==")
        L.append(_line("current alert rule", stats([r for r in rows if r.get("qualified_if_step_ok")], h)))
        L.append(_line("  same, jump-check strict", stats([r for r in rows if r.get("qualified")], h)))
        for lo, hi in ((0, 50), (50, 60), (60, 70), (70, 80), (80, 101)):
            L.append(_line(f"overall {lo}-{min(hi, 100) - 1}",
                           stats([r for r in rows if r["overall"] is not None and lo <= r["overall"] < hi], h)))
        L.append("  components (quintile 5 = highest score vs quintile 1; IC = mean per-date rank correlation):")
        for c in CATS:
            q = quintiles(rows, lambda r, c=c: r["cats"].get(c))
            s5, s1 = stats(q.get(5, []), h), stats(q.get(1, []), h)
            ic, nd = mean_ic(rows, lambda r, c=c: r["cats"].get(c), h)
            if not s5.get("n") or not s1.get("n"):
                L.append(f"    {c:<11} not enough data")
                continue
            verdict = "predicts" if (ic or 0) > 0.03 else "HURTS" if (ic or 0) < -0.03 else "no signal"
            L.append(f"    {c:<11} IC {ic:+.3f} ({nd} dates)  Q5 median {s5['median_xu']:+6.1f}% (n={s5['n']})  "
                     f"Q1 median {s1['median_xu']:+6.1f}% (n={s1['n']})  -> {verdict}")
        hot = [r for r in rows if all(r["cats"].get(c) is not None for c in ("growth", "momentum", "valuation"))]
        if hot:
            tg = lambda c, hi: {r["key"] + r["date"] for r in _tercile(hot, c, hi)}
            hx = tg("growth", True) & tg("momentum", True) & tg("valuation", False)
            grp = [r for r in hot if r["key"] + r["date"] in hx]
            L.append(_line("hot & expensive (G,Mom top 1/3, Val bottom 1/3)", stats(grp, h)))
            L.append(_line("everyone else", stats([r for r in hot if r["key"] + r["date"] not in hx], h)))
    wf = walk_forward(rows, cfg)
    L.append(f"\n== Walk-forward (weights + threshold chosen on dates <= {wf['train_end']}, tested after; 1 yr) ==")
    L.append(f"  trained weights: {wf['weights']}  threshold: overall >= {wf['threshold']}")
    L.append(_line("train: alert group", wf["train"]))
    L.append(_line("TEST: alert group (trained)", wf["test_alert"]))
    L.append(_line("TEST: current rules", wf["test_current_rules"]))
    L.append(_line("TEST: current weights, same thr", wf["test_current_weights_same_thr"]))
    L.append(_line("TEST: top 10% by trained score", wf["test_top_decile"]))
    L.append(f"  -> alerts may go on: {'YES' if wf['passes'] else 'NO'} (rule: out-of-sample median excess > 0 and "
             f"beat-rate CI above 50%)")
    return "\n".join(L)


def _tercile(rows: list[dict], cat: str, top: bool) -> list[dict]:
    by = defaultdict(list)
    for r in rows:
        by[r["date"]].append(r)
    out = []
    for rs in by.values():
        rs = sorted(rs, key=lambda r: r["cats"][cat])
        k = max(1, len(rs) // 3)
        out += rs[-k:] if top else rs[:k]
    return out
