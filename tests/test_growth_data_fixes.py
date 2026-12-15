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


def _a(step, verified=False):
    cfg = load_config(with_approved=False)
    cats = {c: {"sufficient": True, "score": 95, "n_data": 5, "n_applicable": 5} for c in ("growth", "demand", "quality")}
    a = {"categories": cats, "overall": 92, "hard_failed": [], "red_flags": [], "confidence": "High",
         "metrics": {"step_jump": step, "step_quarter": "2025-12-31"}, "step_verified": verified}
    return scoring.qualify(a, cfg)


def test_step_change_blocks_alert_until_confirmed():
    ok, why = _a(85.0)
    assert not ok and "step change +85%" in why[0] and "step_verified" in why[0]
    assert _a(85.0, verified=True)[0]
    assert _a(30.0)[0]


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
