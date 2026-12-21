"""Merge every source into IPO records. Each source is isolated: a failure marks its fields N/A and the run continues."""

from __future__ import annotations

import json
import logging
import re
from datetime import date, timedelta

from . import rules
from . import state as st
from .config import data_path, now_ist
from .fetch import Fetcher, FetchError
from .models import IPO, norm_name
from .sources import chittorgarh, investorgain, ipocentral, ipowatch, nse, rhp

logger = logging.getLogger("ipo.collect")


def _try(ipo: IPO | None, group: str, fn, *args):
    try:
        return fn(*args)
    except FetchError as exc:
        logger.warning("%s: %s N/A (%s)", ipo.name if ipo else "-", group, exc)
    except Exception:  # parser broke on a changed page: same treatment as a failed fetch
        logger.exception("%s: %s parse error", ipo.name if ipo else "-", group)
    if ipo is not None and group not in ipo.missing:
        ipo.missing.append(group)
    return None


def snapshot(ipo_key: str, source: str, payload) -> None:
    ts = now_ist()
    p = data_path("raw", ts.strftime("%Y-%m-%d"), ipo_key, f"{source}_{ts.strftime('%H%M%S')}.json")
    p.write_text(json.dumps({"ts": ts.isoformat(), "source": source, "data": payload}, default=str, ensure_ascii=False),
                 encoding="utf-8")


def _find(index: dict, name: str):
    k = norm_name(name)
    if k in index:
        return index[k]
    for kk, v in index.items():  # 'oravel stays' vs 'oyo' never match; 'lalbaba engineering' vs 'lalbaba engg' might
        if kk and k and (kk.startswith(k) or k.startswith(kk)):
            return v
    return None


_NOT_EQUITY = re.compile(r"\b(invit|reit|infrastructure investment trust|real estate investment trust)\b", re.I)


def _same_issue(ipo: IPO, r: dict) -> bool:
    """Different names for one issue (e.g. NSE 'Oravel Stays' = investorgain 'OYO'): same dates and upper price."""
    return bool(ipo.open_date and ipo.open_date == r["open_date"] and ipo.close_date == r["close_date"]
                and r.get("price") and ipo.price_high and abs(ipo.price_high - r["price"]) < 0.01)


def discover(f: Fetcher, cfg: dict, today: date) -> list[IPO]:
    include_sme = cfg.get("include_sme", False)
    by_name: dict[str, IPO] = {}
    nse_rows = _try(None, "nse_list", nse.list_live, f, cfg) or []
    past = _try(None, "nse_past", nse.past_issues, f, cfg) or []
    known = {r["symbol"] for r in nse_rows}
    for r in nse.parse_recent_unlisted(past, today):
        if r["symbol"] not in known:
            nse_rows.append(r)
    ig_rows = _try(None, "investorgain_live", investorgain.live, f, cfg) or []

    for r in nse_rows:
        if (r["board"] == "sme" and not include_sme) or _NOT_EQUITY.search(r["name"]):
            continue
        ipo = IPO(name=r["name"], symbol=r["symbol"], board=r["board"], open_date=r["open_date"],
                  close_date=r["close_date"], price_low=r["price_low"], price_high=r["price_high"])
        ipo.ids["nse_series"] = r["series"]
        by_name[norm_name(ipo.name)] = ipo

    for r in ig_rows:
        if (r["board"] == "sme" and not include_sme) or _NOT_EQUITY.search(r["name"]):
            continue
        if (r["listing_date"] and r["listing_date"] < today) or not r["open_date"]:
            continue
        hit = _find(by_name, r["name"]) or next((i for i in by_name.values() if _same_issue(i, r)), None)
        if hit is None:
            hit = IPO(name=r["name"], board=r["board"], open_date=r["open_date"], close_date=r["close_date"],
                      price_high=r["price"])
            by_name[norm_name(hit.name)] = hit
        elif norm_name(r["name"]) != norm_name(hit.name):
            hit.ids["aka"] = r["name"]
        hit.allotment_date = hit.allotment_date or r["allotment_date"]
        hit.listing_date = hit.listing_date or r["listing_date"]
        hit.open_date = hit.open_date or r["open_date"]
        hit.close_date = hit.close_date or r["close_date"]
        hit.ids["investorgain"] = r["path"]
        hit.ids["ig_row"] = {k: r[k] for k in ("gmp", "gmp_pct", "updated", "sub_total", "status")}
    return list(by_name.values())


