"""ipowatch.in: second GMP source (live grey-market table)."""

from __future__ import annotations

import re

from ..fetch import Fetcher
from ..models import norm_name
from .chittorgarh import tables

SRC = "ipowatch"


def parse_live(page: str) -> dict[str, dict]:
    """GMP table -> {normalised name: {name, gmp, board, updated}}."""
    out = {}
    for t in tables(page):
        if not t or not t[0] or t[0][0].strip().upper() != "IPO NAME":
            continue
        hdr = [h.strip().upper() for h in t[0]]
        gi = hdr.index("IPO GMP") if "IPO GMP" in hdr else None  # never guess a column: it may be the price
        ti = hdr.index("TYPE") if "TYPE" in hdr else None
        ui = hdr.index("LAST UPDATED") if "LAST UPDATED" in hdr else None
        for r in t[1:]:
            if gi is not None and len(r) <= gi:
                continue
            m = re.search(r"([+-]?)\s*₹?\s*(\d[\d,]*(?:\.\d+)?)", r[gi]) if gi is not None else None
            gmp = None
            if m:
                gmp = float(m.group(2).replace(",", "")) * (-1 if m.group(1) == "-" else 1)
            typ = (r[ti] if ti is not None and ti < len(r) else "").lower()
            out[norm_name(r[0])] = {"name": r[0], "gmp": gmp, "board": "sme" if "sme" in typ else "mainboard",
                                    "updated": r[ui] if ui is not None and ui < len(r) else None}
        break
    return out


def live(f: Fetcher, cfg: dict) -> dict[str, dict]:
    return parse_live(f.get(cfg["sources"]["ipowatch"]["live"], SRC, "ipowatch"))
