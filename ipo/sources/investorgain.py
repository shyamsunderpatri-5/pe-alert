"""investorgain.com: live GMP table, per-IPO daily GMP trend, and the GMP-vs-listing performance tracker (backtest).

The site is a Next.js app: table rows are embedded as JSON inside self.__next_f.push(...) script chunks.
"""

from __future__ import annotations

import html as htmlmod
import json
import re
from datetime import date, datetime

from bs4 import BeautifulSoup

from ..fetch import Fetcher

SRC = "investorgain"


def rsc_tables(page: str) -> list[list[dict]]:
    parts = re.findall(r'self\.__next_f\.push\(\[1,(".*?")\]\)</script>', page, re.S)
    text = "".join(json.loads(p) for p in parts)
    out, dec = [], json.JSONDecoder()
    for m in re.finditer(r'"reportTableData":\s*\[', text):
        try:
            arr, _ = dec.raw_decode(text, m.end() - 1)
            out.append(arr)
        except ValueError:
            continue
    return out


def _plain(s) -> str:
    return htmlmod.unescape(re.sub(r"<[^>]+>", " ", str(s or ""))).replace("\xa0", " ").strip()


def _first_num(s) -> float | None:
    m = re.search(r"-?\d[\d,]*(?:\.\d+)?", _plain(s))
    return float(m.group(0).replace(",", "")) if m else None


def _rupee(s) -> float | None:
    m = re.search(r"₹\s*(-?\d[\d,]*(?:\.\d+)?)", _plain(s))
    return float(m.group(1).replace(",", "")) if m else None


def _iso(s) -> date | None:
    try:
        return date.fromisoformat(str(s)[:10])
    except (TypeError, ValueError):
        return None


def parse_live(page: str) -> list[dict]:
    tbls = rsc_tables(page)
    rows = tbls[0] if tbls else []
    out = []
    for r in rows:
        name = r.get("~ipo_name") or _plain(r.get("Name"))
        gmp_txt = _plain(r.get("GMP"))
        m = re.search(r"₹\s*(-?[\d.,]+)\s*\(([-\d.]+|-)%\)", gmp_txt)
        gmp = float(m.group(1).replace(",", "")) if m else None
        pct = float(m.group(2)) if m and m.group(2) not in ("-", "") else None
        price = _first_num(r.get("Price (₹)"))
        out.append({
            "name": name.strip(), "path": r.get("~urlrewrite_folder_name"),
            "board": "sme" if (r.get("~IPO_Category") or "").upper() == "SME" else "mainboard",
            "status": r.get("~ipo_status1"), "gmp": gmp, "gmp_pct": pct,
            "price": price if price else None, "lot": _first_num(r.get("Lot")),
            "open_date": _iso(r.get("~Srt_Open")), "close_date": _iso(r.get("~Srt_Close")),
            "allotment_date": _iso(r.get("~Srt_BoA_Dt")), "listing_date": _iso(r.get("~Str_Listing")),
            "sub_total": _first_num(r.get("Sub")), "updated": _plain(r.get("Updated-On")),
        })
    return out


def _infer_year(day_month: str, ref: date) -> date | None:
    try:
        d = datetime.strptime(f"{day_month}-{ref.year}", "%d-%b-%Y").date()
    except ValueError:
        return None
    if (d - ref).days > 30:
        d = d.replace(year=ref.year - 1)
    return d


def parse_ipo_trend(page: str, ref: date) -> list[list]:
    """Daily GMP trend table -> [[iso_date, gmp], ...] newest first."""
    soup = BeautifulSoup(page, "html.parser")
    for tb in soup.find_all("table"):
        rows = [[c.get_text(" ", strip=True) for c in tr.find_all(["th", "td"])] for tr in tb.find_all("tr")]
        if rows and rows[0] and rows[0][0].startswith("GMP Date"):
            out = []
            for r in rows[1:]:
                m = re.match(r"(\d{1,2}-[A-Za-z]{3})", r[0])
                g = re.search(r"₹\s*(-?[\d.,]+)", r[1]) if len(r) > 1 else None
                d = _infer_year(m.group(1), ref) if m else None
                if d and g:
                    out.append([d.isoformat(), float(g.group(1).replace(",", ""))])
            return out
    return []


def parse_tracker(page: str) -> list[dict]:
    tbls = rsc_tables(page)
    out = []
    for r in (tbls[0] if tbls else []):
        try:
            listed = datetime.strptime(r.get("Listing Dt", ""), "%d-%b-%y").date()
        except ValueError:
            continue
        price = _rupee(r.get("Price"))
        lp = _rupee(r.get("Listing Price"))
        lc = _rupee(r.get("Listing Day Close"))
        out.append({
            "name": _plain(r.get("IPO")).replace(" SME", "").strip(),
            "symbol": (r.get("Symbol") or "").split(",")[0].strip() or None,
            "board": "sme" if (r.get("~IPO_Category") or "").upper() == "SME" else "mainboard",
            "listing_date": listed.isoformat(), "issue_price": price,
            "sub_total": _first_num(r.get("Sub")), "last_gmp": _rupee(r.get("GMP")),
            "listing_open": lp, "listing_close": lc,
            "listing_gain_pct": r.get("~str_listing_gain_in_per") if isinstance(r.get("~str_listing_gain_in_per"), (int, float)) else None,
            "close_gain_pct": r.get("~str_closing_gain_in_per") if isinstance(r.get("~str_closing_gain_in_per"), (int, float)) else None,
            "size_cr": _first_num(r.get("Size")), "gmp_path": r.get("~URLRewrite_Folder_Name") or None,
        })
    return out


# -- network wrappers -------------------------------------------------------
def live(f: Fetcher, cfg: dict) -> list[dict]:
    return parse_live(f.get(cfg["sources"]["investorgain"]["live"], SRC, "investorgain"))


def trend(f: Fetcher, cfg: dict, path: str, ref: date, ttl: str = "investorgain") -> list[list]:
    return parse_ipo_trend(f.get(cfg["sources"]["investorgain"]["ipo"].format(path=path), SRC, ttl), ref)


def tracker(f: Fetcher, cfg: dict, year: int, ttl: str = "investorgain") -> list[dict]:
    return parse_tracker(f.get(cfg["sources"]["investorgain"]["tracker"].format(year=year), SRC, ttl))
