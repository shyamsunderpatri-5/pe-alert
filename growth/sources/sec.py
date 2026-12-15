"""SEC EDGAR (official; fair access: declared User-Agent, <= 10 req/s — we use <= 5): ticker list, submissions
(SIC, forms, 8-K items), XBRL companyfacts (every fact carries its `filed` date -> point-in-time), Form 4.

Memory: companyfacts JSON is parsed for one company at a time, reduced to ~20 compact series and released.
"""

from __future__ import annotations

import gc
import json
import logging
import re
from datetime import date, timedelta

from ..fetch import FetchError, GrowthFetcher

logger = logging.getLogger("growth.sec")
SRC = "sec"
QUARTERLY_FORMS = {"10-K", "10-Q", "10-K/A", "10-Q/A", "10-KT", "10-QT"}

FLOW_TAGS = {
    "revenue": ["RevenueFromContractWithCustomerExcludingAssessedTax", "Revenues", "SalesRevenueNet",
                "RevenueFromContractWithCustomerIncludingAssessedTax", "SalesRevenueGoodsNet", "SalesRevenueServicesNet"],
    "gross_profit": ["GrossProfit"],
    "cost_of_revenue": ["CostOfRevenue", "CostOfGoodsAndServicesSold", "CostOfGoodsSold", "CostOfServices"],
    "ebit": ["OperatingIncomeLoss"],
    "pat": ["NetIncomeLoss", "ProfitLoss", "NetIncomeLossAvailableToCommonStockholdersBasic"],
    "interest": ["InterestExpense", "InterestExpenseNonoperating", "InterestExpenseDebt"],
    "da": ["DepreciationDepletionAndAmortization", "DepreciationAndAmortization", "DepreciationAmortizationAndAccretionNet",
           "Depreciation"],
    "ocf": ["NetCashProvidedByUsedInOperatingActivities", "NetCashProvidedByUsedInOperatingActivitiesContinuingOperations"],
    "capex": ["PaymentsToAcquirePropertyPlantAndEquipment", "PaymentsToAcquireProductiveAssets"],
}
INSTANT_TAGS = {
    "equity": ["StockholdersEquity", "StockholdersEquityIncludingPortionAttributableToNoncontrollingInterest"],
    "debt_total": ["LongTermDebt", "DebtInstrumentCarryingAmount"],
    "debt_nc": ["LongTermDebtNoncurrent", "LongTermDebtAndCapitalLeaseObligations"],
    "debt_c": ["LongTermDebtCurrent", "DebtCurrent"],
    "debt_st": ["ShortTermBorrowings"],
    "cash": ["CashAndCashEquivalentsAtCarryingValue", "CashCashEquivalentsRestrictedCashAndRestrictedCashEquivalents"],
    "receivables": ["AccountsReceivableNetCurrent", "ReceivablesNetCurrent"],
    "inventory": ["InventoryNet"],
}
SHARE_TAGS = [("dei", "EntityCommonStockSharesOutstanding"), ("us-gaap", "CommonStockSharesOutstanding")]


def _days(a: str, b: str) -> int:
    return (date.fromisoformat(b) - date.fromisoformat(a)).days + 1


def _months(start: str, end: str) -> int:
    return round(_days(start, end) / 30.44)


# -- lists -------------------------------------------------------------------------------------------------------------
def parse_tickers(j: dict) -> list[dict]:
    fields = j.get("fields") or []
    out = []
    for row in j.get("data") or []:
        r = dict(zip(fields, row))
        if r.get("ticker") and r.get("cik"):
            out.append({"cik": int(r["cik"]), "name": r.get("name"), "ticker": str(r["ticker"]).upper(),
                        "exchange": r.get("exchange")})
    return out


def parse_submissions(j: dict) -> dict:
    rec = j.get("filings", {}).get("recent", {})
    n = len(rec.get("form", []))
    filings = [{k: (rec.get(k) or [None] * n)[i] for k in
                ("form", "filingDate", "reportDate", "accessionNumber", "primaryDocument", "items")} for i in range(n)]
    try:
        sic = int(j.get("sic") or 0)
    except ValueError:
        sic = 0
    return {"cik": int(j.get("cik") or 0), "name": j.get("name"), "sic": sic, "sic_desc": j.get("sicDescription"),
            "tickers": j.get("tickers") or [], "exchanges": j.get("exchanges") or [],
            "entity_type": j.get("entityType"), "filings": filings}


def sector_for_sic(sic: int, cfg: dict) -> str:
    for lo, hi, name in cfg.get("us_sic_sectors") or []:
        if lo <= sic <= hi:
            return name
    return "Other"


