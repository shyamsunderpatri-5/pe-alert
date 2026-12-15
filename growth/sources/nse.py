"""NSE (official, robots.txt allows /): equity list, sector lists, bhavcopy prices, Nifty 500 closes, quarterly
results XBRL (legacy results API until Dec 2024 + SEBI Integrated Filing from 2025), shareholding XBRL,
announcements (auditor / SEBI / equity-raise events) and investor-presentation PDFs (order book, best effort).

Parsers are pure functions (tested offline with fixtures); fetchers wrap them and never raise past FetchError.
"""

from __future__ import annotations

import csv
import io
import json
import logging
import re
import zipfile
from datetime import date, datetime, timedelta

from ..fetch import FetchError, GrowthFetcher

logger = logging.getLogger("growth.nse")
SRC = "nse"
MON = ["JAN", "FEB", "MAR", "APR", "MAY", "JUN", "JUL", "AUG", "SEP", "OCT", "NOV", "DEC"]


def _num(s) -> float | None:
    try:
        return float(str(s).replace(",", "").strip())
    except (TypeError, ValueError):
        return None


def _date(s) -> date | None:
    if not s or str(s).strip() in ("-", ""):
        return None
    s = str(s).strip()
    for fmt in ("%d-%b-%Y %H:%M:%S", "%d-%b-%Y %H:%M", "%d-%b-%Y", "%Y-%m-%d", "%d-%m-%Y", "%d%m%Y%H%M%S"):
        try:
            return datetime.strptime(s.title() if "%b" in fmt else s, fmt).date()
        except ValueError:
            continue
    return None


# -- lists -----------------------------------------------------------------------------------------------------------
def parse_equity_list(text: str) -> list[dict]:
    out = []
    for r in csv.DictReader(io.StringIO(text)):
        r = {k.strip(): (v or "").strip() for k, v in r.items() if k}
        out.append({"symbol": r.get("SYMBOL"), "name": r.get("NAME OF COMPANY"), "series": r.get("SERIES"),
                    "listed": (_date(r.get("DATE OF LISTING")) or None), "isin": r.get("ISIN NUMBER"),
                    "face_value": _num(r.get("FACE VALUE"))})
    return [r for r in out if r["symbol"]]


def parse_sector_list(text: str) -> dict[str, str]:
    out = {}
    for r in csv.DictReader(io.StringIO(text)):
        sym, ind = (r.get("Symbol") or "").strip(), (r.get("Industry") or "").strip()
        if sym and ind:
            out[sym] = ind
    return out


def parse_surveillance(asm, gsm) -> set[str]:
    out = set()
    if isinstance(asm, dict):
        for part in asm.values():
            for r in (part or {}).get("data", []) if isinstance(part, dict) else []:
                if r.get("symbol"):
                    out.add(r["symbol"].strip())
    for r in gsm or []:
        if isinstance(r, dict) and r.get("symbol"):
            out.add(r["symbol"].strip())
    return out


# -- prices ----------------------------------------------------------------------------------------------------------
EQ_SERIES = {"EQ", "BE", "BZ", "SM", "ST"}


def parse_bhavcopy(raw: bytes) -> dict[str, tuple]:
    """symbol -> (close, traded value ₹, previous close). Handles the UDiFF format (Jul 2024+) and the old cm*bhav
    format. NSE's previous close is NOT adjusted on an ex-date (stored for reference only); split / bonus factors
    come from the corporate-actions list (corp_actions)."""
    z = zipfile.ZipFile(io.BytesIO(raw))
    text = z.read(z.namelist()[0]).decode("utf-8", errors="replace")
    rd = csv.DictReader(io.StringIO(text))
    out = {}
    for r in rd:
        if "TckrSymb" in r:
            sym, ser, close, val = r.get("TckrSymb"), r.get("SctySrs"), r.get("ClsPric"), r.get("TtlTrfVal")
            pv = r.get("PrvsClsgPric")
        else:
            sym, ser, close, val = r.get("SYMBOL"), r.get("SERIES"), r.get("CLOSE"), r.get("TOTTRDVAL")
            pv = r.get("PREVCLOSE")
        if not sym or (ser or "").strip() not in EQ_SERIES:
            continue
        c, v = _num(close), _num(val)
        if c is None:
            continue
        prev = out.get(sym.strip())
        if prev is None or (ser or "").strip() == "EQ":
            out[sym.strip()] = (c, v or 0.0, _num(pv) if pv else None)
    return out


