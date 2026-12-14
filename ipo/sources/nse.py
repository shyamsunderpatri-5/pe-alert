"""NSE (official): IPO list, issue details, consolidated category-wise subscription, trading holidays, indices."""

from __future__ import annotations

import re
from datetime import date, datetime

from ..fetch import Fetcher

SRC = "nse"


def _num(s) -> float | None:
    try:
        v = float(str(s).replace(",", "").strip())
        return v
    except (TypeError, ValueError):
        return None


def _d(s: str | None) -> date | None:
    if not s or s == "-":
        return None
    for fmt in ("%d-%b-%Y", "%d-%b-%y", "%Y-%m-%d %H:%M:%S", "%d-%B-%Y"):
        try:
            return datetime.strptime(s.strip().title() if "%b" in fmt or "%B" in fmt else s.strip(), fmt).date()
        except ValueError:
            continue
    return None


def _band(s: str | None) -> tuple[float | None, float | None]:
    nums = [float(x) for x in re.findall(r"\d+(?:\.\d+)?", (s or "").replace(",", ""))]
    if not nums:
        return None, None
    return min(nums), max(nums)


def parse_issue_list(rows: list) -> list[dict]:
    out, seen = [], set()
    for r in rows or []:
        sym = (r.get("symbol") or "").strip()
        if not sym or sym in seen:
            continue
        seen.add(sym)
        series = (r.get("series") or "").upper()
        lo, hi = _band(r.get("issuePrice"))
        out.append({
            "name": r.get("companyName", "").strip(), "symbol": sym,
            "series": "SME" if series == "SME" else "EQ",
            "board": "sme" if series == "SME" else "mainboard",
            "open_date": _d(r.get("issueStartDate")), "close_date": _d(r.get("issueEndDate")),
            "price_low": lo, "price_high": hi, "issue_type": r.get("issueType"),
        })
    return out


def parse_recent_unlisted(rows: list, today: date, days: int = 12) -> list[dict]:
    """public-past-issues rows that closed in the last `days` days and have not listed yet."""
    out = []
    for r in rows or []:
        end = _d(r.get("ipoEndDate"))
        if not end or (today - end).days > days or end > today or (r.get("listingDate") or "-") != "-":
            continue
        typ = (r.get("securityType") or "").upper()
        if typ not in ("EQUITY", "SME"):
            continue
        lo, hi = _band(r.get("priceRange"))
        out.append({"name": (r.get("company") or "").strip(), "symbol": r.get("symbol"),
                    "series": "SME" if typ == "SME" else "EQ", "board": "sme" if typ == "SME" else "mainboard",
                    "open_date": _d(r.get("ipoStartDate")), "close_date": end, "price_low": lo, "price_high": hi,
                    "issue_type": r.get("issueType")})
    return out


def parse_detail(d: dict) -> dict:
    info = {(x.get("title") or "").strip(): (x.get("value") or "").strip().strip('"')
            for x in (d.get("issueInfo") or {}).get("dataList", [])}
    out: dict = {}
    m = re.search(r"([\d,]+)\s+Equity Shares", info.get("Bid Lot", ""))
    if m:
        out["lot_size"] = int(m.group(1).replace(",", ""))
    if info.get("Book Running Lead Managers"):
        out["brlms"] = [b.strip(" .") for b in re.split(r",(?![^()]*\))|\s+and\s+", info["Book Running Lead Managers"]) if b.strip(" .")]
    if info.get("Name of the Registrar"):
        out["registrar"] = info["Name of the Registrar"]
    if info.get("Red Herring Prospectus", "").startswith("http"):
        out["rhp_url"] = info["Red Herring Prospectus"]
    lo, hi = _band(info.get("Price Range"))
    if hi:
        out["price_low"], out["price_high"] = lo, hi
    size = info.get("Issue Size", "")
    fm = re.search(r"Fresh Issue[^.]*?Rs\.?\s*([\d,\.]+)\s*(million|crore|lakh)", size, re.I)
    om = re.search(r"Offer for Sale[^.]*?Rs\.?\s*([\d,\.]+)\s*(million|crore|lakh)", size, re.I)
    unit = {"million": 0.1, "crore": 1.0, "lakh": 0.01}
    if fm:
        out["fresh_cr"] = round(_num(fm.group(1)) * unit[fm.group(2).lower()], 2)
    if om:
        out["ofs_cr"] = round(_num(om.group(1)) * unit[om.group(2).lower()], 2)
    return out


