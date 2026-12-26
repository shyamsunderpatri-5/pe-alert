"""Scan pipeline: prices -> universe -> company facts (staged funnel) -> finalist enrichment -> analysis.

Memory: one company is processed at a time; facts and prices are streamed to disk. Everything is resumable: a
company's facts record which filings were parsed, so an interrupted night continues where it stopped.
"""

from __future__ import annotations

import gc
import logging
import re
import time
from datetime import date, timedelta
from pathlib import Path

import yaml

from . import context, metrics, pit, scoring, store, tracker
from .config import MANUAL_FILE
from .fetch import FetchError, GrowthFetcher
from .sources import massive, nse, sec

logger = logging.getLogger("growth.pipeline")
INDEX = tracker.INDEX_SYM


class Budget:
    """Run-time + memory guard shared by every stage."""

    def __init__(self, seconds: float, mem_soft_mb: float):
        self.end = time.monotonic() + seconds
        self.mem_soft = mem_soft_mb
        self.stopped: str | None = None

    def ok(self, reserve: float = 0) -> bool:
        if self.stopped:
            return False
        if time.monotonic() + reserve >= self.end:
            self.stopped = "time limit"
            return False
        if peak_mb() > self.mem_soft:
            self.stopped = f"memory soft limit ({peak_mb():.0f} MB)"
            return False
        return True

    def left(self) -> float:
        return self.end - time.monotonic()


def peak_mb() -> float:
    try:
        import resource  # Linux (the Oracle VM)

        return resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024
    except ImportError:  # Windows (local dry runs)
        import ctypes
        from ctypes import wintypes

        class PMC(ctypes.Structure):
            _fields_ = [("cb", wintypes.DWORD), ("PageFaultCount", wintypes.DWORD),
                        ("PeakWorkingSetSize", ctypes.c_size_t), ("WorkingSetSize", ctypes.c_size_t),
                        ("QuotaPeakPagedPoolUsage", ctypes.c_size_t), ("QuotaPagedPoolUsage", ctypes.c_size_t),
                        ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t), ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
                        ("PagefileUsage", ctypes.c_size_t), ("PeakPagefileUsage", ctypes.c_size_t)]
        c = PMC()
        c.cb = ctypes.sizeof(PMC)
        try:
            ctypes.windll.psapi.GetProcessMemoryInfo(ctypes.windll.kernel32.GetCurrentProcess(), ctypes.byref(c), c.cb)
            return c.PeakWorkingSetSize / 1048576
        except (AttributeError, OSError):
            return 0.0


# -- manual inputs (order book, NRR, customers, TAM, volume growth) ---------------------------------------------------
def bot_manual_file() -> Path:
    """Entries written from Telegram (/growth verify). Lives in the data dir: the repo copy of manual_inputs.yaml is
    reset by every deploy."""
    from .config import data_path
    return data_path("manual_inputs_bot.yaml")


def load_manual(path: Path = MANUAL_FILE) -> dict:
    out = _load_manual_file(path)
    if path == MANUAL_FILE:
        for k, e in _load_manual_file(bot_manual_file()).items():
            out.setdefault(k, {}).update(e)
    return out


def _load_manual_file(path: Path) -> dict:
    if not path.is_file():
        return {}
    raw = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    out: dict = {}
    for mkt, comps in raw.items():
        for sym, d in (comps or {}).items():
            e: dict = {}
            for k, v in (d or {}).items():
                v = dict(v or {})
                v["as_of"] = str(v.get("as_of", "9999-12-31"))
                for unit, mult in (("value_cr", 1e7), ("value_usd_bn", 1e9), ("value_usd_m", 1e6)):
                    if unit in v:
                        v["value"] = float(v.pop(unit)) * mult
                e[k] = v
            out[f"{mkt}:{sym}"] = e
    return out