def parse_index_close(text: str, name: str) -> float | None:
    for r in csv.DictReader(io.StringIO(text)):
        if (r.get("Index Name") or "").strip().lower() == name.lower():
            return _num(r.get("Closing Index Value"))
    return None


def bhav_url(cfg: dict, d: date) -> str:
    n = cfg["sources"]["nse"]
    if d >= date.fromisoformat(n["bhav_new_from"]):
        return n["bhav_new"].format(ymd=d.strftime("%Y%m%d"))
    return n["bhav_old"].format(yyyy=d.year, MON=MON[d.month - 1], dd=f"{d.day:02d}")


def fetch_day(f: GrowthFetcher, cfg: dict, d: date) -> tuple[dict | None, float | None]:
    """(prices, index close) for one day; (None, None) when NSE was closed (404)."""
    try:
        raw = f.get_bytes(bhav_url(cfg, d), SRC, "filings")
    except FetchError as exc:
        if "404" in str(exc):
            return None, None
        raise
    rows = parse_bhavcopy(raw)
    idx = None
    try:
        t = f.get(cfg["sources"]["nse"]["index_close"].format(dmy=d.strftime("%d%m%Y")), SRC, "filings")
        idx = parse_index_close(t, cfg["sources"]["nse"]["index_name"])
    except FetchError:
        pass
    return rows, idx


# -- corporate actions (splits / bonuses / consolidations) -------------------------------------------------------------
CORP_ACTIONS = "https://www.nseindia.com/api/corporates-corporateActions?index=equities&from_date={a}&to_date={b}"
_BONUS = re.compile(r"\bbonus\s+(\d+)\s*:\s*(\d+)", re.I)
_FACE = re.compile(r"(?:split|sub-?division|consolidation)\b.*?from\s+(?:rs\.?|re\.?)\s*([\d.]+).*?to\s+(?:rs\.?|re\.?)\s*([\d.]+)",
                   re.I)
_NOT_SHARES = re.compile(r"ncrps|preference|debenture|warrant|\bncd", re.I)


def share_multiplier(subject: str) -> float | None:
    """Shares after / before for one corporate action: 'Bonus 1:2' (1 new per 2 held) -> 1.5; 'Face Value Split
    (Sub-Division) - From Rs 10/- Per Share To Re 1/- Per Share' -> 10; consolidation Rs 1 -> Rs 10 -> 0.1.
    None for anything else (dividends, rights, bonus preference shares / NCRPS, ...)."""
    if not subject or _NOT_SHARES.search(subject):
        return None
    mult = 1.0
    for a, b in _BONUS.findall(subject):
        if int(b) > 0:
            mult *= (int(a) + int(b)) / int(b)
    m = _FACE.search(subject)
    if m:
        old, new = float(m.group(1)), float(m.group(2))
        if old > 0 and new > 0:
            mult *= old / new
    return None if abs(mult - 1) < 1e-9 else mult


def corp_actions(f: GrowthFetcher, cfg: dict, a: date, b: date) -> list[tuple[str, str, float]]:
    """[(symbol, ex-date ISO, share multiplier)] for EQ-series splits / bonuses / consolidations with ex-date in [a, b]."""
    url = CORP_ACTIONS.format(a=a.strftime("%d-%m-%Y"), b=b.strftime("%d-%m-%Y"))
    rows = json.loads(f.get(url, SRC, "filings") or "[]")
    out = []
    for r in rows if isinstance(rows, list) else []:
        if (r.get("series") or "EQ") not in ("EQ", "BE", "BZ", "SM", "ST"):
            continue
        mult = share_multiplier(r.get("subject") or "")
        try:
            ex = datetime.strptime(r.get("exDate") or "", "%d-%b-%Y").date().isoformat()
        except ValueError:
            continue
        if mult and r.get("symbol"):
            out.append((r["symbol"], ex, round(mult, 6)))
    return out


