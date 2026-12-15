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
    q = [r for r in pit.view({"periods": rows}, None)["periods"] if r["months"] == 3 and r["end"] == "2026-09-30"]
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


# -- PDF reading for announcements without text -------------------------------------------------------------------
PR_ROWS = [
    _ann("12-Dec-2025 09:00:00", "Press Release", "XYZ has informed the Exchange regarding a press release dated Dec 12",
         "https://x/pr1.pdf"),
    _ann("01-Nov-2025 09:00:00", "Press Release", "", "https://x/pr2.pdf"),
    _ann("05-Nov-2025 09:00:00", "Press Release", "Full text of a long release " * 20, "https://x/long.pdf"),
    _ann("05-Nov-2025 09:00:00", "ESOP/ESOS/ESPS", "", "https://x/esop.pdf"),
    _ann("01-Jan-2023 09:00:00", "Press Release", "", "https://x/old.pdf"),
]


def test_unread_pdf_announcements_picks_textless_ones_in_window_newest_first():
    got = nse.unread_pdf_announcements(PR_ROWS, "2025-01-01", "2026-03-15", {"https://x/pr2.pdf"})
    assert [r["url"] for r in got] == ["https://x/pr1.pdf"]
    got = nse.unread_pdf_announcements(PR_ROWS, "2025-01-01", "2026-03-15", set())
    assert [r["url"] for r in got] == ["https://x/pr1.pdf", "https://x/pr2.pdf"]


def test_classify_pdf_text():
    k, snip = nse.classify_pdf_text("XYZ Ltd today announced it has completed the acquisition of\nABC Inc, a US firm")
    assert k == "acquisition" and "acquisition of ABC Inc" in snip
    assert nse.classify_pdf_text("Bagged an order worth Rs 300 crore")[0] == "order_win"
    assert nse.classify_pdf_text("Disclosure under SEBI (Substantial Acquisition of Shares and Takeovers)")[0] is None
    assert nse.classify_pdf_text("Quarterly results: revenue up 20%")[0] is None
    for noise in ("accelerate revenue generation through acquisition, retention, and wallet share expansion",
                  "helps hotels navigate rising acquisition costs", "Vice President - Talent Acquisition",
                  "help organizations increase revenue, acquire guests intelligently",
                  "drive multi-channel customer acquisition"):
        assert nse.classify_pdf_text(noise)[0] is None, noise
    for deal in ("On 06 November, 2025, the Company has completed the acquisition of 100% equity shares of Sojern Inc.",
                 "Sojern, RateGain's recently acquired AI-powered marketing platform",
                 "the Board approved the scheme of amalgamation of ABC with the Company"):
        assert nse.classify_pdf_text(deal)[0] == "acquisition", deal
    assert nse.classify_pdf_text("the Board has approved the scheme for the merger of its wholly owned subsidiaries, "
                                 "Gee Pee Aerospace and Defence")[0] == "internal_merger"


def test_internal_merger_with_orders_is_unclear_not_blocked_as_acquisition():
    st = _step([_ev("2025-11-05", "internal_merger", "merger of wholly owned subsidiaries"),
                _ev("2025-12-18", "order_win", "order valued at Rs 310 crore")])
    assert st["status"] == "unclear" and st["n_internal"] == 1 and len(st["evidence"]) == 2
    ok, why = _qual(st)
    assert not ok and "merger of own subsidiaries" in why[0] and "1 order win" in why[0]


def test_enrichment_reads_pdfs_only_for_a_jump_and_only_once(monkeypatch):
    from growth import pipeline
    cfg = load_config(with_approved=False)
    rows = [_p(s, e, 3, r, "consolidated", src=f"{e}.xml") for (s, e), r in zip(Q, [100, 105, 230, 240])]
    facts = {"symbol": "JUMPCO", "periods": rows, "events": []}
    read = []

    def fake_pdf(f, cfg_, url, max_pages=5):
        read.append(url)
        return ("acquisition", "completed the acquisition of ABC Inc") if url.endswith("pr1.pdf") else (None, "")
    monkeypatch.setattr(nse, "announcement_pdf", fake_pdf)
    rows_ann = [_ann("20-Jun-2026 09:00:00", "Press Release", "", "https://x/pr1.pdf"),
                _ann("02-May-2026 09:00:00", "Press Release", "", "https://x/pr2.pdf")]
    pipeline._read_jump_pdfs(None, cfg, facts, rows_ann, date(2026, 12, 15), pipeline.Budget(3600, 10000))
    assert sorted(read) == ["https://x/pr1.pdf", "https://x/pr2.pdf"]
    (e,) = facts["events"]
    assert e["type"] == "acquisition" and e["from_pdf"] and e["date"] == "2026-06-20" and "[PDF, Press Release]" in e["text"]
    pipeline._read_jump_pdfs(None, cfg, facts, rows_ann, date(2026, 12, 15), pipeline.Budget(3600, 10000))
    assert len(read) == 2  # each PDF read once
    flat = {"symbol": "FLAT", "periods": [_p(s, e, 3, 100, src=f"{e}.xml") for s, e in Q], "events": []}
    pipeline._read_jump_pdfs(None, cfg, flat, rows_ann, date(2026, 12, 15), pipeline.Budget(3600, 10000))
    assert len(read) == 2 and "pdf_read" not in flat  # no jump: no PDFs


# -- /growth verify | unverify -----------------------------------------------------------------------------------
def test_verify_and_unverify_write_the_bot_manual_file_and_reach_scoring():
    from growth import commands, pipeline
    store.save_result("IN", "NETWEB", {"symbol": "NETWEB", "step": {"status": "orders", "jump": 165.0,
                                                                    "quarter": "2025-12-31"}})
    r = commands.handle("/growth verify NETWEB AI server orders, checked Q3 PDF", date(2026, 12, 16), from_owner=True)[0]
    assert "Saved" in r and "+165%" in r and "next scan" in r
    man = pipeline.load_manual()
    assert man["IN:NETWEB"]["step_verified"] == {"as_of": "2026-12-16", "note": "AI server orders, checked Q3 PDF"}
    assert rules_ok(man["IN:NETWEB"], "2026-12-16") and not rules_ok(man["IN:NETWEB"], "2026-12-15")
    r = commands.handle("/growth unverify NETWEB", date(2026, 12, 17), from_owner=True)[0]
    assert "Removed" in r and "step_verified" not in (pipeline.load_manual().get("IN:NETWEB") or {})
    assert "no OK set" in commands.handle("/growth unverify NETWEB", date(2026, 12, 17), from_owner=True)[0]


def rules_ok(entry, as_of):
    from growth import rules
    return rules._manual_ok(entry.get("step_verified"), as_of)


def test_verify_refused_outside_private_chat_and_usage():
    from growth import commands, pipeline
    assert "private chat" in commands.handle("/growth verify NETWEB ok", date(2026, 12, 16))[0]
    assert not pipeline.bot_manual_file().is_file()
    assert "Usage" in commands.handle("/growth verify NETWEB", date(2026, 12, 16), from_owner=True)[0]


def test_verify_on_acquisition_warns_it_stays_blocked():
    from growth import commands
    store.save_result("IN", "RATEGAIN", {"symbol": "RATEGAIN", "step": {"status": "acquisition", "jump": 83.0,
                                                                        "quarter": "2025-12-31"}})
    r = commands.handle("/growth verify RATEGAIN looks organic", date(2026, 12, 16), from_owner=True)[0]
    assert "stays blocked" in r


def test_bot_passes_owner_flag():
    import inspect
    import bot_commands
    assert "from_owner=True" in inspect.getsource(bot_commands.growth_reply)
