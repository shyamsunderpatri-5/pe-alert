"""Data fixes found on real companies (synthetic numbers): quarter = half-year copy (MTAR), standalone ->
consolidated switch (E2E), one-quarter step change (RateGain / Netweb), legacy files with undefined contexts,
forward returns past the end of price data (backtest)."""

from datetime import date

from growth import backtest, pit, scoring, store
from growth.config import load_config
from growth.sources import nse
from growth_factory import write_prices
from test_growth_sources import _fact

Q = [("2025-10-01", "2025-12-31"), ("2026-01-01", "2026-03-31"), ("2026-04-01", "2026-06-30"),
     ("2026-07-01", "2026-09-30")]


def _p(start, end, months, rev, basis="standalone", filed=None, src="a.xml", pat=None):
    return {"start": start, "end": end, "months": months, "revenue": rev, "pat": pat, "basis": basis,
            "filed": filed or end, "src": src}


def test_quarter_equal_to_half_year_in_same_filing_is_rebuilt_from_cumulative():
    rows = [_p("2026-04-01", "2026-06-30", 3, 360, filed="2026-07-29", src="q1.xml"),
            # revised Sep filing: the H1 figure (767) copied into the quarter context too
            _p("2026-07-01", "2026-09-30", 3, 767, filed="2026-12-12", src="rev.xml"),
            _p("2026-04-01", "2026-09-30", 6, 767, filed="2026-12-12", src="rev.xml")]
    q = {r["end"]: r for r in pit.view({"periods": rows}, date(2026, 12, 15))["periods"] if r["months"] == 3}
    assert q["2026-09-30"]["revenue"] == 767 - 360
    assert q["2026-09-30"]["derived"] and q["2026-09-30"]["filed"] == "2026-12-12"


def test_genuine_quarter_equal_to_other_filing_value_is_kept():
    rows = [_p("2026-07-01", "2026-09-30", 3, 500, src="a.xml"), _p("2026-04-01", "2026-09-30", 6, 500, src="b.xml")]
    q = [r for r in pit.view({"periods": rows}, None)["periods"] if r["months"] == 3]
    assert q[0]["revenue"] == 500 and not q[0].get("derived")


def test_basis_switch_uses_one_basis_for_growth():
    # standalone history; consolidated only from the latest 2 quarters (first subsidiary): growth stays standalone
    rows = [_p(s, e, 3, 50 + 10 * i, "standalone") for i, (s, e) in enumerate(Q)]
    rows += [_p(s, e, 3, 300 + i, "consolidated") for i, (s, e) in enumerate(Q[2:])]
    v = pit.view({"periods": rows}, None)
    q = [r for r in v["periods"] if r["months"] == 3]
    assert {r["basis"] for r in q} == {"standalone"} and [r["revenue"] for r in q] == [50, 60, 70, 80]


def test_full_consolidated_history_preferred():
    rows = [_p(s, e, 3, 50, "standalone") for s, e in Q] + [_p(s, e, 3, 90, "consolidated") for s, e in Q]
    q = [r for r in pit.view({"periods": rows}, None)["periods"] if r["months"] == 3]
    assert {r["basis"] for r in q} == {"consolidated"} and len(q) == 4


def test_choose_filings_keeps_both_bases_after_a_switch():
    idx = [{"end": e, "basis": "standalone", "id": f"S{e}", "filed": e} for _, e in Q]
    idx += [{"end": e, "basis": "consolidated", "id": f"C{e}", "filed": e} for _, e in Q[2:]]
    idx.sort(key=lambda r: r["end"], reverse=True)
    ids = {r["id"] for r in nse.choose_filings(idx, 36)}
    assert {f"S{e}" for _, e in Q} <= ids  # standalone history not dropped


def _ann(dt, desc, text="", url="https://x/a.pdf"):
    return {"an_dt": dt, "dt": dt, "desc": desc, "attchmntText": text, "attchmntFile": url}