# -- XBRL (results) ----------------------------------------------------------------------------------------------------
PARSER_VERSION = 3  # 2: legacy files with undefined standard contexts (before ~2022) now parse; 3: diluted EPS

# Legacy NSE files (before ~2022) reference the standard contexts (OneD = the quarter, FourD = year to date,
# OneI = balance-sheet date ...) without defining them; their dates are only in the reporting-period tags.
_STD_CTX = re.compile(r"^(One|Two|Three|Four|Five|Six)(D|I)$")
_CTX = re.compile(r"<xbrli:context id=\"([^\"]+)\">(.*?)</xbrli:context>", re.S)
_FACT = re.compile(r"<(in-bse-fin|in-capmkt):(\w+)\b([^>]*?)(?:/>|>([^<]*)</)", re.S)
_CREF = re.compile(r"contextRef=\"([^\"]+)\"")


def _contexts(x: str) -> dict[str, dict]:
    out = {}
    for cid, body in _CTX.findall(x):
        dim = "<xbrldi:explicitMember" in body or "<xbrli:segment" in body
        st = re.search(r"<xbrli:startDate>([\d-]+)<", body)
        en = re.search(r"<xbrli:endDate>([\d-]+)<", body)
        ins = re.search(r"<xbrli:instant>([\d-]+)<", body)
        out[cid] = {"dim": dim, "start": st.group(1) if st else None, "end": en.group(1) if en else None,
                    "instant": ins.group(1) if ins else None}
    return out


