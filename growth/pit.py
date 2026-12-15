"""Point-in-time view of a company's facts: only what was public on a given date.

Every stored record carries `filed` (the date it became public: NSE broadcast date, SEC filing date). A view at
date D drops every record filed after D; where one period was reported more than once (revisions, restatements,
comparatives in later filings), the latest version filed on or before D wins. The backtest and the live scan use
the same view, so no future data can leak into a past score.

Facts layout (all money in the market's currency, absolute units):
  periods:  [{start, end, months (3|6|9|12), filed, basis, revenue, gross_profit, ebitda, ebit, pat, interest, da,
              ocf, capex}]
  balance:  [{date, filed, equity, debt, cash, receivables, inventory, shares}]
  holdings: [{date, filed, promoter, pledged, mf, fii, dii, insider_pct, inst_pct}]
  insider:  [{date, filed, buy_value, sell_value}]
  events:   [{date, filed, type, text, url}]
  order_book: [{date, filed, value, inflow_growth, url, text}]
"""

from __future__ import annotations

from datetime import date


def _key(kind: str, r: dict):
    if kind == "periods":
        return (r.get("end"), r.get("months"), r.get("basis"))
    if kind in ("balance", "holdings", "order_book"):
        return r.get("date")
    return id(r)  # events / insider: every record counts once


def _filed_ok(r: dict, cut: str | None) -> bool:
    f = r.get("filed")
    if cut is None:
        return True
    return bool(f) and str(f)[:10] <= cut


def view(facts: dict, as_of: date | None) -> dict:
    cut = as_of.isoformat() if as_of else None
    out = {k: v for k, v in facts.items() if not isinstance(v, list)}
    for kind in ("periods", "balance", "holdings", "insider", "events", "order_book"):
        best: dict = {}
        for r in facts.get(kind) or []:
            if not _filed_ok(r, cut):
                continue
            k = _key(kind, r)
            cur = best.get(k)
            if cur is None or str(r.get("filed", "")) >= str(cur.get("filed", "")):
                best[k] = r
        rows = list(best.values())
        if kind == "periods":
            rows = one_basis(fill_quarters(drop_cumulative_copies(rows)))  # rebuild within each basis first
        sort_key = (lambda r: (r.get("end") or "", r.get("months") or 0)) if kind == "periods" else \
            (lambda r: r.get("date") or r.get("filed") or "")
        out[kind] = sorted(rows, key=sort_key)
    from .validate import restatements
    out["restatements"] = restatements(facts.get("periods") or [], cut)
    out["as_of"] = cut
    filed = [str(r.get("filed"))[:10] for kind in ("periods", "balance", "holdings") for r in out[kind] if r.get("filed")]
    out["data_date"] = max(filed) if filed else None
    return out


# -- period clean-up (shared by the live scan and the backtest; uses only the rows visible at the view date) --------
FIELDS = ("revenue", "gross_profit", "ebitda", "ebit", "pat", "interest", "da", "ocf", "capex")


def drop_cumulative_copies(rows: list[dict]) -> list[dict]:
    """Filer error seen at NSE (MTAR Sep-2026, KWIL Dec-2025): the half-year / nine-month figure copied into the
    quarter context of the same filing. A 3-month row whose revenue equals a longer period's revenue (same filing,
    same end date) is not a quarter: drop it (fill_quarters rebuilds it from the cumulative figures)."""
    longer = {(r.get("src"), r["end"], r.get("revenue")) for r in rows if (r.get("months") or 0) > 3 and r.get("revenue")}
    return [r for r in rows if not (r.get("months") == 3 and r.get("revenue")
                                    and (r.get("src"), r["end"], r["revenue"]) in longer)]


def one_basis(rows: list[dict], recent: int = 8) -> list[dict]:
    """Growth must compare like with like. Company basis = consolidated if it covers every one of the latest
    `recent` quarter-ends (or all there are), else standalone if that does, else whichever covers more. Each period
    then uses that basis when reported in it, the other basis only when it is all there is."""
    bases = {r.get("basis") for r in rows}
    if len(bases) <= 1:
        return rows
    ends = sorted({r["end"] for r in rows if r.get("months") == 3}, reverse=True)[:recent]
    cover = {b: sum(any(r["end"] == e and r.get("months") == 3 and r.get("basis") == b for r in rows) for e in ends)
             for b in ("consolidated", "standalone")}
    basis = ("consolidated" if cover["consolidated"] == len(ends) else
             "standalone" if cover["standalone"] == len(ends) else max(cover, key=cover.get))
    by: dict = {}
    for r in rows:
        k = (r["end"], r.get("months"))
        if k not in by or (r.get("basis") == basis and by[k].get("basis") != basis):
            by[k] = r
    return list(by.values())


def fill_quarters(rows: list[dict]) -> list[dict]:
    """A quarter missing (or dropped above) is rebuilt as cumulative(n) - cumulative(n-3) of the same financial
    year (6m - Q1, 9m - 6m, 12m - 9m). Filed = the later of the two filings, so it is never visible earlier."""
    have = {(r["end"], r.get("months"), r.get("basis")) for r in rows}
    idx = {(r.get("start"), r["end"], r.get("months"), r.get("basis")): r for r in rows}
    out = list(rows)
    for r in rows:
        m = r.get("months") or 0
        if m <= 3 or (r["end"], 3, r.get("basis")) in have:
            continue
        prev = next((p for (s, e, pm, b), p in idx.items() if s == r.get("start") and pm == m - 3 and e < r["end"]
                     and b == r.get("basis")), None)
        if prev is None:
            continue
        q = {"start": prev["end"], "end": r["end"], "months": 3, "basis": r.get("basis"), "derived": True,
             "filed": max(str(r.get("filed")), str(prev.get("filed"))), "src": r.get("src")}
        for k in FIELDS:
            a, b = r.get(k), prev.get(k)
            q[k] = None if a is None or b is None else a - b
        out.append(q)
        have.add((r["end"], 3, r.get("basis")))
    # backwards: first quarter of the year missing, half-year and second quarter filed -> Q1 = H1 - Q2
    from datetime import date as _date, timedelta as _td
    for r in list(out):
        if r.get("months") != 6 or r.get("derived"):
            continue
        q2 = next((x for x in out if x.get("months") == 3 and x["end"] == r["end"] and x.get("basis") == r.get("basis")
                   and not x.get("derived")), None)
        if not q2 or not q2.get("start"):
            continue
        q1_end = (_date.fromisoformat(q2["start"]) - _td(days=1)).isoformat()
        if (q1_end, 3, r.get("basis")) in have:
            continue
        q = {"start": r.get("start"), "end": q1_end, "months": 3, "basis": r.get("basis"), "derived": True,
             "filed": max(str(r.get("filed")), str(q2.get("filed"))), "src": r.get("src")}
        for k in FIELDS:
            a, b = r.get(k), q2.get(k)
            q[k] = None if a is None or b is None else a - b
        out.append(q)
        have.add((q1_end, 3, r.get("basis")))
    return out