# -- prices -----------------------------------------------------------------------------------------------------------
def update_prices_in(f: GrowthFetcher, cfg: dict, today: date, budget: Budget) -> dict:
    done = store.done_days("IN")
    n_days = cfg["limits"]["price_backfill_days_in"]
    got = closed = 0
    for k in range(1, n_days + 1):
        d = today - timedelta(days=k)
        if d.weekday() >= 5 or d.isoformat() in done:
            continue
        if not budget.ok(reserve=600):
            break
        try:
            rows, idx = nse.fetch_day(f, cfg, d)
        except FetchError:
            continue
        if rows is None:
            store.mark_no_trading("IN", d)
            closed += 1
            continue
        if idx is not None:
            rows[INDEX] = (idx, 0.0)
        store.append_prices("IN", d, rows)
        got += 1
    return {"days_added": got, "holidays": closed}


def backfill_prev_close(f: GrowthFetcher, cfg: dict, budget: Budget) -> dict:
    """One-off: re-read every stored India trading day to add NSE's previous close (not split-adjusted; kept for
    reference). Split / bonus factors come from update_corp_actions.
    Newest first; resumable (days done are listed in _prev_days.txt)."""
    from .config import data_path
    marker = data_path("prices", "IN", "_prev_days.txt")
    done = set(marker.read_text(encoding="utf-8").split()) if marker.is_file() else set()
    days = sorted((d for d in store.done_days("IN") if d not in done and
                   d not in (data_path("prices", "IN", "_closed.txt").read_text(encoding="utf-8").split()
                             if data_path("prices", "IN", "_closed.txt").is_file() else [])), reverse=True)
    got = failed = 0
    for iso in days:
        if not budget.ok(reserve=60):
            break
        try:
            raw = f.get_bytes(nse.bhav_url(cfg, date.fromisoformat(iso)), nse.SRC, "filings")
            rows = nse.parse_bhavcopy(raw)
        except FetchError:
            failed += 1
            continue
        store.append_prices("IN", date.fromisoformat(iso), rows, force=True)
        with open(marker, "a", encoding="utf-8") as fh:
            fh.write(iso + "\n")
        got += 1
    return {"days": got, "failed": failed, "left": len(days) - got - failed}


def update_corp_actions(f: GrowthFetcher, cfg: dict, today: date, budget: Budget, start: date = date(2018, 1, 1)) -> dict:
    """NSE corporate actions (splits, bonuses, consolidations) month by month since `start`, into
    prices/IN/_corp_actions.json. Months fetched are not fetched again, except the last two (late entries)."""
    from datetime import timedelta as _td
    name = Path("prices") / "IN" / "_corp_actions.json"
    db = store.load_json(name, None) or {"months": [], "actions": {}}
    done = set(db["months"])
    recent = {today.strftime("%Y-%m"), (today.replace(day=1) - _td(days=1)).strftime("%Y-%m")}
    got = failed = 0
    y, mo = start.year, start.month
    while (y, mo) <= (today.year, today.month):
        key = f"{y:04d}-{mo:02d}"
        first = date(y, mo, 1)
        last = (date(y + (mo == 12), mo % 12 + 1, 1) - _td(days=1))
        y, mo = (y + (mo == 12), mo % 12 + 1)
        if key in done and key not in recent:
            continue
        if not budget.ok(reserve=60):
            break
        try:
            rows = nse.corp_actions(f, cfg, first, min(last, today))
        except FetchError:
            failed += 1
            continue
        for sym, ex, mult in rows:
            acts = db["actions"].setdefault(sym, [])
            if [ex, mult] not in acts:
                acts.append([ex, mult])
                acts.sort()
        if key not in done:
            db["months"].append(key)
            done.add(key)
        got += 1
    db["months"].sort()
    store.save_json(name, db)
    return {"months_fetched": got, "failed": failed, "symbols": len(db["actions"])}


def update_prices_us(f: GrowthFetcher, cfg: dict, today: date, keep: set[str], budget: Budget) -> dict:
    """Massive grouped daily; newest first. `today` is the IST date: the last completed US session is earlier."""
    done = store.done_days("US")
    n_days = cfg["limits"]["price_backfill_days_us"]
    proxy = cfg["sources"]["massive"]["index_proxy"]
    got = closed = 0
    for k in range(1, n_days + 1):
        d = today - timedelta(days=k)
        if d.weekday() >= 5 or d.isoformat() in done:
            continue
        if not budget.ok(reserve=900):
            break
        try:
            rows = massive.fetch_day(f, cfg, d, keep | {proxy})
        except FetchError as exc:
            if "403" in str(exc) or "401" in str(exc):
                if (today - d).days <= 4:
                    continue  # the latest session is not end-of-day yet on the free tier: try again next run
                break  # beyond the plan's history (or a key problem): stop, logged by the fetcher
            continue
        if rows is None:
            if (today - d).days >= 4:  # an empty recent day may simply not be published yet
                store.mark_no_trading("US", d)
                closed += 1
            continue
        if proxy in rows:
            rows[INDEX] = (rows[proxy][0], 0.0)
        store.append_prices("US", d, rows)
        got += 1
        del rows
    return {"days_added": got, "holidays": closed}