def parse_results_xbrl(x: str, filed: str, basis: str, url: str = "") -> dict:
    """One results / integrated-filing XBRL -> {periods: [...], balance: [...], events: [...]}."""
    ctx = _contexts(x)
    vals: dict[str, dict[str, str]] = {}  # context -> tag -> raw value
    for _pfx, tag, attrs, v in _FACT.findall(x):
        cm = _CREF.search(attrs)
        cref = cm.group(1) if cm else None
        c = ctx.get(cref) if cref else None
        if c is None and cref and _STD_CTX.match(cref):  # undefined standard context (legacy files)
            c = ctx[cref] = {"dim": False, "start": None, "end": None, "instant": None, "synthetic": True}
        if not c or c["dim"] or v is None:
            continue
        vals.setdefault(cref, {}).setdefault(tag, v.strip())
    # synthetic instant contexts (OneI ...) take the end date of the matching duration context (OneD ...)
    for cref, c in ctx.items():
        if c.get("synthetic") and cref.endswith("I"):
            dd = vals.get(cref[:-1] + "D") or next((d for k, d in vals.items() if k.endswith("D")), {})
            end = _date(dd.get("DateOfEndOfReportingPeriod"))
            c["instant"] = end.isoformat() if end else None
    periods, balance, events = [], [], []

    def n(d: dict, *tags):
        for t in tags:
            if t in d:
                v = _num(d[t])
                if v is not None:
                    return v
        return None

    def nsum(d: dict, *tags):
        got = [n(d, t) for t in tags]
        got = [g for g in got if g is not None]
        return sum(got) if got else None

    shares = None
    for cref, d in vals.items():
        c = dict(ctx[cref])
        # legacy NSE files declare the same dates on every duration context; the reporting-period tags inside
        # each context carry the true period (e.g. 9-month YTD in a Q3 filing)
        ds, de = _date(d.get("DateOfStartOfReportingPeriod")), _date(d.get("DateOfEndOfReportingPeriod"))
        if (c["start"] or (c.get("synthetic") and not c["instant"])) and ds and de:
            c["start"], c["end"] = ds.isoformat(), de.isoformat()
        if c["start"] and c["end"]:
            days = (date.fromisoformat(c["end"]) - date.fromisoformat(c["start"])).days + 1
            months = round(days / 30.44)
            if months not in (3, 6, 9, 12):
                continue
            rev = n(d, "RevenueFromOperations", "Revenue", "Income")
            pbt = n(d, "ProfitBeforeExceptionalItemsAndTax", "ProfitBeforeTax")
            fin = n(d, "FinanceCosts")
            dep = n(d, "DepreciationDepletionAndAmortisationExpense")
            oth = n(d, "OtherIncome") or 0.0
            mat = [n(d, "CostOfMaterialsConsumed"), n(d, "PurchasesOfStockInTrade")]
            chg = n(d, "ChangesInInventoriesOfFinishedGoodsWorkInProgressAndStockInTrade") or 0.0
            gp = None
            if rev is not None and any(v for v in mat if v):
                gp = rev - sum(v for v in mat if v) - chg
            ebit = None if pbt is None else pbt + (fin or 0.0) - oth
            rec = {"start": c["start"], "end": c["end"], "months": months, "filed": filed, "basis": basis,
                   "revenue": rev, "gross_profit": gp,
                   "ebit": ebit, "ebitda": None if ebit is None or dep is None else ebit + dep,
                   "pat": n(d, "ProfitOrLossAttributableToOwnersOfParent") or n(d, "ProfitLossForPeriod"),
                   "interest": fin, "da": dep,
                   "ocf": n(d, "CashFlowsFromUsedInOperatingActivities"),
                   "capex": n(d, "PurchaseOfPropertyPlantAndEquipmentClassifiedAsInvestingActivities"),
                   "eps": next((v for v in (n(d, t) for t in (
                       "DilutedEarningsLossPerShareFromContinuingAndDiscontinuedOperations",
                       "DilutedEarningsPerShareAfterExtraordinaryItems",
                       "DilutedEarningsLossPerShareFromContinuingOperations")) if v), None),  # 0.00 = placeholder
                   "src": url[-60:]}
            if any(rec[k] is not None for k in ("revenue", "pat", "ocf")):
                periods.append(rec)
            pu, fv = n(d, "PaidUpValueOfEquityShareCapital"), n(d, "FaceValueOfEquityShareCapital")
            if pu and fv and (months == 3 or shares is None):
                shares = (c["end"], pu / fv)
            op = d.get("OpinionOfAuditors") or d.get("DeclarationOfUnmodifiedOpinionOrStatementOnImpactOfAuditQualification")
            if op and re.search(r"qualified|adverse|disclaimer|statement on impact", op, re.I) and \
                    not re.search(r"unmodified|unqualified", op, re.I):
                events.append({"date": filed, "filed": filed, "type": "qualified_opinion",
                               "text": f"auditor opinion: {op[:60]}", "url": url})
        elif c["instant"]:
            eq = n(d, "EquityAttributableToOwnersOfParent", "Equity")
            if eq is None:
                continue
            balance.append({"date": c["instant"], "filed": filed, "equity": eq,
                            "debt": nsum(d, "BorrowingsCurrent", "BorrowingsNoncurrent"),
                            "cash": nsum(d, "CashAndCashEquivalents", "BankBalanceOtherThanCashAndCashEquivalents"),
                            "receivables": nsum(d, "TradeReceivablesCurrent", "TradeReceivablesNoncurrent"),
                            "inventory": n(d, "Inventories")})
    if shares:
        b = next((b for b in balance if b["date"] == shares[0]), None)
        if b:
            b["shares"] = shares[1]
        else:
            balance.append({"date": shares[0], "filed": filed, "shares": shares[1]})
    # some filings tag the auditor opinion on a dimensioned context: search the raw text as a fallback
    if not events:
        mo = re.search(r"<in-capmkt:OpinionOfAuditors[^>]*>([^<]+)<", x)
        if mo and re.search(r"qualified|adverse|disclaimer", mo.group(1), re.I) and \
                not re.search(r"unmodified|unqualified", mo.group(1), re.I):
            events.append({"date": filed, "filed": filed, "type": "qualified_opinion",
                           "text": f"auditor opinion: {mo.group(1)[:60]}", "url": url})
    return {"periods": periods, "balance": balance, "events": events}