_CAT = [("Qualified Institutional", "qib"), ("Bid amount of more than Ten Lakh", "bnii"),
        ("Bid amount of more than Two Lakh", "snii"), ("Non Institutional", "nii"),
        ("Retail Individual", "retail"), ("Employee", "employee"), ("Total", "total")]


def parse_category(d: dict) -> dict:
    """ipo-active-category = consolidated NSE+BSE subscription by category (times)."""
    out: dict = {"times": {}, "offered": {}, "bid": {}}
    for r in (d.get("dataList") or [])[1:]:
        cat = r.get("category") or ""
        key = next((k for pat, k in _CAT if pat.lower() in cat.lower()), None)
        times = _num(r.get("noOfTotalMeant"))
        if key is None or times is None or key in out["times"]:
            continue
        out["times"][key] = round(times, 2)
        out["offered"][key] = _num(r.get("noOfShareOffered"))
        out["bid"][key] = _num(r.get("noOfSharesBid"))
    out["updated"] = (d.get("updateTime") or "").replace("Updated as on", "").strip() or None
    return out


def parse_holidays(d: dict) -> set[date]:
    return {x for x in (_d(r.get("tradingDate")) for r in (d or {}).get("CM", [])) if x}


def parse_indices(d: dict) -> dict:
    want = {"NIFTY 50": "nifty", "NIFTY SMALLCAP 250": "smallcap", "INDIA VIX": "vix"}
    out = {}
    for r in (d or {}).get("data", []):
        k = want.get(r.get("index"))
        if not k:
            continue
        last, wk = _num(r.get("last")), _num(r.get("oneWeekAgoVal"))
        out[k] = {"last": last, "chg_1w_pct": round((last / wk - 1) * 100, 2) if last and wk else None,
                  "chg_30d_pct": _num(r.get("perChange30d"))}
    return out


# -- network wrappers -------------------------------------------------------
def list_live(f: Fetcher, cfg: dict) -> list[dict]:
    u = cfg["sources"]["nse"]
    cur = parse_issue_list(f.get(u["current"], SRC, "nse_live", as_json=True))
    up = parse_issue_list(f.get(u["upcoming"], SRC, "nse_live", as_json=True))
    return cur + [x for x in up if x["symbol"] not in {c["symbol"] for c in cur}]


def past_issues(f: Fetcher, cfg: dict) -> list[dict]:
    return f.get(cfg["sources"]["nse"]["past"], SRC, "nse_static", as_json=True)


def detail(f: Fetcher, cfg: dict, symbol: str, series: str = "EQ", ttl: str = "nse_static") -> dict:
    url = cfg["sources"]["nse"]["detail"].format(symbol=symbol, series=series)
    return parse_detail(f.get(url, SRC, ttl, as_json=True))


def category(f: Fetcher, cfg: dict, symbol: str, ttl: str = "nse_live") -> dict:
    url = cfg["sources"]["nse"]["category"].format(symbol=symbol)
    return parse_category(f.get(url, SRC, ttl, as_json=True))


def holidays(f: Fetcher, cfg: dict) -> set[date]:
    return parse_holidays(f.get(cfg["sources"]["nse"]["holidays"], SRC, "nse_static", as_json=True))


def indices(f: Fetcher, cfg: dict) -> dict:
    return parse_indices(f.get(cfg["sources"]["nse"]["indices"], SRC, "nse_live", as_json=True))