# -- companyfacts -> compact point-in-time facts ---------------------------------------------------------------------
def _series(facts: dict, ns: str, tags: list[str], unit: str = "USD") -> dict:
    """{(start|None, end): [(filed, val)]} merged over tags in priority order (a lower-priority tag only fills periods
    the higher ones lack — companies switch tags over the years)."""
    out: dict = {}
    for tag in tags:
        units = ((facts.get(ns) or {}).get(tag) or {}).get("units") or {}
        rows = units.get(unit) or []
        got: dict = {}
        for r in rows:
            if r.get("form") not in QUARTERLY_FORMS or r.get("val") is None or not r.get("filed"):
                continue
            key = (r.get("start"), r["end"])
            got.setdefault(key, []).append((r["filed"], float(r["val"])))
        for key, vals in got.items():
            if key not in out:
                out[key] = vals
    for key in out:  # keep the first filing of each distinct value (later identical comparatives add nothing)
        seen, keep = set(), []
        for filed, val in sorted(out[key]):
            if val not in seen:
                keep.append((filed, val))
                seen.add(val)
        out[key] = keep
    return out


def _at(vals: list | None, filed: str):
    """Latest value filed on or before `filed`."""
    best = None
    for f, v in vals or []:
        if f <= filed:
            best = v
    return best


def parse_companyfacts(j: dict) -> dict:
    facts = j.get("facts") or {}
    flows = {k: _series(facts, "us-gaap", tags) for k, tags in FLOW_TAGS.items()}
    inst = {k: _series(facts, "us-gaap", tags) for k, tags in INSTANT_TAGS.items()}
    eps_s = _series(facts, "us-gaap", ["EarningsPerShareDiluted"], "USD/shares")
    shares: dict = {}
    for ns, tag in SHARE_TAGS:
        for key, vals in _series(facts, ns, [tag], "shares").items():
            shares.setdefault(key[1], vals)

    # durations: snapshot per (period, filed date)
    periods = []
    for (start, end), rv in flows["revenue"].items():
        if not start:
            continue
        months = _months(start, end)
        if months not in (3, 6, 9, 12):
            continue
        filed_dates = sorted({f for k in flows for f, _v in flows[k].get((start, end), [])})
        for fd in filed_dates:
            rec = {"start": start, "end": end, "months": months, "filed": fd, "basis": "consolidated"}
            for k in flows:
                rec[k] = _at(flows[k].get((start, end)), fd)
            rec["eps"] = _at(eps_s.get((start, end)), fd)
            if rec["revenue"] is None:
                continue
            if rec["gross_profit"] is None and rec["cost_of_revenue"] is not None:
                rec["gross_profit"] = rec["revenue"] - rec["cost_of_revenue"]
            rec.pop("cost_of_revenue")
            rec["ebitda"] = None if rec["ebit"] is None or rec["da"] is None else rec["ebit"] + rec["da"]
            periods.append(rec)
    periods = derive_quarters(periods)

    balance = []
    dates = {end for k in inst for (_s, end) in inst[k]} | set(shares)
    for end in sorted(dates):
        filed_dates = sorted({f for k in inst for f, _v in inst[k].get((None, end), [])} |
                             {f for f, _v in shares.get(end, [])})
        for fd in filed_dates:
            b = {"date": end, "filed": fd}
            for k in inst:
                b[k] = _at(inst[k].get((None, end)), fd)
            if b["debt_total"] is not None:
                debt = b["debt_total"] + (b["debt_st"] or 0)
            elif any(b[k] is not None for k in ("debt_nc", "debt_c", "debt_st")):
                debt = sum(b[k] or 0 for k in ("debt_nc", "debt_c", "debt_st"))
            else:
                debt = 0.0 if b["equity"] is not None else None  # no debt tags at all: debt-free filer
            b = {"date": end, "filed": fd, "equity": b["equity"], "debt": debt, "cash": b["cash"],
                 "receivables": b["receivables"], "inventory": b["inventory"], "shares": _at(shares.get(end), fd)}
            if any(b[k] is not None for k in ("equity", "shares")):
                balance.append(b)
    auditor = []
    for r in (((facts.get("dei") or {}).get("AuditorFirmId") or {}).get("units") or {}).get("pure", []) or []:
        if r.get("filed") and r.get("val") is not None:
            auditor.append({"date": r["end"], "filed": r["filed"], "firm": str(r["val"])})
    return {"periods": periods, "balance": balance, "auditor_ids": auditor}


def derive_quarters(periods: list[dict]) -> list[dict]:
    """Add missing 3-month quarters as YTD(n) − YTD(n−3) (e.g. Q4 = FY − 9M), dated at the later filing."""
    flow = ("revenue", "gross_profit", "ebit", "ebitda", "pat", "interest", "da")
    have3 = {(p["end"]) for p in periods if p["months"] == 3}
    by_key: dict = {}
    for p in periods:
        by_key.setdefault((p["start"], p["months"]), []).append(p)
    out = list(periods)
    for p in periods:
        if p["months"] not in (6, 9, 12) or p["end"] in have3:
            continue
        prev = [q for q in by_key.get((p["start"], p["months"] - 3), [])
                if abs(_days(q["end"], p["end"]) - 92) <= 20]
        if not prev:
            continue
        q = max(prev, key=lambda q: q["filed"] if q["filed"] <= p["filed"] else "")
        if q["filed"] > p["filed"]:
            continue
        start = (date.fromisoformat(q["end"]) + timedelta(days=1)).isoformat()
        rec = {"start": start, "end": p["end"], "months": 3, "filed": p["filed"], "basis": "derived"}
        for k in flow:
            rec[k] = None if p.get(k) is None or q.get(k) is None else p[k] - q[k]
        rec["ocf"] = rec["capex"] = None
        out.append(rec)
        have3.add(p["end"])
    return out