def filing_index(legacy: list, integrated: dict | list) -> list[dict]:
    """Both results lists -> [{end, basis, filed, xbrl, id, revision}] newest first."""
    out = []
    for r in legacy or []:
        if not r.get("xbrl") or not r["xbrl"].lower().endswith(".xml"):
            continue
        end, filed = _date(r.get("toDate")), _date(r.get("broadCastDate") or r.get("filingDate"))
        if not end or not filed:
            continue
        basis = "consolidated" if (r.get("consolidated") or "").lower().startswith("consol") else "standalone"
        out.append({"end": end.isoformat(), "basis": basis, "filed": filed.isoformat(), "xbrl": r["xbrl"],
                    "id": f"L{r.get('seqNumber') or r['xbrl'][-40:]}", "revision": (r.get("reInd") or "N") != "N"})
    rows = integrated.get("data", []) if isinstance(integrated, dict) else (integrated or [])
    for r in rows:
        if not r.get("xbrl"):
            continue
        end, filed = _date(r.get("qe_Date")), _date(r.get("broadcast_Date") or r.get("creation_Date"))
        if not end or not filed:
            continue
        basis = "consolidated" if (r.get("consolidated") or "").lower().startswith("consol") else "standalone"
        out.append({"end": end.isoformat(), "basis": basis, "filed": filed.isoformat(), "xbrl": r["xbrl"],
                    "id": f"I{r.get('seq_Id') or r['xbrl'][-40:]}",
                    "revision": (r.get("type_Sub") or "").lower().startswith("revis")})
    out.sort(key=lambda r: (r["end"], r["filed"]), reverse=True)
    return out


def choose_filings(idx: list[dict], quarters: int) -> list[dict]:
    """Company basis = consolidated if the latest period has a consolidated filing; per period use that basis if
    filed, else the other. Revisions are kept (point-in-time picks them up from their own filing date)."""
    if not idx:
        return []
    latest_end = idx[0]["end"]
    basis = "consolidated" if any(r["end"] == latest_end and r["basis"] == "consolidated" for r in idx) else "standalone"
    ends = sorted({r["end"] for r in idx}, reverse=True)[:quarters]
    # basis switch in the last 8 quarters (e.g. a first subsidiary): keep both bases there, so growth can be
    # measured on one basis (pit.one_basis picks it)
    recent = ends[:8]
    switched = not all(any(r["end"] == e and r["basis"] == basis for r in idx) for e in recent)
    out = []
    for e in ends:
        rows = [r for r in idx if r["end"] == e]
        pick = rows if (switched and e in recent) else ([r for r in rows if r["basis"] == basis] or rows)
        out.extend(pick)
    return out


def results_index(f: GrowthFetcher, cfg: dict, sym: str) -> list[dict]:
    n = cfg["sources"]["nse"]
    from urllib.parse import quote
    q = quote(sym, safe="")
    legacy = f.get(n["results_legacy"].format(sym=q), SRC, "nse_api", as_json=True)
    try:
        integ = f.get(n["results_integrated"].format(sym=q), SRC, "nse_api", as_json=True)
    except FetchError:
        integ = []
    return filing_index(legacy, integ)


# -- shareholding ------------------------------------------------------------------------------------------------------
def parse_shp_list(rows: list) -> list[dict]:
    out = []
    for r in rows or []:
        d, filed = _date(r.get("date")), _date(r.get("broadcastDate") or r.get("submissionDate"))
        if not d:
            continue
        out.append({"date": d.isoformat(), "filed": (filed or d).isoformat(), "promoter": _num(r.get("pr_and_prgrp")),
                    "xbrl": r.get("xbrl"), "revised": (r.get("revisedData") or "N") != "N"})
    out.sort(key=lambda r: (r["date"], r["filed"]))
    return out


