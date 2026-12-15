"""Track record of live alerts: return vs index after 3, 6, 12, 36 months (/growth accuracy). Recorded silently."""

from __future__ import annotations

from datetime import date, timedelta

from . import store
from .metrics import _close_on

INDEX_SYM = "^INDEX"


def record(a: dict, today: date, kind: str) -> None:
    mkt = a["market"]
    px = store.load_prices(mkt, a["symbol"])
    ix = store.load_prices(mkt, INDEX_SYM)
    store.append_jsonl("alerts_log.jsonl", {
        "key": a["key"], "market": mkt, "symbol": a["symbol"], "date": today.isoformat(), "kind": kind,
        "price": px[-1][1] if px else None, "price_date": px[-1][0] if px else None,
        "index": ix[-1][1] if ix else None, "score": a["overall"], "confidence": a["confidence"]})


def _add_months(d: date, m: int) -> date:
    y, mo = divmod(d.month - 1 + m, 12)
    return date(d.year + y, mo + 1, min(d.day, 28))


def summary(today: date, horizons: list[int]) -> dict:
    rows = [r for r in store.read_jsonl("alerts_log.jsonl") if r.get("price")]
    out: dict = {"n": len(rows), "rows": []}
    for h in horizons:
        ex = []
        for r in rows:
            d0 = date.fromisoformat(r["date"])
            d1 = _add_months(d0, h)
            if d1 > today:
                continue
            px = store.load_prices(r["market"], r["symbol"], d1 + timedelta(days=1))
            ix = store.load_prices(r["market"], INDEX_SYM, d1 + timedelta(days=1))
            p1, i1 = _close_on(px, d1), _close_on(ix, d1)
            if p1 is None or i1 is None or not r.get("index"):
                continue
            ex.append((p1 / r["price"] - 1) * 100 - (i1 / r["index"] - 1) * 100)
        out[f"m{h}"] = {"n": len(ex), "beat": sum(1 for x in ex if x > 0),
                        "beat_pct": (sum(1 for x in ex if x > 0) / len(ex) * 100) if ex else 0,
                        "avg_excess": sum(ex) / len(ex) if ex else 0, "worst": min(ex) if ex else 0}
    for r in sorted(rows, key=lambda r: r["date"], reverse=True):
        px = store.load_prices(r["market"], r["symbol"])
        ix = store.load_prices(r["market"], INDEX_SYM)
        ret = (px[-1][1] / r["price"] - 1) * 100 if px else None
        idx = (ix[-1][1] / r["index"] - 1) * 100 if ix and r.get("index") else None
        out["rows"].append({"symbol": r["symbol"], "date": r["date"], "ret": ret, "idx": idx if idx is not None else 0.0})
    return out
