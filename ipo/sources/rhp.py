"""Best-effort red-flag extraction from the RHP (NSE archive zip -> PDF -> text).

Every extractor returns None/[] when it cannot find its table or sentence: the rule then shows N/A and confidence drops.
Text is cached per symbol, so the ~1 minute PDF parse runs once per IPO.
"""

from __future__ import annotations

import io
import logging
import re
import zipfile
from pathlib import Path

from ..fetch import Fetcher, FetchError

logger = logging.getLogger("ipo.rhp")
SRC = "rhp"
_TOK = r"(?:Nil|NA|N\.A\.|-?[\d,]+(?:\.\d+)?)(?:\(\d+\))*"


def _nums(line: str) -> list[float]:
    out = []
    for m in re.finditer(r"\(\s*([\d,]+(?:\.\d+)?)\s*\)|(-?[\d,]*\d(?:\.\d+)?)", line):
        if m.group(1):
            out.append(-float(m.group(1).replace(",", "")))
        else:
            out.append(float(m.group(2).replace(",", "")))
    return out


def unit_to_crore(text: str) -> float:
    """RHPs state amounts in ₹ million (mainboard) or ₹ lakh (most SME). Returns the multiplier to ₹ crore."""
    head = text[:400000].lower()
    million = len(re.findall(r"(₹|rs\.?|inr)\s*(in\s*)?million|in\s*(₹|rs\.?|inr)\s*million", head))
    lakh = len(re.findall(r"(₹|rs\.?|inr)\s*(in\s*)?lakhs?|in\s*(₹|rs\.?|inr)\s*lakhs?", head))
    return 0.01 if lakh > million else 0.1


def _fy_only(vals: list[float], n_fy: int) -> list[float]:
    """RHP tables list newest first, often with a stub period. Keep the last n_fy values, return oldest -> newest."""
    if len(vals) > n_fy:
        vals = vals[len(vals) - n_fy:]
    return list(reversed(vals))


def extract_ocf(text: str, n_fy: int = 3) -> list[float]:
    pat = re.compile(r"net cash (?:flows?\s+)?(?:\(used in\)\s*/\s*)?(?:generated\s+)?(?:from|used in)(?:\s*/\s*\(used in\))?"
                     r"\s+operating activities[^\n]*", re.I)
    mult = unit_to_crore(text)
    for m in pat.finditer(text):
        line = m.group(0)
        tail = line[re.search(r"activities", line, re.I).end():]
        vals = _nums(tail)
        if len(vals) >= n_fy:
            return [round(v * mult, 2) for v in _fy_only(vals[:n_fy + 1], n_fy)]
    return []


def extract_pledge(text: str) -> bool | None:
    if re.search(r"none of the (?:equity )?shares held by (?:any of )?our promoters?[^.]{0,120}?(?:are|is|have been)\s+pledged", text, re.I | re.S):
        return False
    if re.search(r"(?:equity )?shares held by our promoters?[^.]{0,60}?(?:are|have been)\s+pledged", text, re.I | re.S):
        return True
    return None


def extract_litigation(text: str) -> dict:
    out = {}
    for who, label in (("against_company", r"Against\s+the\s+Company"), ("against_promoters", r"Against\s+our\s+Promoters?")):
        m = re.search(label + r"\s+((?:" + _TOK + r"\s+){4,7})", text)
        if not m:
            continue
        toks = re.findall(_TOK, m.group(1))
        vals = []
        for t in toks[:4]:
            t = re.sub(r"\(\d+\)", "", t)
            vals.append(0 if t in ("Nil", "NA", "N.A.") else int(float(t.replace(",", ""))))
        out[who] = dict(zip(("criminal", "tax", "regulatory", "sebi_disciplinary"), vals))
    return out


def extract_rpt_pct(text: str) -> float | None:
    m = re.search(r"related\s+party\s+transactions\s+as\s+a\s+percentage\s+of\s+(?:revenue|total income)[^%]{0,120}?"
                  r"((?:-?[\d.]+\s*%\s*){1,5})", text, re.I | re.S)
    if not m:
        return None
    pcts = [float(x) for x in re.findall(r"(-?[\d.]+)\s*%", m.group(1))]
    if not pcts:
        return None
    return pcts[1] if len(pcts) == 4 else pcts[0]


def extract_top_customers(text: str) -> dict:
    m = re.search(r"top\s+(five|5|ten|10)\s+customers\s*\(([^)]{0,400})\)", text, re.I)
    if not m:
        return {}
    pcts = [float(x) for x in re.findall(r"([\d.]+)\s*%", m.group(2))]
    if not pcts:
        return {}
    n = 5 if m.group(1).lower() in ("five", "5") else 10
    return {"n": n, "pct": pcts[1] if len(pcts) == 4 else pcts[0]}


def extract_receivable_days(text: str, n_fy: int = 3) -> list[float]:
    m = re.search(r"Trade receivables?\s*(?:\n\s*)?days[^\n]*?((?:\d+(?:\.\d+)?\s+){%d,4}\d+(?:\.\d+)?)" % (n_fy - 1), text, re.I)
    return _fy_only([float(x) for x in m.group(1).split()], n_fy) if m else []


def extract_inventory(text: str, n_fy: int = 3) -> list[float]:
    m = re.search(r"^\s*Inventories\s+Total\s+([\d,.\s]+)$", text, re.I | re.M)
    if not m:
        return []
    vals = _nums(m.group(1))
    return [round(v * unit_to_crore(text), 2) for v in _fy_only(vals, n_fy)] if len(vals) >= n_fy else []


def extract_all(text: str, n_fy: int = 3) -> dict:
    out = {}
    for key, fn in (("ocf", lambda t: extract_ocf(t, n_fy)), ("pledged", extract_pledge), ("litigation", extract_litigation),
                    ("rpt_pct", extract_rpt_pct), ("top_customers", extract_top_customers),
                    ("receivable_days", lambda t: extract_receivable_days(t, n_fy)), ("inventory", lambda t: extract_inventory(t, n_fy))):
        try:
            out[key] = fn(text)
        except Exception as exc:  # one bad regex must not cost the other fields
            logger.warning("RHP extractor %s failed: %s", key, exc)
            out[key] = None
    return out


def rhp_text(f: Fetcher, url: str, cache_dir: Path) -> str:
    name = re.sub(r"[^A-Za-z0-9_]", "_", url.rsplit("/", 1)[-1])
    cached = cache_dir / (name + ".txt")
    if cached.is_file():
        return cached.read_text(encoding="utf-8")
    blob = f.get_bytes(url, SRC, "rhp")
    try:
        z = zipfile.ZipFile(io.BytesIO(blob))
        pdfs = [n for n in z.namelist() if n.lower().endswith(".pdf")]
        pick = next((n for n in pdfs if "_rhp" in n.lower()), pdfs[0] if pdfs else None)
        if not pick:
            raise FetchError("rhp: zip has no PDF")
        pdf = z.read(pick)
    except zipfile.BadZipFile:
        pdf = blob
    from pypdf import PdfReader

    reader = PdfReader(io.BytesIO(pdf))
    text = "\n\f\n".join((p.extract_text() or "") for p in reader.pages)
    cache_dir.mkdir(parents=True, exist_ok=True)
    cached.write_text(text, encoding="utf-8")
    return text