def enrich(ipo: IPO, f: Fetcher, cfg: dict, today: date, cg_index: dict, ic_index: dict, with_rhp: bool,
           iw_live: dict | None = None) -> IPO:
    stage = ipo.status(today)

    # 1. NSE (official) issue details + consolidated live subscription
    if ipo.symbol:
        series = ipo.ids.get("nse_series", "EQ")
        d = _try(ipo, "nse_detail", nse.detail, f, cfg, ipo.symbol, series)
        if d:
            snapshot(ipo.key, "nse_detail", d)
            for k in ("lot_size", "brlms", "registrar", "rhp_url", "price_low", "price_high"):
                if d.get(k) not in (None, [], ""):
                    setattr(ipo, k, d[k])
            ipo.ids["nse_split"] = {k: d.get(k) for k in ("fresh_cr", "ofs_cr")}
            ipo.sources["issue"] = "NSE"
        if stage in ("open", "closed"):
            c = _try(ipo, "nse_subscription", nse.category, f, cfg, ipo.symbol)
            if c and c["times"]:
                snapshot(ipo.key, "nse_subscription", c)
                ipo.subscription, ipo.sub_source, ipo.sub_updated = c["times"], "NSE", c["updated"]

    # 2. chittorgarh: fundamentals, quotas, anchors, peers; live subscription fallback
    cg = (_find(cg_index, ipo.name) or _find(cg_index, ipo.ids.get("aka", "\x00"))) if cg_index else None
    if cg:
        ipo.ids["chittorgarh"] = cg
        page = _try(ipo, "fundamentals", chittorgarh.ipo_page, f, cfg, cg["slug"], cg["id"])
        if page:
            snapshot(ipo.key, "chittorgarh_ipo", page)
            for k, v in page.items():
                if k == "revenue_is_total_income":
                    ipo.sources["revenue"] = "chittorgarh (total income)" if v else "chittorgarh"
                    continue
                if v in (None, [], {}):
                    continue
                if k in ("lot_size", "price_low", "price_high", "rhp_url") and getattr(ipo, k) not in (None, []):
                    continue  # NSE (official) wins; fresh/OFS come from chittorgarh's table (NSE only has free text)
                setattr(ipo, k, v)
            ipo.sources.setdefault("fundamentals", "chittorgarh")
        if stage in ("open", "closed"):
            sub = _try(ipo, "chittorgarh_subscription", chittorgarh.subscription_page, f, cfg, cg["slug"], cg["id"])
            if sub:
                snapshot(ipo.key, "chittorgarh_subscription", sub)
                ipo.anchors = sub.get("anchors") or ipo.anchors
                ipo.sub_daywise = sub.get("sub_daywise") or ipo.sub_daywise
                ipo.applications = sub.get("applications") or ipo.applications
                times = sub.get("subscription") or {}
                if not ipo.subscription and times:
                    ipo.subscription, ipo.sub_source = times, "chittorgarh (NSE unavailable)"
                elif times:
                    for k in ("bnii", "snii"):  # fill sub-categories NSE did not give
                        ipo.subscription.setdefault(k, times.get(k))
        if stage in ("closed", "listed") and ipo.allotment_date and today >= ipo.allotment_date:
            apps = _try(ipo, "applications", chittorgarh.boa, f, cfg, cg["slug"], cg["id"])
            if apps:
                snapshot(ipo.key, "chittorgarh_boa", apps)
                ipo.applications = {**ipo.applications, **apps}
        pe = _try(ipo, "peers", chittorgarh.peers, f, cfg, cg["slug"], cg["id"])
        if pe is not None:
            ipo.peers = pe
    else:
        ipo.missing.append("fundamentals")
    if ipo.fresh_cr is None and ipo.ofs_cr is None and ipo.ids.get("nse_split"):
        ipo.fresh_cr, ipo.ofs_cr = ipo.ids["nse_split"].get("fresh_cr"), ipo.ids["nse_split"].get("ofs_cr")

    # 3. Grey market: investorgain (live + daily trend), ipocentral, manual entry
    row = ipo.ids.get("ig_row")
    if row and row.get("gmp") is not None:
        hist = []
        if ipo.ids.get("investorgain"):
            hist = _try(ipo, "gmp_trend_investorgain", investorgain.trend, f, cfg, ipo.ids["investorgain"], today) or []
        ipo.gmp["investorgain"] = {"value": row["gmp"], "pct": row["gmp_pct"], "updated": row["updated"], "history": hist}
    iw = (_find(iw_live, ipo.name) or _find(iw_live, ipo.ids.get("aka", "\x00"))) if iw_live else None
    if iw and iw.get("gmp") is not None:
        ipo.gmp["ipowatch"] = {"value": iw["gmp"], "pct": None, "updated": iw.get("updated"), "history": []}
    ic_url = (_find(ic_index, ipo.name) or _find(ic_index, ipo.ids.get("aka", "\x00"))) if ic_index else None
    if ic_url:
        ipo.ids["ipocentral"] = ic_url
        ic = _try(ipo, "gmp_ipocentral", ipocentral.ipo, f, ic_url)
        if ic:
            hist = ic.get("gmp_history") or []
            if hist:
                ipo.gmp["ipocentral"] = {"value": hist[0][1], "pct": None, "updated": hist[0][0], "history": hist}
            if not ipo.revenue and ic.get("revenue"):
                ipo.fy_labels, ipo.revenue = ic.get("fy_labels", []), ic["revenue"]
                ipo.pat = ipo.pat or ic.get("pat", [])
                ipo.sources["revenue"] = "ipocentral"
            elif ic.get("revenue") and ipo.sources.get("revenue", "").endswith("(total income)"):
                if len(ic["revenue"]) == len(ipo.revenue):
                    ipo.revenue, ipo.sources["revenue"] = ic["revenue"], "ipocentral"
    _guard_gmp(ipo, cfg, today)
    manual = st.manual_gmp(ipo.key, today)
    if manual and not any(v.get("value") is not None for k, v in ipo.gmp.items() if k != "manual"):
        ipo.gmp["manual"] = manual
    for src, g in ipo.gmp.items():
        if g.get("value") is not None and ipo.price_high:
            g["pct"] = round(g["value"] / ipo.price_high * 100, 2)
        if src != "manual":
            st.append_gmp(ipo.key, src, g.get("value"))
            if not g.get("history"):  # no history page for this source: use our own stored snapshots (last per day)
                daily: dict = {}
                for h in st.gmp_history(ipo.key):
                    if h["source"] == src:
                        daily[h["ts"][:10]] = h["gmp"]
                g["history"] = sorted(([d, v] for d, v in daily.items()), reverse=True)
        if src != "manual":  # the trend must not see impossible values either (old bad snapshots included)
            g["history"] = [h for h in g["history"] if h[1] is not None and not rules.gmp_level_error(h[1], ipo, cfg)]
    if not ipo.gmp:
        ipo.missing.append("gmp")
    if ipo.gmp:
        snapshot(ipo.key, "gmp", ipo.gmp)

    # 4. RHP red flags
    _rhp(ipo, f, cfg, with_rhp)
    return ipo


