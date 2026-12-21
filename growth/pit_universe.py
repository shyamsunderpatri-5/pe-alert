"""Point-in-time universe for the India backtest.

The live universe is "in the market-cap range TODAY". Backtesting on that list is biased: a company that scored
well in 2019 and then boomed is above the range today and missing; one that is in range today often got there by
rising. Here the universe at each past as-of date is every NSE stock that, on THAT date, passed the price floor and
liquidity filter and was in the market-cap range (shares from its own filings then x close then), whether it is
in range, out of range or delisted today.

pool(): stocks that passed the price + liquidity screen on at least one as-of date (from stored daily bhavcopy
prices; delisted symbols are in there too). Ordered by a fixed pseudo-random key, so any prefix is a random sample
and the fill can grow the sample night by night.
fill(): full filing history for pool stocks not filled yet (no stage-1 "out of range today" stop).
"""

from __future__ import annotations

import hashlib
import logging
from datetime import date

from . import pipeline, store
from .config import data_path
from .fetch import FetchError, GrowthFetcher

logger = logging.getLogger(__name__)
SEED = "pit-v1"


def _order(sym: str) -> str:
    return hashlib.sha1(f"{SEED}:{sym}".encode()).hexdigest()


def screen_on(px: list, d: date, cfg: dict) -> bool:
    """Price floor + median traded value over the last `liquidity_days` sessions, on date d (closes as traded)."""
    U, days = cfg["universe"]["IN"], cfg["universe"]["liquidity_days"]
    iso = d.isoformat()
    upto = [r for r in px if r[0] <= iso]
    if len(upto) < 20 or (d - date.fromisoformat(upto[-1][0])).days > 10:
        return False  # not trading around d
    last = upto[-days:]
    liq = sorted(v for _d, _c, v in last)[len(last) // 2]
    return upto[-1][1] >= U["min_price"] and liq >= U["min_median_traded_value"]


def build_pool(cfg: dict, dates: list[date], exclude: set[str] | None = None) -> list[dict]:
    """[{symbol, dates: [as-of dates it passed the screen]}] in fixed random order. Cached in pit_pool_IN.json."""
    exclude = exclude or set()
    out = []
    folder = store.price_file("IN", "x").parent
    for p in sorted(folder.glob("*.csv")):
        sym = p.stem
        if sym.startswith("_") or sym == pipeline.INDEX or sym in exclude:
            continue
        px = store.load_prices("IN", sym)
        ok = [d.isoformat() for d in dates if screen_on(px, d, cfg)]
        if ok:
            out.append({"symbol": sym, "dates": ok})
    out.sort(key=lambda r: _order(r["symbol"]))
    store.save_json("pit_pool_IN.json", {"dates": [d.isoformat() for d in dates], "pool": out})
    return out


def _done(facts: dict | None) -> bool:
    """Filled with the current parser (an older one is read again: e.g. v3 adds diluted EPS), or given up."""
    from .sources import nse
    facts = facts or {}
    return bool(facts.get("pit_failed") or (facts.get("pit_filled") and facts.get("parser", 1) >= nse.PARSER_VERSION))


def is_partial(facts: dict | None) -> bool:
    """The fill read this stock but some filings are missing: those periods are N/A in the backtest."""
    facts = facts or {}
    if not facts.get("periods") or facts.get("pit_failed"):
        return False
    return facts.get("pit_filled") is False or bool(facts.get("unavailable"))


def usable(facts: dict | None) -> bool:
    """Has history the backtest can use (complete, or partial and left to the coverage gate)."""
    return bool((facts or {}).get("pit_filled")) or is_partial(facts)


def load_pool() -> list[dict]:
    return (store.load_json("pit_pool_IN.json", None) or {}).get("pool") or []


def fill(f: GrowthFetcher, cfg: dict, today: date, budget: pipeline.Budget, comps: dict[str, dict],
         sectors: dict[str, str]) -> dict:
    """Fetch full filing history for pool stocks in pool order, until the budget ends. Resumable."""
    pool = load_pool()
    done = failed = skipped = 0
    for r in pool:
        sym = r["symbol"]
        facts = store.load_facts("IN", sym)
        if _done(facts):
            skipped += 1
            continue
        if not budget.ok(reserve=120):
            break
        comp = comps.get(sym) or {"symbol": sym, "name": None, "isin": None, "listed": None}
        try:
            facts = pipeline.refresh_in(f, cfg, comp, sectors.get(sym), today, budget, pit=True)
            done += 1
            if not facts.get("periods"):
                facts["pit_failed"] = "no results filings found"
                store.save_facts("IN", sym, facts)
        except FetchError as exc:
            failed += 1
            facts = store.load_facts("IN", sym) or pipeline._new_facts("IN", sym)
            if "404" in str(exc):  # no results list for this symbol (renamed / very old delisting): don't retry
                facts["pit_failed"] = str(exc)[:80]
                store.save_facts("IN", sym, facts)
            logger.info("pit fill %s: %s", sym, exc)
    left = sum(1 for r in pool if not _done(store.load_facts("IN", r["symbol"])))
    rep = {"pool": len(pool), "filled_now": done, "failed_now": failed, "already": skipped, "left": left}
    with open(data_path("pit_fill_log.jsonl"), "a", encoding="utf-8") as fh:
        import json
        fh.write(json.dumps({"date": today.isoformat(), **rep}) + "\n")
    return rep


def coverage(dates: list[date]) -> dict[str, dict]:
    """Per as-of date: pool stocks passing the screen vs those whose fundamentals are filled (sample share)."""
    pool = load_pool()
    out = {}
    filled = {r["symbol"] for r in pool if usable(store.load_facts("IN", r["symbol"]))}
    for d in dates:
        iso = d.isoformat()
        elig = [r["symbol"] for r in pool if iso in r["dates"]]
        out[iso] = {"screen_passed": len(elig), "filled": sum(1 for s in elig if s in filled)}
    return out
