"""Scoring, coverage gate, alert condition, point-in-time (no future data), backtest, alert de-duplication."""

from datetime import date, timedelta

import pytest

from growth import backtest, context, growth_job, pipeline, pit, scoring, store
from growth.config import load_config
from growth_factory import AS_OF, company, ctx_for, write_prices

CFG = load_config(with_approved=False)
ON = {**CFG, "alert": {**CFG["alert"], "enabled": True}}  # alert-flow tests: alerts switched on


def _info(f, checked=True):
    i = pipeline.company_info("IN", f, CFG)
    i["events_checked"] = checked
    return i


def analyse(f, as_of=AS_OF, ctx=None, manual=None):
    store.save_facts("IN", f["symbol"], f)
    v, m = pipeline.metrics_for("IN", f, as_of, manual or {}, CFG)
    return scoring.analyze(v, [], [], _info(f, bool(f.get("events_checked"))), ctx or ctx_for(), CFG, as_of, m=m)


def strong(**kw):
    write_prices("IN", kw.get("symbol", "GROWCO"))
    f = company(**kw)
    rev = sum(p["revenue"] for p in f["periods"] if p["months"] == 3)  # generous order book
    manual = {f"IN:{f['symbol']}": {"order_book": {"value": rev, "inflow_growth": 30, "as_of": "2026-11-01"},
                                    "tam": {"value": 1e14, "as_of": "2026-01-01"}}}
    return f, manual


# -- category scores / coverage gate ---------------------------------------------------------------------------------
def test_category_score_ignores_na_and_skip():
    res = [{"id": "r1", "status": "PASS", "frac": 1.0}, {"id": "r2", "status": "FAIL", "frac": 0.0},
           {"id": "r3", "status": "NA", "frac": None}, {"id": "r4", "status": "WARN", "frac": 0.5},
           {"id": "r5", "status": "SKIP", "frac": None}]
    for r in res:
        r["cat"] = "growth"
    c = scoring.category_scores(res, CFG)["growth"]
    # points r1 30 + r4 15*0.5 out of r1 30 + r2 25 + r4 15 = 37.5/70
    assert c["score"] == round(37.5 / 70 * 100)
    assert c["n_data"] == 3 and c["n_applicable"] == 4 and c["coverage"] == 0.75 and c["sufficient"]


def test_insufficient_demand_data_blocks_alert():
    f, manual = strong()
    a_ok = analyse(f, manual=manual)
    assert a_ok["qualified"], a_ok["not_qualified_because"]
    # no sector -> r6, r7, r9 N/A; no manual -> r8, r10 N/A: demand coverage 0% -> cannot alert
    f2 = dict(f, sector=None)
    a = analyse(f2)
    assert not a["categories"]["demand"]["sufficient"]
    assert not a["qualified"]
    assert any("insufficient data: Demand" in w for w in a["not_qualified_because"])


def test_strong_company_meets_alert_condition():
    f, manual = strong()
    a = analyse(f, manual=manual)
    c = a["categories"]
    assert a["overall"] >= 80 and c["growth"]["score"] >= 85 and c["demand"]["score"] >= 75 and c["quality"]["score"] >= 70
    assert a["confidence"] in ("High", "Medium") and not a["hard_failed"] and a["red_flags"] == []
    assert a["qualified"]


def test_red_flag_or_hard_filter_blocks_alert():
    f, manual = strong(events=[{"date": "2026-08-01", "filed": "2026-08-01", "type": "auditor_change", "text": "x"}])
    assert not analyse(f, manual=manual)["qualified"]
    f, manual = strong(pledged=True)
    a = analyse(f, manual=manual)
    assert not a["qualified"] and any("pledged" in x for x in a["hard_failed"])


def test_unchecked_red_flags_block_alert():
    f, manual = strong()
    f["events_checked"] = None
    a = analyse(f, manual=manual)
    assert a["red_flags"] is None and not a["qualified"]
    assert "red flags not checked" in a["not_qualified_because"]


def test_weak_growth_does_not_alert():
    f, manual = strong(q_growth=0.02)
    a = analyse(f, manual=manual)
    assert a["categories"]["growth"]["score"] < 85 and not a["qualified"]


