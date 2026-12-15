"""Source parsers on small synthetic fixtures (shaped like the real NSE / SEC / Massive formats; made-up numbers)."""

import io
import json
import zipfile

from growth.sources import massive, nse, sec


def _ctx(cid, start=None, end=None, instant=None, member=None):
    seg = (f"<xbrli:segment><xbrldi:explicitMember dimension=\"in-bse-shp:CategoryOfShareholdersAxis\">"
           f"in-bse-shp:{member}Member</xbrldi:explicitMember></xbrli:segment>") if member else ""
    per = f"<xbrli:instant>{instant}</xbrli:instant>" if instant else \
        f"<xbrli:startDate>{start}</xbrli:startDate><xbrli:endDate>{end}</xbrli:endDate>"
    return f'<xbrli:context id="{cid}"><xbrli:entity><xbrli:identifier>X</xbrli:identifier>{seg}</xbrli:entity>' \
           f"<xbrli:period>{per}</xbrli:period></xbrli:context>"


def _fact(pfx, tag, cid, val):
    return f'<{pfx}:{tag} contextRef="{cid}" unitRef="INR" decimals="-5">{val}</{pfx}:{tag}>'


INTEGRATED = "<xbrli:xbrl>" + _ctx("OneD", "2026-07-01", "2026-09-30") + _ctx("FourD", "2026-04-01", "2026-09-30") + \
    _ctx("OneI", instant="2026-09-30") + "".join([
        _fact("in-capmkt", "RevenueFromOperations", "OneD", "1000000000"),
        _fact("in-capmkt", "RevenueFromOperations", "FourD", "1900000000"),
        _fact("in-capmkt", "CostOfMaterialsConsumed", "OneD", "600000000"),
        _fact("in-capmkt", "ProfitBeforeTax", "OneD", "150000000"),
        _fact("in-capmkt", "FinanceCosts", "OneD", "20000000"),
        _fact("in-capmkt", "OtherIncome", "OneD", "10000000"),
        _fact("in-capmkt", "DepreciationDepletionAndAmortisationExpense", "OneD", "30000000"),
        _fact("in-capmkt", "ProfitLossForPeriod", "OneD", "110000000"),
        _fact("in-capmkt", "ProfitOrLossAttributableToOwnersOfParent", "OneD", "0.00"),
        _fact("in-capmkt", "CashFlowsFromUsedInOperatingActivities", "FourD", "-50000000"),
        _fact("in-capmkt", "PaidUpValueOfEquityShareCapital", "OneD", "500000000"),
        _fact("in-capmkt", "FaceValueOfEquityShareCapital", "OneD", "10"),
        _fact("in-capmkt", "EquityAttributableToOwnersOfParent", "OneI", "4000000000"),
        _fact("in-capmkt", "BorrowingsCurrent", "OneI", "100000000"),
        _fact("in-capmkt", "BorrowingsNoncurrent", "OneI", "50000000"),
        _fact("in-capmkt", "TradeReceivablesCurrent", "OneI", "700000000"),
        _fact("in-capmkt", "Inventories", "OneI", "300000000"),
        _fact("in-capmkt", "OpinionOfAuditors", "OneD", "Qualified opinion"),
    ]) + "</xbrli:xbrl>"

# legacy NSE files declare the SAME dates on both duration contexts; the reporting-period tags carry the truth
LEGACY = "<xbrli:xbrl>" + _ctx("OneD", "2024-10-01", "2024-12-31") + _ctx("FourD", "2024-10-01", "2024-12-31") + "".join([
    _fact("in-bse-fin", "DateOfStartOfReportingPeriod", "OneD", "2024-10-01"),
    _fact("in-bse-fin", "DateOfEndOfReportingPeriod", "OneD", "2024-12-31"),
    _fact("in-bse-fin", "DateOfStartOfReportingPeriod", "FourD", "2024-04-01"),
    _fact("in-bse-fin", "DateOfEndOfReportingPeriod", "FourD", "2024-12-31"),
    _fact("in-bse-fin", "RevenueFromOperations", "OneD", "600000000"),
    _fact("in-bse-fin", "RevenueFromOperations", "FourD", "1700000000"),
    _fact("in-bse-fin", "ProfitLossForPeriod", "OneD", "60000000"),
    _fact("in-bse-fin", "DeclarationOfUnmodifiedOpinionOrStatementOnImpactOfAuditQualification", "OneD",
          "Declaration of unmodified opinion"),
]) + "</xbrli:xbrl>"