def parse_shp_xbrl(x: str) -> dict:
    """MF %, FII (FPI) %, domestic institutions %, pledge flag from a shareholding-pattern XBRL."""
    ctx_members = {}
    for cid, body in _CTX.findall(x):
        mm = re.findall(r"<xbrldi:explicitMember dimension=\"[^\"]*CategoryOfShareholdersAxis\">[^:<]*:(\w+)Member<", body)
        if mm:
            ctx_members[cid] = mm[0]
    pct = {}
    for cref, v in re.findall(r"<in-bse-shp:ShareholdingAsAPercentageOfTotalNumberOfShares\s+contextRef=\"([^\"]+)\"[^>]*>([^<]+)<", x):
        mem = ctx_members.get(cref)
        if mem and mem not in pct:
            pct[mem] = _num(v)

    def p(k):
        v = pct.get(k)
        return None if v is None else round(v * 100 if v <= 1.0 else v, 2)
    pl = re.search(r"<in-bse-shp:WhetherAnySharesHeldByPromotersAreEncumberedUnderPledged\s+contextRef=\"[^\"]+\"[^>]*>([^<]+)<", x)
    pledged = None if not pl else pl.group(1).strip().lower() in ("true", "yes")
    mf, fii = p("MutualFundsOrUTI"), p("InstitutionsForeign")
    return {"mf": mf, "fii": fii, "dii": p("InstitutionsDomestic"), "pledged": pledged,
            "inst_pct": None if mf is None and fii is None else round((mf or 0) + (fii or 0), 2),
            "promoter_x": p("ShareholdingOfPromoterAndPromoterGroup")}


# -- announcements -> events ----------------------------------------------------------------------------------------
_RAISE = re.compile(r"preferential issue|qualified institutional placement|\bqip\b|rights issue|further public offer", re.I)
# revenue step-change evidence (not red flags): inorganic (acquisition / merger) vs order wins
_ACQ_DESC = re.compile(r"^(acquisition|amalgamation\s*/\s*merger|scheme of arrangement|merger)", re.I)
_ACQ_TEXT = re.compile(r"acqui(?:re|red|res|ring|sition)\s+(?:of\s+)?(?:\d|100|a\s|an\s|the\s|stake|majority|controlling|"
                       r"business|equity|shares)|share purchase agreement|business transfer agreement|slump sale|"
                       r"amalgamation|scheme of (?:arrangement|merger)|\bmerger\b", re.I)
_ACQ_NOT = re.compile(r"substantial acquisition|takeover regulation|regulation 29|regulation 31|incorporation of|"
                      r"\besop|\besos|buy-?back|acquisition of shares by (?:the )?promoter", re.I)
_ORDER = re.compile(r"bagging|receiv\w* of (?:an? )?(?:new )?orders?|orders?\s*/\s*contracts|order (?:worth|valued|of rs|"
                    r"aggregating|inflow)|letter of (?:award|intent)|\bLoA\b|work order|purchase order", re.I)
_AUD_NOT_STAT = re.compile(r"internal auditor|secretarial auditor|cost auditor|tax auditor", re.I)