# -- point in time: no future data -----------------------------------------------------------------------------------
def test_pit_view_drops_future_filings_and_uses_latest_revision():
    f = company()
    past = date(2025, 6, 30)
    v = pit.view(f, past)
    assert all(p["filed"] <= past.isoformat() for p in v["periods"])
    assert max(p["end"] for p in v["periods"]) < "2025-06-30"
    q = next(p for p in f["periods"] if p["months"] == 3 and p["end"] == "2024-12-31")
    restated = dict(q, revenue=q["revenue"] * 0.5, filed="2025-09-01")
    f["periods"].append(restated)
    assert next(p for p in pit.view(f, date(2025, 8, 1))["periods"]
                if p["end"] == "2024-12-31" and p["months"] == 3)["revenue"] == q["revenue"]
    assert next(p for p in pit.view(f, date(2025, 10, 1))["periods"]
                if p["end"] == "2024-12-31" and p["months"] == 3)["revenue"] == restated["revenue"]


def test_future_data_cannot_change_a_past_score():
    """Score a company at a past date; then add a restatement, a later quarter, a red flag and future prices — all
    filed after that date. The past score must not move."""
    write_prices("IN", "GROWCO", days=900)
    f = company()
    past = date(2025, 11, 30)
    a1 = analyse(f, as_of=past)
    q = next(p for p in f["periods"] if p["months"] == 3 and p["end"] == "2025-09-30")
    f["periods"].append(dict(q, revenue=q["revenue"] * 0.1, filed="2026-02-01"))           # restated later
    f["periods"].append(dict(q, start="2026-10-01", end="2026-12-31", filed="2027-02-10"))  # future quarter
    f["events"].append({"date": "2026-03-01", "filed": "2026-03-01", "type": "auditor_resignation", "text": "x"})
    f["balance"].append({"date": "2026-12-31", "filed": "2027-02-10", "equity": 1.0, "debt": 1e12, "shares": 1e12})
    with open(store.price_file("IN", "GROWCO"), "a", encoding="utf-8") as fh:
        fh.write("2026-12-20,0.0100,1\n")
    a2 = analyse(f, as_of=past)
    assert a1["overall"] == a2["overall"]
    assert a1["metrics"]["revenue_ttm"] == a2["metrics"]["revenue_ttm"]
    assert a1["metrics"]["price"] == a2["metrics"]["price"]
    assert a1["hard_failed"] == a2["hard_failed"]


def test_manual_inputs_are_point_in_time():
    f, manual = strong()
    manual["IN:GROWCO"]["order_book"]["as_of"] = "2026-12-01"
    a_before = analyse(f, as_of=date(2026, 11, 30), manual=manual)
    assert next(r for r in a_before["rules"] if r["id"] == "r8")["status"] == "NA"


def test_backtest_uses_only_past_data_and_measures_forward_returns(monkeypatch):
    # prices from 2023 onward; one company; as-of dates must have their 1-yr forward window inside the data
    write_prices("IN", "GROWCO", days=1300)
    f = company()
    store.save_facts("IN", "GROWCO", f)
    cfg = load_config(with_approved=False)
    cfg["backtest"].update(start_year_in=2025, horizons_in=[1])
    seen = []
    real = pipeline.metrics_for

    def spy(mkt, facts, as_of, manual, cfg_, backtest=False):
        v, m = real(mkt, facts, as_of, manual, cfg_, backtest)
        seen.append((as_of, v["data_date"], m["price_date"]))
        return v, m
    monkeypatch.setattr(pipeline, "metrics_for", spy)
    rows = backtest.run(cfg, "IN", AS_OF)
    assert seen and all((dd is None or dd <= d.isoformat()) and (pd is None or pd <= d.isoformat())
                        for d, dd, pd in seen)
    assert rows and all(r["fwd"]["h1"] is None or "excess" in r["fwd"]["h1"] for r in rows)
    s = backtest.summarize(rows, cfg, "IN")
    assert s["n_rows"] == len(rows)
    prop = backtest.propose(rows, cfg, "IN")
    assert set(prop["weights"]) == set(cfg["categories"])


def test_backtest_proposal_is_not_applied_until_approved():
    store.save_json("proposal.json", {"proposed_at": "2026-12-01T00:00", "overrides": {"alert": {"overall_min": 85}}})
    assert load_config()["alert"]["overall_min"] == 80
    assert backtest.approve()["overrides"]["alert"]["overall_min"] == 85
    assert load_config()["alert"]["overall_min"] == 85