def test_integrated_filing_xbrl():
    r = nse.parse_results_xbrl(INTEGRATED, "2026-11-14", "consolidated", "u")
    q = next(p for p in r["periods"] if p["months"] == 3)
    assert q["revenue"] == 1e9 and q["pat"] == 1.1e8           # owners' 0.00 placeholder ignored
    assert q["gross_profit"] == 4e8
    assert q["ebit"] == 150e6 + 20e6 - 10e6 and q["ebitda"] == q["ebit"] + 30e6
    h = next(p for p in r["periods"] if p["months"] == 6)
    assert h["ocf"] == -5e7
    b = r["balance"][0]
    assert b["equity"] == 4e9 and b["debt"] == 1.5e8 and b["receivables"] == 7e8 and b["shares"] == 5e7
    assert r["events"][0]["type"] == "qualified_opinion"


def test_legacy_xbrl_uses_true_reporting_period():
    r = nse.parse_results_xbrl(LEGACY, "2025-01-28", "consolidated")
    got = {(p["start"], p["months"]): p["revenue"] for p in r["periods"]}
    assert got == {("2024-10-01", 3): 6e8, ("2024-04-01", 9): 1.7e9}
    assert r["events"] == []                                     # unmodified opinion is not a red flag


def test_filing_index_and_basis_choice():
    legacy = [{"toDate": "31-Dec-2024", "consolidated": "Consolidated", "broadCastDate": "28-Jan-2025 18:28:31",
               "xbrl": "https://x/a.xml", "seqNumber": "1"},
              {"toDate": "31-Dec-2024", "consolidated": "Non-Consolidated", "broadCastDate": "28-Jan-2025 18:20:00",
               "xbrl": "https://x/b.xml", "seqNumber": "2"}]
    integ = {"data": [{"qe_Date": "30-SEP-2026", "consolidated": "Consolidated", "broadcast_Date": "15-Nov-2026 00:09:08",
                       "xbrl": "https://x/c.xml", "seq_Id": "9", "type_Sub": "Original"},
                      {"qe_Date": "30-SEP-2026", "consolidated": "Standalone", "broadcast_Date": "15-Nov-2026 00:11:12",
                       "xbrl": "https://x/d.xml", "seq_Id": "10", "type_Sub": "Original"}]}
    idx = nse.filing_index(legacy, integ)
    assert idx[0]["end"] == "2026-09-30"
    pick = nse.choose_filings(idx, 16)
    assert {r["basis"] for r in pick} == {"consolidated"} and len(pick) == 2


def test_shareholding_xbrl():
    x = "<x>" + _ctx("MF", instant="2026-09-30", member="MutualFundsOrUTI") + \
        _ctx("FII", instant="2026-09-30", member="InstitutionsForeign") + \
        _ctx("P", instant="2026-09-30", member="ShareholdingOfPromoterAndPromoterGroup") + \
        '<in-bse-shp:ShareholdingAsAPercentageOfTotalNumberOfShares contextRef="MF">0.1039</in-bse-shp:ShareholdingAsAPercentageOfTotalNumberOfShares>' \
        '<in-bse-shp:ShareholdingAsAPercentageOfTotalNumberOfShares contextRef="FII">0.0607</in-bse-shp:ShareholdingAsAPercentageOfTotalNumberOfShares>' \
        '<in-bse-shp:ShareholdingAsAPercentageOfTotalNumberOfShares contextRef="P">0.5331</in-bse-shp:ShareholdingAsAPercentageOfTotalNumberOfShares>' \
        '<in-bse-shp:WhetherAnySharesHeldByPromotersAreEncumberedUnderPledged contextRef="MainI">false</in-bse-shp:WhetherAnySharesHeldByPromotersAreEncumberedUnderPledged></x>'
    d = nse.parse_shp_xbrl(x)
    assert d == {"mf": 10.39, "fii": 6.07, "dii": None, "pledged": False, "inst_pct": 16.46, "promoter_x": 53.31}


def _zip(name, text):
    b = io.BytesIO()
    with zipfile.ZipFile(b, "w") as z:
        z.writestr(name, text)
    return b.getvalue()