def _guard_gmp(ipo: IPO, cfg: dict, today: date) -> None:
    """Drop scraped GMP readings that fail the sanity guards (before they are scored or stored)."""
    stored = st.gmp_history(ipo.key) if ipo.gmp else []
    for src, g in list(ipo.gmp.items()):
        prev = next((h["gmp"] for h in reversed(stored)
                     if h["source"] == src and not rules.gmp_level_error(h["gmp"], ipo, cfg)), None)
        why = rules.gmp_reject_reason(g["value"], g.get("updated"), prev, ipo, cfg, today)
        if why:
            logger.warning("%s: %s GMP rejected: %s", ipo.name, src, why)
            ipo.ids.setdefault("gmp_rejected", {})[src] = why
            del ipo.gmp[src]


def _rhp(ipo: IPO, f: Fetcher, cfg: dict, with_rhp: bool) -> None:
    """RHP red flags (cash flow, pledge, litigation, related parties, customers, receivables).
    The PDF (hundreds of pages) is parsed only by the night job; daytime runs use the saved extraction."""
    saved = data_path("rhp_extract", f"{ipo.key}.json")
    ex = None
    if saved.is_file():
        ex = json.loads(saved.read_text(encoding="utf-8"))
    elif with_rhp and cfg["sources"].get("rhp_parse", True) and ipo.rhp_url:
        text = _try(ipo, "rhp", rhp.rhp_text, f, ipo.rhp_url, data_path("rhp", "x").parent)
        if text:
            n_fy = max(len(ipo.pat), 3) if ipo.pat else 3
            ex = rhp.extract_all(text, n_fy)
            del text
            snapshot(ipo.key, "rhp", ex)
            saved.write_text(json.dumps(ex, ensure_ascii=False), encoding="utf-8")
    if ex:
        for k, v in ex.items():
            if v not in (None, [], {}):
                setattr(ipo, k, v)
        ipo.sources["rhp"] = "NSE RHP"
    elif "rhp" not in ipo.missing:
        ipo.missing.append("rhp")


