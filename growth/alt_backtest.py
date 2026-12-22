"""TEST-ONLY alternative strategies on the same point-in-time India walk-forward framework (no alerts, no proposal).

1. momentum   : 12-1 month relative strength (close 30d ago / close 365d ago), top decile of the date's eligible stocks,
                quarterly rebalance (the as-of dates), hard filters only (liquidity/market cap via the universe screen,
                promoter pledge, going-concern warning).
2. compounder : revenue AND diluted EPS growth >= 15% in each of the last N consecutive fiscal years (N=5 and N=10; N=3
                shown as an extra because the filings only start in FY2018), latest-year OCF > 0, P/E <= 40 (fixed in
                advance, not tuned), hard filters.
3. combo      : compounder (N=5) AND 12-1 momentum > 0.

Benchmarks: equal-weighted average of ALL universe stocks on the same date (as in bt_analysis) and the Nifty 500.
Each company counts once per calendar year in the per-pick statistics (bt_analysis.once_per_year). Portfolio
drawdown: equal-weighted, bought at each as-of date, marked month-end, cash (0%) when a strategy has no picks.
"""

from __future__ import annotations

import json
import logging
import math
import statistics
from datetime import date, timedelta

from . import backtest, metrics as mt, pipeline, pit_universe, store
from . import bt_analysis as ba
from .config import data_path, load_config

logger = logging.getLogger("growth.alt_backtest")
GROWTH_MIN = 15.0
PE_MAX = 40.0
STRATS = [
    ("1 momentum 12-1, top decile", lambda r: r.get("s_mom")),
    ("2a compounder 5y+ (rev & EPS >=15%/yr, OCF>0, P/E<=40)", lambda r: r.get("s_c5")),
    ("2b compounder 10y+ (same)", lambda r: r.get("s_c10")),
    ("2x extra: compounder 3y+ (same)", lambda r: r.get("s_c3")),
    ("3a combo: compounder 5y+ AND 12-1 momentum > 0", lambda r: r.get("s_c5m")),
    ("3x extra: compounder 3y+ AND 12-1 momentum > 0", lambda r: r.get("s_c3m")),
]


def _px_at(px: list, when: date):
    """Last close on or before `when`, however stale (a delisted stock keeps its last price)."""
    iso, best = when.isoformat(), None
    for d, c, _v in px:
        if d > iso:
            break
        best = c
    return best


def _month_end(d: date, k: int) -> date:
    """Last day of the month k months after d's month."""
    y, m = divmod(d.year * 12 + d.month - 1 + k + 1, 12)
    return date(y, m + 1, 1) - timedelta(days=1)


def momentum_12_1(adj: list, d: date) -> float | None:
    a, b = mt._close_on(adj, d - timedelta(days=30)), mt._close_on(adj, d - timedelta(days=365))
    return None if not a or not b else (a / b - 1) * 100


def streak(v: dict, prices: list, adj: list, d: date) -> int:
    """Consecutive most-recent fiscal years in which revenue AND diluted EPS grew >= 15% (point-in-time view)."""
    ans = sorted({a["end"]: a for a in mt.annuals(v)}.values(), key=lambda a: a["end"])
    if not ans or (d - mt._d(ans[-1]["end"])).days > 540:
        return 0
    R = mt.share_basis(prices, adj)
    n = 0
    for cur, prev in zip(reversed(ans), reversed(ans[:-1])):
        if not 330 <= (mt._d(cur["end"]) - mt._d(prev["end"])).days <= 400:
            break
        rg = mt._g(cur.get("revenue"), prev.get("revenue"))
        if rg is None or rg < GROWTH_MIN or not (prev.get("revenue") or 0) > 0:
            break
        if not (cur.get("eps") and prev.get("eps") and cur["eps"] > 0 and prev["eps"] > 0):
            break
        pe_ = prev["eps"] * R(prev.get("filed") or prev["end"]) / R(cur.get("filed") or cur["end"])
        if cur.get("pat") and prev.get("pat") and pe_ > 0:
            ratio = (cur["pat"] / cur["eps"]) / (prev["pat"] / pe_)  # implied share count may not jump > 2x (split)
            if not 0.5 <= ratio <= 2.0:
                break
        eg = (cur["eps"] / pe_ - 1) * 100 if pe_ > 0 else None
        if eg is None or eg < GROWTH_MIN:
            break
        n += 1
    return n