ANN = [
    _ann("10-Nov-2025 18:00:00", "Acquisition", "Company has signed a share purchase agreement to acquire 100% of XYZ Inc"),
    _ann("03-Sep-2025 10:00:00", "Bagging/Receiving of orders/contracts", "Company received an order worth Rs 400 crore"),
    _ann("30-Jun-2026 10:00:00", "Disclosure under SEBI Takeover Regulations",
         "Promoter submitted disclosure under Regulation 31(4) of SEBI (Substantial Acquisition of Shares and Takeovers)"),
    _ann("17-Jun-2026 10:00:00", "General Updates", "Incorporation of wholly owned subsidiary in India"),
]


def test_announcements_classified_as_acquisition_or_order_not_sast_or_new_subsidiary():
    ev, _ = nse.parse_announcements(ANN)
    assert sorted((e["type"], e["date"]) for e in ev) == [("acquisition", "2025-11-10"), ("order_win", "2025-09-03")]
    assert "share purchase agreement" in next(e for e in ev if e["type"] == "acquisition")["text"]


def _step(events, checked=True, jump=85.0, q="2025-12-31", as_of=date(2026, 3, 31)):
    cfg = load_config(with_approved=False)
    from growth import rules
    return rules.step_check({"step_jump": jump, "step_quarter": q}, {"events": events}, as_of, cfg, checked)


def _qual(step, verified=False):
    cfg = load_config(with_approved=False)
    cats = {c: {"sufficient": True, "score": 95, "n_data": 5, "n_applicable": 5} for c in ("growth", "demand", "quality")}
    a = {"categories": cats, "overall": 92, "hard_failed": [], "red_flags": [], "confidence": "High",
         "metrics": {}, "step": step, "step_verified": verified}
    return scoring.qualify(a, cfg)


def test_acquisition_found_blocks_and_says_so():
    ev, _ = nse.parse_announcements(ANN)
    st = _step(ev)
    assert st["status"] == "acquisition" and st["evidence"][0]["date"] == "2025-11-10"
    ok, why = _qual(st)
    assert not ok and "acquisition/merger announced 2025-11-10" in why[0] and "blocked" in why[0]


def test_only_order_wins_is_likely_organic_needs_ok():
    ev, _ = nse.parse_announcements(ANN[1:])
    st = _step(ev)
    assert st["status"] == "orders" and st["n_orders"] == 1
    ok, why = _qual(st)
    assert not ok and "likely organic" in why[0] and "needs your OK" in why[0]
    assert _qual(st, verified=True)[0]


def test_nothing_found_or_not_checked_is_unclear():
    ok, why = _qual(_step([]))
    assert not ok and "UNCLEAR" in why[0] and "no acquisition or order-win" in why[0]
    assert "not checked yet" in _qual(_step([], checked=False))[1][0]


def test_events_outside_window_or_after_as_of_ignored():
    ev, _ = nse.parse_announcements(ANN)
    assert _step(ev, q="2025-06-30", as_of=date(2025, 9, 30))["status"] == "orders"   # acquisition is after as_of
    assert _step(ev, q="2027-12-31", as_of=date(2028, 3, 31))["status"] == "unclear"  # both too old


def test_small_jump_has_no_check():
    assert _step([], jump=30.0) is None and _qual(None)[0]


def _jumping_company(events):
    """A strong company whose latest quarter's revenue doubles; announcements checked."""
    from test_growth_scoring import strong
    f, manual = strong()
    q = [p for p in f["periods"] if p["months"] == 3]
    q[-1]["revenue"] *= 2.0
    f["events"] = events
    f["events_checked"] = "2026-12-01"
    return f, manual, q[-1]["end"]


def _run(events, verified_as_of=None):
    from test_growth_scoring import analyse
    f, manual, qend = _jumping_company(events)
    if verified_as_of:
        manual[f"IN:{f['symbol']}"]["step_verified"] = {"as_of": verified_as_of, "note": "organic"}
    return analyse(f, manual=manual), qend


def _ev(d, kind, text):
    return {"date": d, "filed": d, "type": kind, "text": text, "url": "https://x/a.pdf"}