def test_context_sector_median_from_universe_only():
    rows = [context.row(f"IN:S{i}", "Capital Goods", {"cagr3": g, "gm": 30}, True) for i, g in enumerate([10, 20, 30])]
    rows.append(context.row("IN:OUT", "Capital Goods", {"cagr3": 500}, False))
    ctx = context.build(rows)
    assert ctx["sector_growth"]["Capital Goods"] == {"median": 20, "n": 3}


# -- alerts: once; again only after dropping out and re-qualifying ----------------------------------------------------
def _a(key="IN:GROWCO", q=True, overall=88):
    f, manual = strong()
    a = analyse(f, manual=manual)
    a.update(key=key, qualified=q, overall=overall)
    return a


def test_alert_once_then_again_only_after_dropout(monkeypatch):
    sent = []
    monkeypatch.setattr(growth_job, "send", lambda text, aid, dry: sent.append(aid) or True)
    st = store.alert_state()
    st["first_report_sent"] = "2026-12-01T05:00"
    store.save_alert_state(st)
    a = _a()
    growth_job.process_alerts([a], ON, True, False)
    growth_job.process_alerts([a], ON, True, False)
    assert len(sent) == 1                                  # no duplicate
    growth_job.process_alerts([dict(a, qualified=False, not_qualified_because=["x"])], ON, True, False)
    assert len(sent) == 1                                  # dropping out is silent
    growth_job.process_alerts([a], ON, True, False)
    assert len(sent) == 2                                  # re-qualified -> one new alert
    assert len(store.read_jsonl("alerts_log.jsonl")) == 2  # both tracked


def test_first_report_once_and_marks_qualifiers(monkeypatch):
    sent = []
    monkeypatch.setattr(growth_job, "send", lambda text, aid, dry: sent.append((aid, text)) or True)
    a = _a()
    growth_job.process_alerts([a], ON, False, False)
    assert sent == []                                      # initial scan not finished: nothing
    growth_job.process_alerts([a], ON, True, False)
    assert [s[0] for s in sent] == ["first_report"]
    growth_job.process_alerts([a], ON, True, False)
    assert len(sent) == 1                                  # no individual alert for a company in the report


def test_dry_run_changes_no_state(monkeypatch):
    monkeypatch.setattr(growth_job, "send", lambda text, aid, dry: True)
    growth_job.process_alerts([_a()], ON, True, True)
    assert store.alert_state()["first_report_sent"] is None


def test_failure_alert_at_most_once_a_day(monkeypatch):
    sent = []
    monkeypatch.setattr(growth_job, "send", lambda text, aid, dry: sent.append(aid) or True)
    growth_job.fail_alert("boom", False)
    growth_job.fail_alert("boom again", False)
    assert len(sent) == 1 and sent[0].startswith("failed:")


# -- shared channel: 🚀 buy alerts only (same text); first report and FAILED stay private -------------------------
@pytest.fixture
def channel(monkeypatch):
    import share
    share.connect(-1001, "Gold & PE Daily")
    posts = []
    monkeypatch.setattr(share, "post", lambda text, parse_mode=None: posts.append((text, parse_mode)) or True)
    return posts


def test_buy_alert_goes_to_shared_channel_in_same_format(monkeypatch, channel):
    sent = []
    monkeypatch.setattr(growth_job, "send", lambda text, aid, dry: sent.append(text) or True)
    st = store.alert_state()
    st["first_report_sent"] = "2026-12-01T05:00"
    store.save_alert_state(st)
    growth_job.process_alerts([_a()], ON, True, False)
    assert len(sent) == 1 and channel == [(sent[0], "HTML")]
    assert "HIGH-GROWTH BUY CANDIDATE" in channel[0][0] and "Not investment advice" in channel[0][0]
    growth_job.process_alerts([_a()], ON, True, False)
    assert len(channel) == 1                                # never twice


def test_first_report_and_failures_stay_private(monkeypatch, channel):
    monkeypatch.setattr(growth_job, "send", lambda text, aid, dry: True)
    growth_job.process_alerts([_a()], ON, True, False)    # first report
    growth_job.fail_alert("boom", False)
    assert channel == []


def test_alerts_off_by_default_send_nothing(monkeypatch):
    assert CFG["alert"]["enabled"] is False
    sent = []
    monkeypatch.setattr(growth_job, "send", lambda *a, **k: sent.append(a) or True)
    a = {"key": "IN:X", "market": "IN", "symbol": "X", "qualified": True, "overall": 90}
    assert growth_job.process_alerts([a], CFG, True, False) == [] and sent == []
    assert not store.alert_state().get("first_report_sent")