def test_bhavcopy_both_formats():
    new = ("TradDt,BizDt,Sgmt,Src,FinInstrmTp,FinInstrmId,ISIN,TckrSymb,SctySrs,ClsPric,PrvsClsgPric,TtlTrfVal\n"
           "2026-12-11,2026-12-11,CM,NSE,STK,1,INE1,ABC,EQ,101.5,100,25000000\n"
           "2026-12-11,2026-12-11,CM,NSE,STK,2,IN0,SGB,GB,9000,9000,1000\n")
    old = ("SYMBOL,SERIES,OPEN,HIGH,LOW,CLOSE,LAST,PREVCLOSE,TOTTRDQTY,TOTTRDVAL,TIMESTAMP,TOTALTRADES,ISIN,\n"
           "ABC,EQ,1,1,1,35.75,1,35.5,1,1282547.7,12-DEC-2016,1,INE1,\n")
    assert nse.parse_bhavcopy(_zip("a.csv", new)) == {"ABC": (101.5, 25000000.0, 100.0)}
    assert nse.parse_bhavcopy(_zip("b.csv", old)) == {"ABC": (35.75, 1282547.7, 35.5)}


def test_index_close_and_lists():
    t = "Index Name,Index Date,Closing Index Value\nNifty 50,11-12-2026,1\nNifty 500,11-12-2026,24227.25\n"
    assert nse.parse_index_close(t, "Nifty 500") == 24227.25
    eq = nse.parse_equity_list("SYMBOL,NAME OF COMPANY, SERIES, DATE OF LISTING, PAID UP VALUE, MARKET LOT, ISIN NUMBER, FACE VALUE\n"
                               "ABC,Abc Ltd,EQ,06-OCT-2008,5,1,INE1,5\n")
    assert eq[0]["symbol"] == "ABC" and eq[0]["listed"].year == 2008
    assert nse.parse_sector_list("Company Name,Industry,Symbol,Series,ISIN Code\nAbc,Capital Goods,ABC,EQ,X\n") == {"ABC": "Capital Goods"}
    s = nse.parse_surveillance({"longterm": {"data": [{"symbol": "AAA"}]}, "shortterm": {"data": [{"symbol": "BBB"}]}},
                               [{"symbol": "CCC"}])
    assert s == {"AAA", "BBB", "CCC"}


def test_announcements_to_events():
    rows = [
        {"an_dt": "01-Mar-2026 10:00:00", "dt": "1", "desc": "Resignation", "attchmntText": "Resignation of Statutory Auditor M/s X", "attchmntFile": "u1"},
        {"an_dt": "02-Mar-2026 10:00:00", "dt": "2", "desc": "Resignation", "attchmntText": "Resignation of Internal Auditor", "attchmntFile": "u2"},
        {"an_dt": "03-Mar-2026 10:00:00", "dt": "3", "desc": "Change in Auditors", "attchmntText": "", "attchmntFile": "u3"},
        {"an_dt": "04-Mar-2026 10:00:00", "dt": "4", "desc": "Preferential Issue", "attchmntText": "", "attchmntFile": "u4"},
        {"an_dt": "10-Mar-2026 10:00:00", "dt": "5", "desc": "Preferential Issue", "attchmntText": "", "attchmntFile": "u5"},
        {"an_dt": "05-Mar-2026 10:00:00", "dt": "6", "desc": "Updates", "attchmntText": "SEBI has passed an order imposing penalty", "attchmntFile": "u6"},
        {"an_dt": "06-Mar-2026 10:00:00", "dt": "7", "desc": "Investor Presentation", "attchmntText": "", "attchmntFile": "https://x/p.pdf"},
    ]
    ev, pres = nse.parse_announcements(rows)
    assert [e["type"] for e in ev] == ["auditor_resignation", "auditor_change", "equity_raise", "regulatory_action"]
    assert pres == [{"date": "2026-03-06", "url": "https://x/p.pdf"}]


def test_order_book_text():
    hit = nse.parse_order_book_text("Highlights: Order Book of ₹ 7,322 Cr as on 30 Sep; order inflows grew 32% YoY")
    assert hit["value"] == 7322 * 1e7 and hit["inflow_growth"] == 32
    assert nse.parse_order_book_text("no numbers here") is None


# -- SEC ----------------------------------------------------------------------------------------------------------------
def _f(start, end, val, filed, form="10-Q"):
    d = {"end": end, "val": val, "filed": filed, "form": form, "accn": "x"}
    if start:
        d["start"] = start
    return d