def test_end_to_end_orders_only_then_user_ok_allows_alert():
    a, qend = _run([_ev("2026-08-20", "order_win", "Order worth Rs 900 crore from a PSU")])
    assert a["step"]["status"] == "orders" and any("likely organic" in w for w in a["not_qualified_because"])
    a2, _ = _run([_ev("2026-08-20", "order_win", "Order worth Rs 900 crore from a PSU")], verified_as_of="2026-11-01")
    assert a2["step_verified"] and not any("step change" in w for w in a2["not_qualified_because"])


def test_end_to_end_acquisition_stays_blocked_even_with_user_ok():
    a, _ = _run([_ev("2026-07-15", "acquisition", "Share purchase agreement to acquire 100% of ABC Ltd")],
                verified_as_of="2026-11-01")
    assert a["step"]["status"] == "acquisition" and not a["step_verified"] and not a["qualified"]
    assert any("acquisition/merger announced 2026-07-15" in w for w in a["not_qualified_because"])


def test_growth_symbol_report_shows_evidence():
    from growth import messages
    a, qend = _run([_ev("2026-08-20", "order_win", "Order worth Rs 900 crore from a PSU"),
                    _ev("2026-05-02", "order_win", "Letter of award for metro project")])
    r = messages.full_report(a, load_config(with_approved=False))
    assert "<b>Revenue jump check</b>" in r and "likely organic (order wins, no acquisition)" in r
    assert "2026-08-20 order: Order worth Rs 900 crore" in r and "2026-05-02 order: Letter of award" in r
    assert r.index("2026-08-20") < r.index("2026-05-02")  # newest first
    a2, _ = _run([])
    r2 = messages.full_report(a2, load_config(with_approved=False))
    assert "❓ unclear" in r2 and "Check the results PDF" in r2


def test_step_verified_counts_only_from_its_date(monkeypatch):
    from growth import rules
    assert rules._manual_ok({"as_of": "2026-12-15"}, "2026-12-15")
    assert not rules._manual_ok({"as_of": "2026-12-15"}, "2026-06-30")


LEGACY_NO_CONTEXTS = "<xbrli:xbrl>" + "".join([  # old NSE files: OneD / OneI referenced, never defined
    _fact("in-bse-fin", "DateOfStartOfReportingPeriod", "OneD", "2020-04-01"),
    _fact("in-bse-fin", "DateOfEndOfReportingPeriod", "OneD", "2020-06-30"),
    _fact("in-bse-fin", "RevenueFromOperations", "OneD", "3771200000"),
    _fact("in-bse-fin", "ProfitLossForPeriod", "OneD", "444900000"),
    _fact("in-bse-fin", "PaidUpValueOfEquityShareCapital", "OneD", "305900000"),
    _fact("in-bse-fin", "FaceValueOfEquityShareCapital", "OneD", "2"),
    _fact("in-bse-fin", "RevenueFromOperations", "SomethingElse", "1"),
]) + "</xbrli:xbrl>"


def test_legacy_file_with_undefined_standard_contexts_parses():
    r = nse.parse_results_xbrl(LEGACY_NO_CONTEXTS, "2020-08-14", "consolidated", "x.xml")
    (p,) = r["periods"]
    assert (p["start"], p["end"], p["months"], p["revenue"], p["pat"]) == \
        ("2020-04-01", "2020-06-30", 3, 3771200000, 444900000)
    assert r["balance"][0]["shares"] == 305900000 / 2


def test_forward_return_past_end_of_data_is_pending_not_delisted():
    write_prices("IN", "AAA", days=500, end=date(2026, 12, 14))
    assert backtest._fwd("IN", "AAA", date(2026, 3, 31), 1) is None  # horizon after our last price: no result yet
    r = backtest._fwd("IN", "AAA", date(2025, 9, 30), 1)
    assert r is not None and not r.get("ended_early")


def test_forward_return_when_stock_stopped_trading_uses_last_price():
    write_prices("IN", "IDX", days=800, end=date(2026, 12, 14))  # index runs to the end
    write_prices("IN", "DEAD", days=300, end=date(2025, 12, 1))   # stock stops a year earlier
    r = backtest._fwd("IN", "DEAD", date(2025, 6, 30), 1)
    assert r is not None and r.get("ended_early")
