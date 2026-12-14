"""Massive (ex-Polygon) Stocks Basic: grouped daily bars — one call = the whole US market for one day.

Terms: personal, non-commercial use; data stays on this server (per-symbol price files) and only derived results
(returns, averages) appear in messages. The API key travels in the Authorization header, never in a URL or log.
Free tier: end-of-day, 2 years of history, assumed 5 calls/min (HTTP 429 -> back-off, logged in rate_limits.jsonl).
"""

from __future__ import annotations

import json
from datetime import date

from ..fetch import FetchError, GrowthFetcher

SRC = "massive"


def parse_grouped(j: dict, keep: set[str] | None) -> dict[str, tuple[float, float]]:
    """ticker -> (close, dollar volume) for the tickers in `keep` (all when None)."""
    out = {}
    for r in j.get("results") or []:
        t, c, v = r.get("T"), r.get("c"), r.get("v")
        if not t or c is None or (keep is not None and t not in keep):
            continue
        vw = r.get("vw") or c
        out[t] = (float(c), float(vw) * float(v or 0))
    return out


def fetch_day(f: GrowthFetcher, cfg: dict, d: date, keep: set[str] | None) -> dict | None:
    """Prices for one US trading day; None when the market was closed (no results)."""
    url = cfg["sources"]["massive"]["grouped"].format(day=d.isoformat())
    j = json.loads(f.get_bytes(url, SRC, "massive"))
    if not j.get("results"):
        if j.get("status") in ("OK", "DELAYED") or j.get("resultsCount") == 0:
            return None
        raise FetchError(f"massive: unexpected response status {j.get('status')}")
    return parse_grouped(j, keep)