def screen_row(facts: dict, d: date, manual: dict, cfg: dict) -> tuple[dict, dict] | None:
    """(point-in-time view, metrics) if the stock is in the universe on d, else None (shared with paper_momentum)."""
    v, m = pipeline.metrics_for("IN", facts, d, manual, cfg, backtest=True)
    if m.get("revenue_ttm") is None or sum(1 for p in v["periods"] if p["months"] == 3) < 4:
        return None
    ok, _w = pipeline.in_universe("IN", {**facts, "status": "full"}, m, cfg, None, d)
    return (v, m) if ok else None


def hard_filters(v: dict, m: dict) -> bool:
    return not m.get("pledged") and not any(e["type"] == "going_concern" for e in v.get("events") or [])


def build_rows(cfg: dict, today: date, manual: dict) -> list[dict]:
    dates = backtest.as_of_dates(cfg, "IN", today)
    horizons = cfg["backtest"]["horizons_in"]
    filled = {r["symbol"] for r in pit_universe.load_pool()}
    syms = [s for s in store.list_facts("IN") if s in filled and pit_universe.usable(store.load_facts("IN", s))]
    ix = store.load_prices("IN", pipeline.INDEX)
    rows: list[dict] = []
    for i, s in enumerate(syms):
        facts = store.load_facts("IN", s)
        if not facts or facts.get("status") in ("excluded", "new"):
            continue
        full = store.load_prices("IN", s, adjusted=True)
        for d in dates:
            row = screen_row(facts, d, manual, cfg)
            if not row:
                continue
            v, m = row
            adj = store.load_prices("IN", s, d, adjusted=True)
            px = store.load_prices("IN", s, d)
            p0, i0 = mt._close_on(full, d), mt._close_on(ix, d)
            if not p0 or not i0:
                continue
            fwd = {f"h{h}": _fwd(full, ix, p0, i0, d, h) for h in horizons}
            path = [(_px_at(full, _month_end(d, k)), _px_at(ix, _month_end(d, k))) for k in (1, 2, 3)]
            hard_ok = hard_filters(v, m)
            st = streak(v, px, adj, d)
            ocf_pos = m.get("ocf") is not None and m["ocf"] > 0
            val_ok = m.get("pe") is not None and m["pe"] <= PE_MAX
            rows.append({"symbol": s, "date": d.isoformat(), "fwd": fwd, "hard_ok": hard_ok, "mom": momentum_12_1(adj, d),
                         "streak": st, "ocf_pos": ocf_pos, "val_ok": val_ok, "pe": m.get("pe"),
                         "pledge_unknown": m.get("pledged") is None, "liq": m.get("liquidity"), "mcap": m.get("mcap"),
                         "path": [[a / p0 if a else None, b / i0 if b else None] for a, b in path]})
        if (i + 1) % 200 == 0:
            logger.info("alt backtest: %d/%d symbols", i + 1, len(syms))
    flag(rows)
    return rows


def _fwd(px: list, ix: list, p0: float, i0: float, d: date, years: int) -> dict | None:
    d1 = d + timedelta(days=round(365.25 * years))
    p1, i1 = mt._close_on(px, d1), mt._close_on(ix, d1)
    if i1 is None:
        return None
    ended = False
    if p1 is None and px and d.isoformat() < px[-1][0] < d1.isoformat():
        p1, ended = px[-1][1], True
        i1 = mt._close_on(ix, date.fromisoformat(px[-1][0]))
    if p1 is None or i1 is None:
        return None
    r, ri = (p1 / p0 - 1) * 100, (i1 / i0 - 1) * 100
    return {"ret": r, "idx": ri, "excess": r - ri, "ended_early": ended}


def flag(rows: list[dict]) -> None:
    by: dict[str, list[dict]] = {}
    for r in rows:
        by.setdefault(r["date"], []).append(r)
    for rs in by.values():
        pool = sorted([r for r in rs if r["hard_ok"] and r["mom"] is not None], key=lambda r: -r["mom"])
        top = {id(r) for r in pool[:max(1, math.ceil(len(pool) * 0.10))]} if pool else set()
        for r in rs:
            comp = r["hard_ok"] and r["ocf_pos"] and r["val_ok"]
            r["s_mom"] = id(r) in top
            r["s_c3"], r["s_c5"], r["s_c10"] = (comp and r["streak"] >= n for n in (3, 5, 10))
            pos = r["mom"] is not None and r["mom"] > 0
            r["s_c5m"], r["s_c3m"] = r["s_c5"] and pos, r["s_c3"] and pos


