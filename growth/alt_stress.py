"""TEST-ONLY robustness of the top-30 momentum portfolio: liquidity / market-cap floors, slippage, split periods.

Needs the rows from growth.alt_backtest with `liq` (median traded value, Rs) and `mcap` (Rs). Net = costs + tax as in
alt_costs, plus slippage per side. Halves are separate simulations (own start, own liquidation): rebalances Nov 2018 -
Nov 2021 (held to Feb 2022) and Feb 2022 - Nov 2025 (held to Feb 2026). Nifty200 Momentum 30 exists in NSE's file only from
Aug 2020, so the first half is compared with it on the Aug 2020 - Feb 2022 overlap only.
"""

from __future__ import annotations

import json
from datetime import date

from . import alt_costs as ac
from .config import data_path

N, CAPITAL = 30, 1_000_000
SLIPS = (0.0, 0.005, 0.01)
FLOORS = [("base universe (Rs 1 Cr, Rs 500 Cr)", None),
          ("traded value >= Rs 5 Cr", lambda r: (r.get("liq") or 0) >= 5e7),
          ("mcap >= Rs 2,000 Cr", lambda r: (r.get("mcap") or 0) >= 2e10),
          ("both", lambda r: (r.get("liq") or 0) >= 5e7 and (r.get("mcap") or 0) >= 2e10)]
PERIODS = [("full", None, None), ("half 1 Nov 2018-Nov 2021", None, "2021-11-30"), ("half 2 Feb 2022-Nov 2025", "2022-02-28", None)]


def _sub(rows, lo, hi):
    return [r for r in rows if (lo is None or r["date"] >= lo) and (hi is None or r["date"] <= hi)]


def pool_size(rows: list[dict], pred) -> float:
    by: dict[str, int] = {}
    for r in rows:
        if r["hard_ok"] and r["mom"] is not None and (pred is None or pred(r)):
            by[r["date"]] = by.get(r["date"], 0) + 1
    return sum(by.values()) / len(by) if by else 0.0


def run(rows: list[dict]) -> tuple[str, dict]:
    cache = ac.mom30_marks([d for d, _v in ac.index_marks(rows, 1.0)])
    res: dict = {}
    out = [f"TEST-ONLY stress, top {N} momentum, Rs {CAPITAL / 1e5:.0f} lakh, net of costs 0.2%/side + slippage + tax.", ""]
    for pname, lo, hi in PERIODS:
        sub = _sub(rows, lo, hi)
        base = ac.index_marks(sub, 1.0)
        n5 = ac.metrics(base)
        m30 = [(d, cache[d.isoformat()]) for d, _v in base if d.isoformat() in cache and d >= ac.MOM30_FROM]
        m30m = ac.metrics(m30) if len(m30) >= 13 else None
        out.append(f"== {pname}: {base[0][0]}..{base[-1][0]} ==")
        out.append(f"  Nifty 500: CAGR {ac._f(n5['cagr'])}, DD {ac._f(n5['mdd'])}, worst12m {ac._f(n5['w12'])}")
        out.append("  Nifty200 Mom30: " + ("n/a (before Aug 2020)" if m30m is None else
                   f"CAGR {ac._f(m30m['cagr'])}, DD {ac._f(m30m['mdd'])}, worst12m {ac._f(m30m['w12'])} "
                   f"over {m30[0][0]}..{m30[-1][0]}"))
        for fname, pred in FLOORS:
            out.append(f"  [{fname}] avg eligible names/date {pool_size(sub, pred):.0f}")
            for slip in SLIPS:
                marks = ac.simulate(sub, N, CAPITAL, True, True, slip, pred)["marks"]
                m = ac.metrics(marks)
                ov = ac.metrics(marks, ac.MOM30_FROM) if m30m is not None else None
                vs = "" if ov is None or m30m is None else f" | vs Mom30 on its window: {ac._f(ov['cagr'])} vs {ac._f(m30m['cagr'])} ({ov['cagr'] - m30m['cagr']:+.1f} pts)"
                out.append(f"    slippage {slip * 100:.1f}%/side: net CAGR {ac._f(m['cagr'])} ({m['cagr'] - n5['cagr']:+.1f} pts vs Nifty 500), "
                           f"DD {ac._f(m['mdd'])}, worst12m {ac._f(m['w12'])}{vs}")
                res[(pname, fname, slip)] = {"cagr": m["cagr"], "n5": n5["cagr"], "m30": m30m["cagr"] if m30m else None,
                                             "ov": ov["cagr"] if ov else None}
        out.append("")
    return "\n".join(out), res


def summary(res: dict) -> str:
    """One short Telegram text: net CAGR by floor and slippage, per period, and the >=3 pts vs Mom30 test."""
    L = ["Momentum top-30 stress (TEST-ONLY, alerts stay off). Net CAGR after costs+slippage+tax, Rs 10 lakh."]
    for pname, _lo, _hi in PERIODS:
        ref = next(v for (p, _f, _s), v in res.items() if p == pname)
        m30 = "n/a" if ref["m30"] is None else f"{ref['m30']:+.1f}%"
        L.append(f"{pname}: Nifty500 {ref['n5']:+.1f}%, Mom30 {m30}" + (" (Aug 2020+ only)" if "half 1" in pname else ""))
        for fname, _pred in FLOORS:
            v = [res[(pname, fname, sl)]["cagr"] for sl in SLIPS]
            L.append(f" {fname.split(' (')[0]}: " + " / ".join(f"{x:+.1f}%" for x in v) + "  (slip 0 / 0.5 / 1%)")
    L.append("Test: net CAGR beats Mom30 by 3+ pts in BOTH halves (half 1 on Aug 2020-Feb 2022 only):")
    for fname, _pred in FLOORS:
        r = []
        for sl in SLIPS:
            ok = True
            for pname in (PERIODS[1][0], PERIODS[2][0]):
                v = res[(pname, fname, sl)]
                ok &= v["ov"] is not None and v["m30"] is not None and v["ov"] - v["m30"] >= 3
            r.append("PASS" if ok else "FAIL")
        L.append(f" {fname.split(' (')[0]}: " + " / ".join(r))
    L.append("Full text: ~/growth-pit-data/alt_stress_report.txt on the VM.")
    return "\n".join(L)


def main() -> None:
    import sys
    rows = [json.loads(line) for line in open(data_path("alt_backtest_rows_IN.jsonl"), encoding="utf-8")]
    if not any(r.get("mcap") for r in rows):
        raise SystemExit("rows lack liq/mcap: rebuild with growth.alt_backtest first")
    text, res = run(rows)
    data_path("alt_stress_report.txt").write_text(text, encoding="utf-8")
    print(text)
    if "--send" in sys.argv:
        from . import growth_job
        growth_job.send(summary(res), "alt_stress_summary", False)


if __name__ == "__main__":
    main()
