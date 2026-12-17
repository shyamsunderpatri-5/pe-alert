"""ipocentral.in: second GMP source (daily consolidated GMP table) + 3-year revenue/PAT fallback."""

from __future__ import annotations

import re
from datetime import datetime

from ..fetch import Fetcher
from ..models import norm_name
from .chittorgarh import num, tables

SRC = "ipocentral"


def parse_index(page: str) -> dict[str, str]:
    """Home page -> {normalised name: url} for every '<name>-ipo-gmp-price-allotment/' link."""
    out = {}
    for url, slug in re.findall(r'href="(https://ipocentral\.in/([a-z0-9-]+)-ipo-gmp-price-allotment/)"', page):
        out.setdefault(norm_name(slug.replace("-", " ")), url)
    return out


def parse_ipo(page: str) -> dict:
    out: dict = {}
    for t in tables(page):
        if not t or not t[0]:
            continue
        hdr = t[0]
        if hdr[0] == "Date" and len(hdr) >= 2 and "GMP" in hdr[1]:
            hist = []
            for r in t[1:]:
                try:
                    d = datetime.strptime(r[0].strip(), "%d %B %Y").date()
                except ValueError:
                    continue
                if len(r) > 1 and num(r[1]) is not None:
                    hist.append([d.isoformat(), num(r[1])])
            out["gmp_history"] = hist  # newest first
        elif hdr[0] == "" and len(hdr) >= 3 and hdr[1].startswith("FY"):
            fys = [i for i, h in enumerate(hdr) if re.fullmatch(r"FY \d{4}", h.strip())]
            rows = {r[0].strip().lower(): r for r in t[1:]}
            if "revenue" in rows and "fy_labels" not in out:
                out["fy_labels"] = ["FY" + hdr[i][-2:] for i in fys]
                out["revenue"] = [num(rows["revenue"][i]) for i in fys if i < len(rows["revenue"])]
                if "net income" in rows:
                    out["pat"] = [num(rows["net income"][i]) for i in fys if i < len(rows["net income"])]
    return out


def index(f: Fetcher, cfg: dict) -> dict[str, str]:
    """{} without any request when sources.ipocentral.enabled is false (no index -> no per-IPO page fetches)."""
    if not cfg["sources"]["ipocentral"].get("enabled", True):
        return {}
    return parse_index(f.get(cfg["sources"]["ipocentral"]["home"], SRC, "ipocentral"))


def ipo(f: Fetcher, url: str) -> dict:
    return parse_ipo(f.get(url, SRC, "ipocentral"))