def parse_announcements(rows: list) -> tuple[list[dict], list[dict]]:
    """-> (events, investor presentations [{date, url}])."""
    events, pres, last_raise = [], [], None
    for r in sorted(rows or [], key=lambda r: r.get("dt") or ""):
        d = _date(r.get("an_dt"))
        if not d:
            continue
        desc = (r.get("desc") or "").strip()
        text = (r.get("attchmntText") or "").strip()
        both = f"{desc} {text}"
        url = r.get("attchmntFile")
        iso = d.isoformat()
        ev = None
        if re.search(r"auditor", both, re.I) and re.search(r"resign", both, re.I) and not _AUD_NOT_STAT.search(both):
            ev = "auditor_resignation"
        elif re.search(r"change in auditors?", desc, re.I) and not _AUD_NOT_STAT.search(both):
            ev = "auditor_change"
        elif re.search(r"\bSEBI\b", both) and re.search(r"show cause|adjudicat|penalt|interim order|final order|\border\b", both, re.I) \
                and not re.search(r"pursuant to|in compliance with|under regulation", both, re.I):
            ev = "regulatory_action"
        elif re.search(r"going concern", both, re.I):
            ev = "going_concern"
        elif _RAISE.search(desc):
            if not last_raise or (d - last_raise).days > 45:
                ev, last_raise = "equity_raise", d
        if not ev:
            if (_ACQ_DESC.search(desc) or _ACQ_TEXT.search(both)) and not _ACQ_NOT.search(both):
                ev = acq_kind(both)
            elif _ORDER.search(both):
                ev = "order_win"
        if ev:
            long_text = ev in ("acquisition", "order_win") and len(text) > len(desc)
            events.append({"date": iso, "filed": iso, "type": ev, "text": (text if long_text else desc or text)[:160],
                           "url": url})
        if desc.lower() == "investor presentation" and url and url.lower().endswith(".pdf"):
            pres.append({"date": iso, "url": url})
    return events, pres


# -- order book from PDFs (best effort) -------------------------------------------------------------------------------
_UNIT = {"cr": 1e7, "crore": 1e7, "crores": 1e7, "bn": 1e9, "billion": 1e9, "mn": 1e6, "million": 1e6,
         "lakh": 1e5, "lakhs": 1e5, "lac": 1e5}
_OB = re.compile(r"order\s*book[^0-9₹]{0,40}?(?:₹|rs\.?|inr)?\s*([\d,]+(?:\.\d+)?)\s*(crores?|cr|bn|billion|mn|million|lakhs?|lac)\b", re.I)
_INFLOW = re.compile(r"order\s*inflows?[^%]{0,80}?(?:up|grew|growth\s+of|increase\s+of|rose)\s*(?:by\s*)?([\d.]+)\s*%", re.I)


def parse_order_book_text(text: str) -> dict | None:
    t = re.sub(r"\s+", " ", text)
    m = _OB.search(t)
    if not m:
        return None
    v = _num(m.group(1))
    if not v:
        return None
    out = {"value": v * _UNIT[m.group(2).lower()], "text": t[max(0, m.start() - 20): m.end() + 40]}
    mi = _INFLOW.search(t)
    out["inflow_growth"] = _num(mi.group(1)) if mi else None
    return out


def order_book_from_pdf(f: GrowthFetcher, cfg: dict, url: str, max_pages: int = 30) -> dict | None:
    from pypdf import PdfReader  # in requirements (used by the IPO module)

    raw = f.get_bytes(url, SRC, "filings")
    if len(raw) > cfg["sources"]["nse"]["max_pdf_mb"] * 1048576:
        return None
    reader = PdfReader(io.BytesIO(raw))
    for i, page in enumerate(reader.pages):
        if i >= max_pages:
            break
        try:
            hit = parse_order_book_text(page.extract_text() or "")
        except Exception:  # a broken page never stops the scan
            continue
        if hit:
            hit["page"] = i + 1
            return hit
    return None


_GENERIC = re.compile(r"has (?:informed|submitted) (?:to )?the exchange|^\s*$", re.I)
_ACQ_PDF = re.compile(  # a corporate deal, not "customer acquisition" / "talent acquisition" / "acquire guests"
    r"(?:complet\w*|consummat\w*|announc\w*|signed|execut\w*|entered into|definitive|agreement)\b[^.]{0,60}?\bacqui(?:re|sition)"
    r"|acqui(?:re|red|res|ring|sition)\s+(?:of\s+)?(?:\d+(?:\.\d+)?\s*%|(?:a\s+|the\s+)?(?:entire\s+|majority\s+|controlling\s+|"
    r"\d+(?:\.\d+)?\s*%\s+)?(?:equity|shares|stake|share capital|business|undertaking))"
    r"|(?:recently|has|have|had)\s+acquired\b|share purchase agreement|business transfer agreement|slump sale"
    r"|amalgamation|scheme of (?:arrangement|merger)|\bmerger\b", re.I)