def _curve(rows: list[dict], sel, dates: list[str], bench: str) -> list[float]:
    """Month-end equity curve (start 1.0). bench: 'sel' (the picks), 'univ' (all rows) or 'idx' (Nifty 500)."""
    eq, out = 1.0, [1.0]
    by: dict[str, list[dict]] = {}
    for r in rows:
        by.setdefault(r["date"], []).append(r)
    for d in dates:
        rs = by.get(d, [])
        picks = rs if bench in ("univ", "idx") else [r for r in rs if sel(r)]
        for k in range(3):
            if bench == "idx":
                vals = [r["path"][k][1] for r in rs[:1] if r["path"][k][1]]
            else:
                vals = [r["path"][k][0] for r in picks if r["path"][k][0]]
            out.append(eq * (statistics.mean(vals) if vals else 1.0))
        eq = out[-1]
    return out


def _mdd(c: list[float]) -> float:
    peak, worst = c[0], 0.0
    for x in c:
        peak = max(peak, x)
        worst = min(worst, x / peak - 1)
    return worst * 100


def _cagr(c: list[float], months: int) -> float | None:
    return None if months <= 0 or c[-1] <= 0 else (c[-1] ** (12 / months) - 1) * 100


def _pf(x: float | None) -> str:
    return "n/a" if x is None else f"{x:+.1f}%"


def report(rows: list[dict], cfg: dict) -> str:
    hz = cfg["backtest"]["horizons_in"]
    ba.add_universe_excess(rows, hz)
    dates = sorted({r["date"] for r in rows})
    months = 3 * len(dates)
    univ = _curve(rows, None, dates, "univ")
    idx = _curve(rows, None, dates, "idx")
    out = [f"TEST-ONLY alternative strategies (no alerts). India PIT walk-forward: {len(rows)} company-dates, "
           f"{len(dates)} as-of dates {dates[0]}..{dates[-1]}, {len({r['symbol'] for r in rows})} companies.",
           f"Max consecutive growth years seen in the data: {max((r['streak'] for r in rows), default=0)} "
           "(filings start FY2018, so a 10-year streak cannot occur).",
           f"Hard-filter note: promoter pledge unknown (treated as pass) on "
           f"{sum(r['pledge_unknown'] for r in rows) / len(rows) * 100:.0f}% of rows.",
           f"Universe equal-weight: CAGR {_pf(_cagr(univ, months))}, worst drawdown {_mdd(univ):.0f}%. "
           f"Nifty 500: CAGR {_pf(_cagr(idx, months))}, worst drawdown {_mdd(idx):.0f}% (month-end marks).", ""]
    for name, sel in STRATS:
        out.append(f"== {name} ==")
        picked = [r for r in rows if sel(r)]
        if not picked:
            out += ["  no qualifying stock on any date (n=0)", ""]
            continue
        act = sorted({r["date"] for r in picked})
        c = _curve(rows, sel, dates, "sel")
        out.append(f"  {len(picked)} picks over {len(act)} of {len(dates)} dates (avg {len(picked) / len(act):.1f}/date); "
                   f"portfolio CAGR {_pf(_cagr(c, months))} (cash when no pick), worst drawdown {_mdd(c):.0f}%")
        for h in hz:
            s = ba.stats(picked, h)
            if not s.get("n"):
                out.append(f"  {h}y: n=0")
                continue
            out.append(f"  {h}y: n={s['n']} (once/company-year), median vs universe {_pf(s['median_xu'])}, beat "
                       f"{s['beat_u']:.0f}% (95% CI {s['ci'][0]:.0f}-{s['ci'][1]:.0f}%), median vs Nifty 500 "
                       f"{_pf(s['median_xi'])}, beat Nifty {s['beat_i']:.0f}%")
        out.append("")
    return "\n".join(out)


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s")
    import sys
    cfg, today = load_config(), date.today()
    p = data_path("alt_backtest_rows_IN.jsonl")
    if "--report-only" in sys.argv:        # reuse the saved rows
        rows = [json.loads(line) for line in open(p, encoding="utf-8")]
        flag(rows)
    else:
        rows = build_rows(cfg, today, pipeline.load_manual())
        with open(p, "w", encoding="utf-8") as fh:
            for r in rows:
                fh.write(json.dumps(r) + "\n")
    text = report(rows, cfg)
    data_path("alt_backtest_report.txt").write_text(text, encoding="utf-8")
    print(text)


if __name__ == "__main__":
    main()