# -- universe lists ---------------------------------------------------------------------------------------------------
def lists_in(f: GrowthFetcher, cfg: dict) -> dict:
    n = cfg["sources"]["nse"]
    eq = nse.parse_equity_list(f.get(n["equity_list"], nse.SRC, "nse_list"))
    sectors: dict[str, str] = {}
    for u in n["sector_lists"]:
        try:
            sectors.update(nse.parse_sector_list(f.get(u, nse.SRC, "nse_list")))
        except FetchError:
            pass
    try:
        surv = nse.parse_surveillance(f.get(n["asm"], nse.SRC, "nse_api", as_json=True),
                                      f.get(n["gsm"], nse.SRC, "nse_api", as_json=True))
    except FetchError:
        surv = None
    series = set(cfg["universe"]["IN"]["series"])
    comps = [r for r in eq if r["series"] in series]
    return {"companies": comps, "sectors": sectors, "surveillance": surv}


def lists_us(f: GrowthFetcher, cfg: dict) -> list[dict]:
    U = cfg["universe"]["US"]
    seen, out = set(), []
    rx = re.compile(U["exclude_name_regex"])
    for r in sec.fetch_tickers(f, cfg):
        if r["exchange"] not in U["exchanges"] or r["cik"] in seen:
            continue
        if not re.fullmatch(r"[A-Z]{1,5}", r["ticker"]) or rx.search(r["name"] or ""):
            continue  # warrants/units/preferred (suffixes) and SPAC-style names
        seen.add(r["cik"])
        out.append(r)
    return out