_INTERNAL = re.compile(r"(?:wholly[\s-]*owned|step[\s-]*down|own)\s+subsidiar", re.I)


def acq_kind(snippet: str) -> str:
    """Merger of the company's own subsidiaries = internal restructuring, not a purchase."""
    if _INTERNAL.search(snippet) and re.search(r"merger|amalgamation|scheme", snippet, re.I) and \
            not re.search(r"acquired|acquisition of\s+(?:\d|100|equity|shares|stake)", snippet, re.I):
        return "internal_merger"
    return "acquisition"


_ACQ_CONTEXT_NOT = re.compile(r"(?:customer|guest|talent|user|client|patient|subscriber|lead|traffic|demand|data)s?\s*$", re.I)
PDF_CATEGORIES = ("press release", "general updates", "updates", "outcome of board meeting", "acquisition",
                  "investor presentation", "bagging/receiving of orders/contracts")


def unread_pdf_announcements(rows: list, start: str, end: str, done: set) -> list[dict]:
    """Announcements in [start, end] whose own text says nothing (only "has informed the Exchange ..."), with a PDF,
    in categories that can carry an acquisition or order: newest first."""
    out = []
    for r in rows or []:
        d = _date(r.get("an_dt"))
        url = r.get("attchmntFile") or ""
        desc = (r.get("desc") or "").strip()
        if not d or not url.lower().endswith(".pdf") or url in done or not (start <= d.isoformat() <= end):
            continue
        if desc.lower() not in PDF_CATEGORIES:
            continue
        text = (r.get("attchmntText") or "").strip()
        if text and not (_GENERIC.search(text) and len(text) < 250):
            continue
        out.append({"date": d.isoformat(), "desc": desc, "url": url})
    return sorted(out, key=lambda r: r["date"], reverse=True)


def classify_pdf_text(text: str) -> tuple[str | None, str]:
    """-> ("acquisition" | "order_win" | None, snippet around the hit)."""
    t = re.sub(r"\s+", " ", text)
    for kind, rx in (("acquisition", _ACQ_PDF), ("order_win", _ORDER)):
        for mo in rx.finditer(t):
            snip = t[max(0, mo.start() - 90): mo.end() + 110]
            if kind == "acquisition" and (_ACQ_NOT.search(snip) or _ACQ_CONTEXT_NOT.search(t[max(0, mo.start() - 25):
                                                                                             mo.start()])):
                continue
            if kind == "acquisition" and re.search(r"acquisition costs?|cost of acquisition", snip, re.I) and \
                    not re.search(r"acquired|equity|shares|stake", snip, re.I):
                continue
            return (acq_kind(snip) if kind == "acquisition" else kind), snip.strip()
    return None, ""


def announcement_pdf(f: GrowthFetcher, cfg: dict, url: str, max_pages: int = 5) -> tuple[str | None, str]:
    from pypdf import PdfReader

    raw = f.get_bytes(url, SRC, "filings")
    if len(raw) > cfg["sources"]["nse"]["max_pdf_mb"] * 1048576:
        return None, ""
    parts = []
    for i, page in enumerate(PdfReader(io.BytesIO(raw)).pages):
        if i >= max_pages:
            break
        try:
            parts.append(page.extract_text() or "")
        except Exception:  # a broken page never stops the scan
            continue
    return classify_pdf_text(" ".join(parts))


def recent_days(n: int, today: date) -> list[date]:
    return [today - timedelta(days=k) for k in range(n)]
