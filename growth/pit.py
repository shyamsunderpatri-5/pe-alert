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
        return (r.get("end"), r.get("months"))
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
        sort_key = (lambda r: (r.get("end") or "", r.get("months") or 0)) if kind == "periods" else \
            (lambda r: r.get("date") or r.get("filed") or "")
        out[kind] = sorted(best.values(), key=sort_key)
    out["as_of"] = cut
    filed = [str(r.get("filed"))[:10] for kind in ("periods", "balance", "holdings") for r in out[kind] if r.get("filed")]
    out["data_date"] = max(filed) if filed else None
    return out