def test_companyfacts_parse_with_derived_q4_and_restatement():
    rev = [_f("2025-01-01", "2025-03-31", 100, "2025-05-01"), _f("2025-04-01", "2025-06-30", 110, "2025-08-01"),
           _f("2025-07-01", "2025-09-30", 120, "2025-11-01"), _f("2025-01-01", "2025-09-30", 330, "2025-11-01"),
           _f("2025-01-01", "2025-12-31", 460, "2026-02-20", "10-K"),
           _f("2025-01-01", "2025-03-31", 100, "2026-05-01"),          # identical comparative: dropped
           _f("2025-04-01", "2025-06-30", 105, "2026-08-01")]          # restated later: kept with its own date
    j = {"facts": {"us-gaap": {"Revenues": {"units": {"USD": rev}},
                               "StockholdersEquity": {"units": {"USD": [_f(None, "2025-12-31", 900, "2026-02-20", "10-K")]}}},
                   "dei": {"EntityCommonStockSharesOutstanding": {"units": {"shares": [_f(None, "2026-02-10", 1e8, "2026-02-20", "10-K")]}},
                           "AuditorFirmId": {"units": {"pure": [_f(None, "2024-12-31", 34, "2025-02-20", "10-K"),
                                                                _f(None, "2025-12-31", 42, "2026-02-20", "10-K")]}}}}}
    out = sec.parse_companyfacts(j)
    q4 = [p for p in out["periods"] if p["months"] == 3 and p["end"] == "2025-12-31"]
    assert len(q4) == 1 and q4[0]["revenue"] == 130 and q4[0]["filed"] == "2026-02-20" and q4[0]["basis"] == "derived"
    q2 = sorted((p["filed"], p["revenue"]) for p in out["periods"] if p["months"] == 3 and p["end"] == "2025-06-30")
    assert q2 == [("2025-08-01", 110), ("2026-08-01", 105)]
    q1 = [p for p in out["periods"] if p["months"] == 3 and p["end"] == "2025-03-31"]
    assert len(q1) == 1
    assert any(b.get("shares") == 1e8 for b in out["balance"]) and any(b.get("equity") == 900 for b in out["balance"])
    assert [a["firm"] for a in out["auditor_ids"]] == ["34", "42"]


def test_submissions_events_and_form4():
    sub = sec.parse_submissions({"cik": "123", "name": "X", "sic": "7372", "filings": {"recent": {
        "form": ["8-K", "8-K", "NT 10-Q", "424B5", "10-Q"], "filingDate": ["2026-01-05", "2026-02-05", "2026-03-01", "2026-04-01", "2026-05-01"],
        "reportDate": [""] * 5, "accessionNumber": ["0001-26-1"] * 5, "primaryDocument": ["a.htm"] * 5,
        "items": ["4.01,9.01", "4.02", "", "", ""]}}})
    ev = sec.events_from_submissions(sub, __import__("datetime").date(2025, 1, 1))
    assert [e["type"] for e in ev] == ["auditor_change", "restatement", "late_filing", "equity_raise"]
    x = ("<ownershipDocument><reportingOwner><reportingOwnerId><rptOwnerCik>99</rptOwnerCik></reportingOwnerId></reportingOwner>"
         "<nonDerivativeTransaction><transactionDate><value>2026-03-02</value></transactionDate><transactionCoding>"
         "<transactionCode>P</transactionCode></transactionCoding><transactionAmounts><transactionShares><value>1000</value>"
         "</transactionShares><transactionPricePerShare><value>20.5</value></transactionPricePerShare></transactionAmounts>"
         "<postTransactionAmounts><sharesOwnedFollowingTransaction><value>50000</value></sharesOwnedFollowingTransaction>"
         "</postTransactionAmounts></nonDerivativeTransaction></ownershipDocument>")
    p = sec.parse_form4(x)
    assert p == {"date": "2026-03-02", "buy_value": 20500.0, "sell_value": 0.0, "owner": "99", "held_after": 50000.0}
    assert sec.form4_doc("xslF345X05/f4.xml") == "f4.xml"
    assert sec.going_concern_in("<p>there is substantial doubt about the Company’s ability to continue as a going concern</p>")
    assert not sec.going_concern_in("Failure could raise questions in the market")
    assert sec.sector_for_sic(7372, {"us_sic_sectors": [[7370, 7379, "Software & IT Services"]]}) == "Software & IT Services"


def test_massive_grouped_parse_synthetic():
    j = {"status": "OK", "resultsCount": 3, "results": [{"T": "AAA", "c": 10.0, "v": 1000, "vw": 9.9},
                                                       {"T": "BBB", "c": 5.0, "v": 10},
                                                       {"T": "SPY", "c": 600.0, "v": 5, "vw": 600}]}
    out = massive.parse_grouped(j, {"AAA", "SPY"})
    assert out == {"AAA": (10.0, 9900.0), "SPY": (600.0, 3000.0)}
    assert json.dumps(out)  # serialisable


def test_integrated_filing_url_asks_for_all_rows():
    """NSE returns 20 rows by default; a company with more filings would silently lose its oldest quarters."""
    from growth.config import load_config
    assert "size=100" in load_config(with_approved=False)["sources"]["nse"]["results_integrated"]