def events_from_submissions(sub: dict, since: date) -> list[dict]:
    out, last_raise = [], None
    for fl in sorted(sub["filings"], key=lambda r: r.get("filingDate") or ""):
        fd = fl.get("filingDate")
        if not fd or fd < since.isoformat():
            continue
        form, items = fl.get("form") or "", fl.get("items") or ""
        acc = (fl.get("accessionNumber") or "").replace("-", "")
        url = f"https://www.sec.gov/Archives/edgar/data/{sub['cik']}/{acc}/{fl.get('primaryDocument') or ''}"
        if form.startswith("8-K") and "4.01" in items:
            out.append({"date": fd, "filed": fd, "type": "auditor_change", "text": "8-K Item 4.01 (auditor change)", "url": url})
        if form.startswith("8-K") and "4.02" in items:
            out.append({"date": fd, "filed": fd, "type": "restatement", "text": "8-K Item 4.02 (non-reliance)", "url": url})
        if form in ("NT 10-K", "NT 10-Q"):
            out.append({"date": fd, "filed": fd, "type": "late_filing", "text": form, "url": url})
        if form in ("S-1", "S-3", "424B4", "424B5"):
            d = date.fromisoformat(fd)
            if not last_raise or (d - last_raise).days > 45:
                out.append({"date": fd, "filed": fd, "type": "equity_raise", "text": f"{form} offering", "url": url})
                last_raise = d
    return out


_GC = re.compile(r"(?:there\s+is|raise[sd]?)\s+substantial\s+doubt\s+about\s+(?:the\s+company['’]s|its|our)\s+ability\s+to\s+continue\s+as\s+a\s+going\s+concern", re.I)
_RESIGN = re.compile(r"\b(resign|declin(?:ed|es)\s+to\s+stand)", re.I)


def going_concern_in(text: str) -> bool:
    return bool(_GC.search(re.sub(r"<[^>]+>", " ", text)))


def resigned_in(text: str) -> bool:
    return bool(_RESIGN.search(re.sub(r"<[^>]+>", " ", text)))


def parse_form4(xml: str) -> dict:
    """Open-market buys (P) and sales (S) in one Form 4, plus each owner's holding after the filing."""
    buy = sell = 0.0
    tdate = None
    for blk in re.findall(r"<nonDerivativeTransaction>(.*?)</nonDerivativeTransaction>", xml, re.S):
        code = re.search(r"<transactionCode>\s*(\w)\s*<", blk)
        sh = re.search(r"<transactionShares>\s*<value>\s*([\d.]+)", blk)
        px = re.search(r"<transactionPricePerShare>\s*<value>\s*([\d.]+)", blk)
        dt = re.search(r"<transactionDate>\s*<value>\s*([\d-]+)", blk)
        if dt:
            tdate = dt.group(1)[:10]
        if not code or not sh or not px:
            continue
        v = float(sh.group(1)) * float(px.group(1))
        if code.group(1) == "P":
            buy += v
        elif code.group(1) == "S":
            sell += v
    owner = re.search(r"<rptOwnerCik>\s*(\d+)", xml)
    after = re.findall(r"<sharesOwnedFollowingTransaction>\s*<value>\s*([\d.]+)", xml)
    return {"date": tdate, "buy_value": buy, "sell_value": sell, "owner": owner.group(1) if owner else None,
            "held_after": float(after[-1]) if after else None}


# -- fetch wrappers ------------------------------------------------------------------------------------------------------
def fetch_tickers(f: GrowthFetcher, cfg: dict) -> list[dict]:
    return parse_tickers(f.get(cfg["sources"]["sec"]["tickers"], SRC, "sec_meta", as_json=True))


def fetch_submissions(f: GrowthFetcher, cfg: dict, cik: int) -> dict:
    return parse_submissions(f.get(cfg["sources"]["sec"]["submissions"].format(cik=cik), SRC, "sec_meta", as_json=True))


def fetch_companyfacts(f: GrowthFetcher, cfg: dict, cik: int) -> dict:
    raw = f.get_bytes(cfg["sources"]["sec"]["companyfacts"].format(cik=cik), SRC, "filings")
    j = json.loads(raw)
    del raw
    out = parse_companyfacts(j)
    del j
    gc.collect()
    return out


def fetch_doc(f: GrowthFetcher, cfg: dict, cik: int, acc: str, doc: str) -> str:
    url = cfg["sources"]["sec"]["archives"].format(cik=cik, acc=acc.replace("-", ""), doc=doc)
    return f.get(url, SRC, "filings")


def form4_doc(primary: str) -> str:
    """'xslF345X05/form4.xml' -> 'form4.xml' (the raw XML, not the rendered page)."""
    return primary.split("/", 1)[1] if primary.startswith("xsl") and "/" in primary else primary