def price_screen(mkt: str, sym: str, cfg: dict, as_of: date | None = None) -> dict:
    U = cfg["universe"][mkt]
    px = store.load_prices(mkt, sym, as_of)
    days = cfg["universe"]["liquidity_days"]
    if len(px) < 20:
        return {"ok": None, "why": "not enough price history yet", "price": px[-1][1] if px else None}
    price = px[-1][1]
    liq = sorted(v for _d, _c, v in px[-days:])[len(px[-days:]) // 2]
    if price < U["min_price"]:
        return {"ok": False, "why": f"penny stock (price {price:.2f})", "price": price, "liq": liq}
    if liq < U["min_median_traded_value"]:
        return {"ok": False, "why": "illiquid (median traded value below floor)", "price": price, "liq": liq}
    return {"ok": True, "why": "", "price": price, "liq": liq}


def mcap_ok(mkt: str, mcap: float | None, cfg: dict, slack: float = 1.0) -> bool | None:
    if mcap is None:
        return None
    U = cfg["universe"][mkt]
    return U["mcap_min"] / slack <= mcap <= U["mcap_max"] * slack


# -- India: company facts -------------------------------------------------------------------------------------------
def _new_facts(mkt: str, sym: str) -> dict:
    return {"market": mkt, "symbol": sym, "periods": [], "balance": [], "holdings": [], "insider": [], "events": [],
            "order_book": [], "parsed": [], "status": "new"}


def _merge(facts: dict, parsed: dict) -> None:
    for kind in ("periods", "balance", "events"):
        have = {(r.get("end") or r.get("date"), r.get("months"), r.get("filed"), r.get("type")) for r in facts[kind]}
        for r in parsed.get(kind) or []:
            k = (r.get("end") or r.get("date"), r.get("months"), r.get("filed"), r.get("type"))
            if k not in have:
                facts[kind].append(r)
                have.add(k)
    # shares-only balance rows: fold into a full row of the same date and filing
    rows: dict = {}
    for b in facts["balance"]:
        k = (b["date"], b["filed"])
        rows.setdefault(k, {}).update({x: y for x, y in b.items() if y is not None})
    facts["balance"] = list(rows.values())


def refresh_in(f: GrowthFetcher, cfg: dict, comp: dict, sector: str | None, today: date, budget: Budget,
               pit: bool = False) -> dict:
    """pit=True (point-in-time backtest fill): full history whatever today's market cap (no stage-1 stop), so
    companies that were in range in the past but are not now (grew, shrank, delisted) are not missing."""
    sym = comp["symbol"]
    facts = store.load_facts("IN", sym) or _new_facts("IN", sym)
    if pit and facts["status"] == "out_of_range":
        facts["status"] = "partial"
    facts.update({"name": comp.get("name") or facts.get("name"), "isin": comp.get("isin") or facts.get("isin"),
                  "listed": comp["listed"].isoformat() if comp.get("listed") else facts.get("listed"),
                  "sector": sector or facts.get("sector"), "exchange": "NSE"})
    idx = nse.results_index(f, cfg, sym)
    chosen = nse.choose_filings(idx, cfg["limits"]["history_quarters"])
    if facts.get("parser", 1) < nse.PARSER_VERSION:
        # filings an older parser read as empty are fetched again (only those: raw files are not kept)
        got = {p.get("src") for p in facts["periods"]}
        empty = {r["id"] for r in chosen if r["xbrl"][-60:] not in got}
        if facts.get("parser", 1) < 3:
            # v3 reads diluted EPS: the annual (12-month) filings are read again, their old rows replaced
            no_eps = {p.get("src") for p in facts["periods"] if p.get("months") == 12 and "eps" not in p}
            again = {r["id"] for r in chosen if r["xbrl"][-60:] in no_eps}
            facts["periods"] = [p for p in facts["periods"] if p.get("src") not in no_eps or p.get("derived")]
            empty |= again
        facts["parsed"] = [i for i in facts["parsed"] if i not in empty]
        facts["parser"] = nse.PARSER_VERSION
    parsed = set(facts["parsed"])
    # fill only: a filing that returned 404 on 2 separate nights is unavailable - not fetched again, counts as done
    missing = facts.get("missing") or {}                         # filing id -> the dates it returned 404
    gone = {i for i, days in missing.items() if len(days) >= 2} if pit else set()
    todo = [r for r in chosen if r["id"] not in parsed and r["id"] not in gone]
    # stage 1 (cheap): the latest filing gives the share count -> market cap; out of range -> stop here
    if facts["status"] in ("new", "out_of_range") and todo and not pit:
        r = todo[0]
        x = f.get(r["xbrl"], nse.SRC, "filings")
        _merge(facts, nse.parse_results_xbrl(x, r["filed"], r["basis"], r["xbrl"]))
        facts["parsed"].append(r["id"])
        todo = todo[1:]
        del x
        sb = metrics._latest(facts["balance"], "shares") or {}
        px = store.load_prices("IN", sym)
        R = metrics.share_basis(px, store.load_prices("IN", sym, adjusted=True))
        mc = sb["shares"] * R(px[-1][0]) / R(sb["date"]) * px[-1][1] if sb.get("shares") and px else None
        facts["mcap_check"] = {"date": today.isoformat(), "mcap": mc}
        if mcap_ok("IN", mc, cfg, slack=1.25) is False:
            facts["status"] = "out_of_range"
            facts["checked"] = today.isoformat()
            store.save_facts("IN", sym, facts)
            return facts
    for r in todo:
        if not budget.ok(reserve=300):
            break
        try:
            x = f.get(r["xbrl"], nse.SRC, "filings")
        except FetchError as exc:
            if pit and "HTTP 404" in str(exc):
                days = missing.setdefault(r["id"], [])
                if today.isoformat() not in days:
                    days.append(today.isoformat())
                facts["missing"] = missing
                if len(days) >= 2:
                    gone.add(r["id"])
            continue
        _merge(facts, nse.parse_results_xbrl(x, r["filed"], r["basis"], r["xbrl"]))
        facts["parsed"].append(r["id"])
        del x
    try:
        shp = nse.parse_shp_list(f.get(cfg["sources"]["nse"]["shareholding"].format(sym=sym), nse.SRC, "nse_api",
                                       as_json=True))
        hold = {h["date"]: h for h in facts["holdings"]}
        for h in shp:
            cur = hold.setdefault(h["date"], {"date": h["date"]})
            cur.update({"filed": h["filed"], "promoter": h["promoter"], "xbrl": h["xbrl"]})
        facts["holdings"] = sorted(hold.values(), key=lambda h: h["date"])
    except FetchError:
        pass
    have = set(facts["parsed"]) | gone
    facts["status"] = "full" if all(r["id"] in have for r in chosen) else "partial"
    if pit:
        facts["unavailable"] = sorted(r["id"] for r in chosen if r["id"] in gone)
    from . import pit as pit_view, validate  # (`pit` is this function's flag)
    facts["checks"] = validate.run(pit_view.view(facts, None), cfg)  # every fetch: logged + stored
    if validate.blocking(facts["checks"]):
        logger.info("data checks %s: %s", sym, validate.summary(validate.blocking(facts["checks"])))
    if pit:
        facts["pit_filled"] = facts["status"] == "full"
    facts["checked"] = today.isoformat()
    store.save_facts("IN", sym, facts)
    return facts


def enrich_in(f: GrowthFetcher, cfg: dict, facts: dict, today: date, budget: Budget, pdf_budget: list) -> dict:
    """Finalists only: shareholding XBRL (MF/FII/pledge), announcements (red flags), order book (PDF)."""
    sym = facts["symbol"]
    for h in [h for h in facts["holdings"] if h.get("xbrl") and h.get("inst_pct") is None][-5:]:
        if not budget.ok(reserve=200):
            return facts
        try:
            d = nse.parse_shp_xbrl(f.get(h["xbrl"], nse.SRC, "filings"))
            h.update({k: d[k] for k in ("mf", "fii", "dii", "pledged", "inst_pct")})
        except FetchError:
            continue
    try:
        ann = f.get(cfg["sources"]["nse"]["announcements"].format(sym=sym), nse.SRC, "nse_api", as_json=True)
        events, pres = nse.parse_announcements(ann)
        keep = [e for e in facts["events"] if e["type"] == "qualified_opinion" or e.get("from_pdf")]
        facts["events"] = keep + events
        _read_jump_pdfs(f, cfg, facts, ann, today, budget)
        del ann
        facts["events_checked"] = today.isoformat()
        sec_cfg = (cfg["sectors"].get(facts.get("sector")) or {})
        if sec_cfg.get("demand") == "order_book" and pres and pdf_budget[0] > 0:
            latest = pres[-1]
            if not any(o.get("url") == latest["url"] for o in facts["order_book"]):
                pdf_budget[0] -= 1
                try:
                    hit = nse.order_book_from_pdf(f, cfg, latest["url"])
                except Exception as exc:  # broken PDFs must never stop the scan
                    logger.info("order book PDF %s: %s", sym, exc)
                    hit = None
                facts["order_book"].append({"date": latest["date"], "filed": latest["date"], "url": latest["url"],
                                            **(hit or {"value": None, "inflow_growth": None, "text": "not found"})})
                facts["order_book"] = [o for o in facts["order_book"] if o.get("value")] + \
                    [o for o in facts["order_book"] if not o.get("value")][-1:]
    except FetchError:
        pass
    facts["enriched"] = today.isoformat()
    store.save_facts("IN", sym, facts)
    gc.collect()
    return facts


def _read_jump_pdfs(f: GrowthFetcher, cfg: dict, facts: dict, ann: list, today: date, budget: Budget) -> None:
    """Revenue jump >= the guard: announcements in its window that have no text of their own (press releases ...)
    are read from their PDF and searched for acquisition / order keywords. Each PDF is read once."""
    A = cfg["alert"]
    jump, q = metrics.step_change(metrics.quarters(pit.view(facts, today)))
    if jump is None or A.get("step_jump_max_pct") is None or jump < A["step_jump_max_pct"]:
        return
    qe = date.fromisoformat(q)
    start = (qe - timedelta(days=max(A.get("step_acq_lookback_days", 365), A.get("step_order_lookback_days", 540))))
    end = min(qe + timedelta(days=A.get("step_after_days", 75)), today)
    done = set(facts.get("pdf_read") or [])
    todo = nse.unread_pdf_announcements(ann, start.isoformat(), end.isoformat(), done)[:A.get("step_pdf_max", 25)]
    for r in todo:
        if not budget.ok(reserve=200):
            break
        try:
            kind, snip = nse.announcement_pdf(f, cfg, r["url"])
        except Exception as exc:  # broken / missing PDFs never stop the scan
            logger.info("announcement PDF %s: %s", facts["symbol"], exc)
            kind, snip = None, ""
        done.add(r["url"])
        if kind:
            facts["events"].append({"date": r["date"], "filed": r["date"], "type": kind, "from_pdf": True,
                                    "text": f"[PDF, {r['desc']}] {snip}"[:200], "url": r["url"]})
    facts["pdf_read"] = sorted(done)


# -- US: company facts -------------------------------------------------------------------------------------------------
def refresh_us(f: GrowthFetcher, cfg: dict, t: dict, today: date) -> dict:
    U = cfg["universe"]["US"]
    sym = t["ticker"]
    facts = store.load_facts("US", sym) or _new_facts("US", sym)
    sub = sec.fetch_submissions(f, cfg, t["cik"])
    forms = {fl["form"] for fl in sub["filings"]}
    facts.update({"name": sub["name"] or t["name"], "cik": t["cik"], "sic": sub["sic"], "exchange": t["exchange"],
                  "sector": sec.sector_for_sic(sub["sic"], cfg)})
    why = None
    if sub["sic"] in U["exclude_sic"]:
        why = "SPAC / blank check (SIC 6770)"
    elif forms & set(U["exclude_foreign_forms"]) and "10-K" not in forms:
        why = "foreign private issuer (20-F/40-F filer)"
    elif not forms & set(U["require_forms"]):
        why = "no 10-K/10-Q filings"
    if why:
        facts.update({"status": "excluded", "excluded": why, "checked": today.isoformat()})
        store.save_facts("US", sym, facts)
        return facts
    first = [fl["filingDate"] for fl in sub["filings"] if fl["form"] in ("10-K", "10-Q", "10-K/A", "10-Q/A")]
    latest = max(first) if first else None
    if latest and latest != facts.get("cf_filed"):
        cf = sec.fetch_companyfacts(f, cfg, t["cik"])
        facts["periods"], facts["balance"] = cf["periods"], cf["balance"]
        facts["cf_filed"] = latest
        ids = sorted(cf["auditor_ids"], key=lambda r: r["filed"])
        aud = []
        for a, b in zip(ids, ids[1:]):
            if a["firm"] != b["firm"]:
                aud.append({"date": b["filed"], "filed": b["filed"], "type": "auditor_change",
                            "text": f"auditor firm id {a['firm']} → {b['firm']}", "url": None})
        facts["auditor_events"] = aud
        del cf
    oldest = min((fl["filingDate"] for fl in sub["filings"] if fl.get("filingDate")), default=None)
    facts["listed"] = facts.get("listed") or oldest
    since = date(today.year - 6, 1, 1)
    facts["events"] = sec.events_from_submissions(sub, since) + facts.get("auditor_events", []) + \
        [e for e in facts["events"] if e["type"] in ("going_concern", "auditor_resignation")]
    facts["sub_filings"] = [fl for fl in sub["filings"] if fl["form"] in ("4", "8-K", "10-K")
                            and fl["filingDate"] >= (today - timedelta(days=400)).isoformat()][:200]
    facts["status"] = "full"
    facts["checked"] = today.isoformat()
    store.save_facts("US", sym, facts)
    del sub
    gc.collect()
    return facts


def enrich_us(f: GrowthFetcher, cfg: dict, facts: dict, today: date, budget: Budget) -> dict:
    """Finalists only: Form 4 insider trades, 8-K 4.01 resignation check, latest 10-K going-concern check."""
    cik = facts["cik"]
    since = (today - timedelta(days=cfg["limits"]["form4_lookback_days"])).isoformat()
    f4 = [fl for fl in facts.get("sub_filings", []) if fl["form"] == "4" and fl["filingDate"] >= since][:40]
    ins, held = [], {}
    for fl in f4:
        if not budget.ok(reserve=120):
            return facts
        try:
            x = sec.fetch_doc(f, cfg, cik, fl["accessionNumber"], sec.form4_doc(fl["primaryDocument"]))
        except FetchError:
            continue
        p = sec.parse_form4(x)
        ins.append({"date": p["date"] or fl["filingDate"], "filed": fl["filingDate"],
                    "buy_value": p["buy_value"], "sell_value": p["sell_value"]})
        if p["owner"] and p["held_after"] is not None and p["owner"] not in held:
            held[p["owner"]] = p["held_after"]  # filings are newest first: first seen = latest holding
    facts["insider"] = ins
    facts["insider_checked"] = True
    sh = (metrics._latest(facts["balance"], "shares") or {}).get("shares")
    if sh and held:
        hp = {"date": today.isoformat(), "filed": today.isoformat(), "insider_pct": min(100.0, sum(held.values()) / sh * 100)}
        facts["holdings"] = [h for h in facts["holdings"] if h["date"] != hp["date"]] + [hp]
    events = [e for e in facts["events"] if e["type"] not in ("auditor_resignation", "going_concern")]
    for fl in facts.get("sub_filings", []):
        if fl["form"] == "8-K" and "4.01" in (fl.get("items") or "") and fl["filingDate"] >= since:
            try:
                if sec.resigned_in(sec.fetch_doc(f, cfg, cik, fl["accessionNumber"], fl["primaryDocument"])):
                    events.append({"date": fl["filingDate"], "filed": fl["filingDate"], "type": "auditor_resignation",
                                   "text": "8-K 4.01: auditor resigned", "url": None})
            except FetchError:
                pass
    tenk = [fl for fl in facts.get("sub_filings", []) if fl["form"] == "10-K"]
    if tenk:
        fl = tenk[0]
        try:
            if sec.going_concern_in(sec.fetch_doc(f, cfg, cik, fl["accessionNumber"], fl["primaryDocument"])):
                events.append({"date": fl["filingDate"], "filed": fl["filingDate"], "type": "going_concern",
                               "text": "10-K: substantial doubt about going concern", "url": None})
        except FetchError:
            pass
    facts["events"] = events
    facts["events_checked"] = today.isoformat()
    facts["enriched"] = today.isoformat()
    store.save_facts("US", facts["symbol"], facts)
    gc.collect()
    return facts


# -- IPO feed ------------------------------------------------------------------------------------------------------------
def ipo_history(sym: str, facts: dict, cfg: dict) -> list[dict]:
    """Pre-listing annual revenue/PAT from the IPO module's RHP data, once the company has
    `ipo_feed_min_listed_quarters` quarters of listed results. Filed = issue open date (public in the RHP)."""
    try:
        from ipo import state as ipo_state
    except ImportError:  # pragma: no cover
        return []
    for a in ipo_state.load_analyses().values():
        ipo = a.get("ipo") or {}
        if (ipo.get("symbol") or "").upper() != sym.upper():
            continue
        listing = ipo.get("listing_date")
        if not listing:
            return []
        listed_q = [p for p in facts.get("periods") or [] if p["months"] == 3 and p["end"] > listing]
        if len(listed_q) < cfg["universe"]["ipo_feed_min_listed_quarters"]:
            return []
        out = []
        for lbl, rev, pat in zip(ipo.get("fy_labels") or [], ipo.get("revenue") or [], ipo.get("pat") or []):
            mo = re.search(r"(\d{2,4})\s*$", str(lbl))
            if not mo or rev is None:
                continue
            y = int(mo.group(1))
            y = y + 2000 if y < 100 else y
            out.append({"start": f"{y - 1}-04-01", "end": f"{y}-03-31", "months": 12,
                        "filed": ipo.get("open_date") or listing, "basis": "ipo_rhp",
                        "revenue": rev * 1e7, "pat": None if pat is None else pat * 1e7})
        return out
    return []


# -- analysis --------------------------------------------------------------------------------------------------------------
def company_info(mkt: str, facts: dict, cfg: dict) -> dict:
    sector = facts.get("sector")
    return {"key": f"{mkt}:{facts['symbol']}", "market": mkt, "symbol": facts["symbol"], "name": facts.get("name"),
            "exchange": facts.get("exchange") or ("NSE" if mkt == "IN" else None), "sector": sector,
            "sector_cfg": cfg["sectors"].get(sector) or {}, "listed": facts.get("listed"),
            "events_checked": bool(facts.get("events_checked"))}


def metrics_for(mkt: str, facts: dict, as_of: date, manual: dict, cfg: dict, backtest: bool = False) -> tuple[dict, dict]:
    f2 = dict(facts)
    if mkt == "IN":
        extra = ipo_history(facts["symbol"], facts, cfg)
        if extra:
            f2["periods"] = list(facts["periods"]) + extra
    if backtest:
        f2["insider_checked"] = False
    v = pit.view(f2, as_of)
    px = store.load_prices(mkt, facts["symbol"], as_of)
    adj = store.load_prices(mkt, facts["symbol"], as_of, adjusted=True)
    ix = store.load_prices(mkt, INDEX, as_of)
    m = metrics.compute(v, px, ix, as_of, manual.get(f"{mkt}:{facts['symbol']}"), adj_prices=adj)
    return v, m


def in_universe(mkt: str, facts: dict, m: dict, cfg: dict, surveillance: set | None, as_of: date | None = None) -> tuple[bool, str]:
    if facts.get("status") in ("excluded", "out_of_range", "new"):
        return False, facts.get("excluded") or facts.get("status")
    ps = price_screen(mkt, facts["symbol"], cfg, as_of)
    if ps["ok"] is False:
        return False, ps["why"]
    if ps["ok"] is None:
        return False, ps["why"]
    ok = mcap_ok(mkt, m.get("mcap"), cfg)
    if ok is None:
        return False, "market cap N/A"
    if not ok:
        return False, "market cap outside range"
    if mkt == "IN" and cfg["universe"]["IN"]["exclude_surveillance"] and surveillance and facts["symbol"] in surveillance:
        return False, "ASM/GSM surveillance"
    return True, ""


def analyze_all(mkt: str, cfg: dict, today: date, manual: dict, surveillance: set | None,
                symbols: list[str] | None = None, skipped: set | None = None) -> list[dict]:
    """Two passes over stored facts (one company in memory at a time): cross-sectional context, then scoring.
    A company that raises is logged, added to `skipped` and left out; more than limits.max_company_error_pct
    percent of them raises RuntimeError (something systematic, not one bad record)."""
    syms = symbols if symbols is not None else store.list_facts(mkt)
    rows, members, errors = [], {}, set()

    def skip(s):
        errors.add(s)
        logger.exception("%s %s skipped: error", mkt, s)

    for s in syms:
        try:
            facts = store.load_facts(mkt, s)
            if not facts or facts.get("status") in ("excluded", "out_of_range", "new"):
                continue
            _v, m = metrics_for(mkt, facts, today, manual, cfg)
            ok, why = in_universe(mkt, facts, m, cfg, surveillance)
            rows.append(context.row(f"{mkt}:{s}", facts.get("sector"), m, ok))
            members[s] = (ok, why)
        except Exception:
            skip(s)
    total = len(members) + len(errors)
    ctx = context.build(rows)
    store.save_json(f"context_{mkt}.json", {"date": today.isoformat(), **{k: v for k, v in ctx.items() if k != "rs_rank"}})
    out = []
    for s, (ok, why) in members.items():
        try:
            facts = store.load_facts(mkt, s)
            v, m = metrics_for(mkt, facts, today, manual, cfg)
            a = scoring.analyze(v, [], [], company_info(mkt, facts, cfg), ctx, cfg, today, m=m)
            a["in_universe"], a["universe_note"] = ok, why
            if not ok:  # analysed for /growth SYMBOL, but never alerts
                a["qualified"] = False
                a["not_qualified_because"].insert(0, f"outside universe: {why}")
            store.save_result(mkt, s, a)
            out.append(a)
            del facts, v, m
        except Exception:
            skip(s)
    if skipped is not None:
        skipped.update(errors)
    if len(errors) * 100 > total * cfg["limits"]["max_company_error_pct"]:
        raise RuntimeError(f"{mkt}: {len(errors)} of {total} companies failed analysis "
                           f"(e.g. {', '.join(sorted(errors)[:5])})")
    out.sort(key=lambda a: -(a["overall"] or 0))
    return out