def market_context(f: Fetcher, cfg: dict, today: date) -> dict:
    ctx: dict = {"indices": _try(None, "indices", nse.indices, f, cfg) or {}}
    rows = []
    for y in (today.year, today.year - 1):
        rows += _try(None, "tracker", investorgain.tracker, f, cfg, y) or []
        if len([r for r in rows if r["board"] == "mainboard" and r["listing_open"]]) >= 10:
            break
    listed = sorted([r for r in rows if r["board"] == "mainboard" and r["listing_open"] and r["issue_price"]
                     and date.fromisoformat(r["listing_date"]) <= today], key=lambda r: r["listing_date"], reverse=True)
    n = cfg["rules"]["recent_listings"]["count"]
    recent = listed[:n]
    if recent:
        gains = [(r["listing_open"] / r["issue_price"] - 1) * 100 for r in recent]
        ctx["recent"] = {"n": len(recent), "avg_gain": round(sum(gains) / len(gains), 2),
                         "positive_pct": round(100 * sum(g > 0 for g in gains) / len(gains), 1),
                         "names": [r["name"] for r in recent]}
    ctx["tracker_rows"] = rows
    return ctx


def is_trading_day(f: Fetcher, cfg: dict, d: date) -> bool:
    """NSE holiday calendar (cached on disk). If NSE can't be reached and nothing is cached: weekdays only."""
    if d.weekday() >= 5:
        return False
    cache = data_path("holidays.json")
    hol: set[str] = set()
    try:
        hol = {x.isoformat() for x in nse.holidays(f, cfg)}
        cache.write_text(json.dumps(sorted(hol)), encoding="utf-8")
    except FetchError:
        if cache.is_file():
            hol = set(json.loads(cache.read_text(encoding="utf-8")))
        else:
            logger.warning("NSE holiday list unavailable and not cached: treating every weekday as a trading day")
    return d.isoformat() not in hol


def prev_trading_day(f: Fetcher, cfg: dict, d: date) -> date:
    d -= timedelta(days=1)
    while not is_trading_day(f, cfg, d):
        d -= timedelta(days=1)
    return d
