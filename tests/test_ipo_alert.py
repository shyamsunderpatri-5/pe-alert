"""Backtest/calibration (proposal only), schedule + holidays + dedupe, dry run, state, /ipo commands."""

import json
from datetime import date, datetime
from types import SimpleNamespace

import pytest
from ipo_factory import BRLM_STATS, GOOD_CTX, cfg, healthy

from ipo import backtest, collect, commands, ipo_alert, scoring
from ipo import state as st
from ipo.config import IST, data_path, load_config


def _rows(n, qib, gmp_pct, gain):
    return [{"name": f"X{i}", "symbol": f"X{i}", "listing_date": "2025-06-01", "issue_price": 100.0, "last_gmp": gmp_pct,
             "gmp_pct": gmp_pct, "gmp_close_pct": gmp_pct, "listing_open": 100 + gain, "listing_gain": gain, "qib": qib, "nii": qib / 2,
             "retail": 5.0, "total": qib / 2, "brlms": ["Kotak Mahindra Capital Company Limited"]} for i in range(n)]


# Backtest / calibration ---------------------------------------------------------------
def test_calibration_writes_a_proposal_but_never_applies_it():
    c = cfg()
    rows = _rows(25, 80, 30, 20.0) + _rows(10, 1, 2, -8.0)
    cal = backtest.calibrate(rows, c, date(2026, 12, 14))
    assert cal["n"] == 35
    assert cal["buckets"]["qib"]["≥50"]["hit_rate"] == 100.0
    assert "0–2" not in cal["buckets"]["qib"]                 # n=10 < 20: not usable
    assert cal["all_buckets"]["qib"]["0–2"] == {**cal["all_buckets"]["qib"]["0–2"], "used": False, "n": 10, "worst": -8.0}
    assert cal["haircut"]["n"] == 25 and cal["haircut"]["base"] == pytest.approx(1 - 20 / 30, abs=1e-3)
    assert data_path("calibration", "proposed_calibration.json").is_file()
    assert data_path("calibration", "report_2026-12-14.md").is_file()
    assert not data_path("approved_calibration.json").is_file()
    assert load_config()["_calibration"] is None              # still defaults


def test_approve_applies_the_proposal():
    c = cfg()
    backtest.calibrate(_rows(25, 80, 30, 20.0) + _rows(25, 1, 2, -8.0), c, date(2026, 12, 14))
    backtest.approve()
    loaded = load_config()
    assert loaded["_calibration"]["date"] == "2026-12-14"
    a = scoring.analyze(healthy(), GOOD_CTX, loaded, BRLM_STATS, date(2026, 12, 14), final=True)
    assert a["prediction"]["p_above"] == 100.0


def test_small_samples_keep_default_haircut():
    cal = backtest.calibrate(_rows(12, 80, 30, 20.0), cfg(), date(2026, 12, 14))
    assert cal["haircut"] is None
    assert cal["buckets"]["qib"] == {}


def test_report_mentions_unused_buckets_and_approval():
    c = cfg()
    cal = backtest.calibrate(_rows(25, 80, 30, 20.0) + _rows(5, 1, 2, -8.0), c, date(2026, 12, 14))
    rep = backtest.render_report(cal, c)
    assert "no (n<20)" in rep and "Nothing above is applied yet" in rep


def test_brlm_stats_written_for_rule_r18():
    backtest.calibrate(_rows(6, 80, 30, 20.0), cfg(), date(2026, 12, 14))
    assert backtest.brlm_stats()["kotak mahindra"]["n"] == 6


def test_spearman():
    assert backtest.spearman([1, 2, 3, 4, 5], [2, 4, 6, 8, 10]) == 1.0
    assert backtest.spearman([1, 2, 3, 4, 5], [5, 4, 3, 2, 1]) == -1.0
    assert backtest.spearman([1, 2], [1, 2]) is None


# Schedule ------------------------------------------------------------------------------
class _F:
    """Fetcher stand-in: holidays come from the patched is_trading_day."""
    failures = []
    deadline = None
    stale_ok: set = set()

    def time_left(self):
        return None


@pytest.fixture
def no_holidays(monkeypatch):
    hol = {date(2026, 12, 25)}
    monkeypatch.setattr(collect, "is_trading_day", lambda f, c, d: d.weekday() < 5 and d not in hol)


def _at(y, m, d, hh, mm):
    return datetime(y, m, d, hh, mm, tzinfo=IST)


@pytest.mark.parametrize("now,expected", [
    (_at(2026, 12, 9, 18, 5), ["new_ipo"]),                       # day before open (Wed), 6 PM
    (_at(2026, 12, 9, 17, 0), []),                                # too early
    (_at(2026, 12, 11, 16, 5), ["new_ipo", "bidding_update:2026-12-11"]),
    (_at(2026, 12, 14, 14, 35), ["new_ipo", "final_verdict"]),
    (_at(2026, 12, 14, 16, 20), ["new_ipo", "last_call"]),        # final verdict window closes at 4:15 PM
    (_at(2026, 12, 14, 17, 5), ["closed_summary"]),               # after 5 PM: never "New IPO", no last call
    (_at(2026, 12, 15, 18, 10), ["closed_summary", "allotment"]),
    (_at(2026, 12, 17, 9, 10), ["listing_preopen"]),
    (_at(2026, 12, 17, 10, 30), []),
])
def test_due_alerts(no_holidays, now, expected):
    assert ipo_alert.due_alerts(healthy(), now, cfg(), _F()) == expected


def test_lalbaba_case_found_at_7_32_pm_after_close(no_holidays):
    """Closed at 5 PM, first seen at 7:32 PM: a closed summary, not a 'New IPO' alert."""
    assert ipo_alert.due_alerts(healthy(), _at(2026, 12, 14, 19, 32), cfg(), _F()) == ["closed_summary"]


def test_no_closed_summary_if_we_already_alerted(no_holidays):
    st.mark_sent("good-industries:new_ipo")
    assert ipo_alert.due_alerts(healthy(), _at(2026, 12, 14, 19, 32), cfg(), _F()) == []
    assert ipo_alert.due_alerts(healthy(), _at(2026, 12, 17, 12, 0), cfg(), _F()) == []


def test_new_ipo_on_friday_when_ipo_opens_monday(no_holidays):
    ipo = healthy(open_date=date(2026, 12, 14), close_date=date(2026, 12, 16))
    assert ipo_alert.due_alerts(ipo, _at(2026, 12, 11, 18, 10), cfg(), _F()) == ["new_ipo"]


def test_no_alerts_on_nse_holiday(monkeypatch, no_holidays, capsys):
    called = []
    monkeypatch.setattr(collect, "market_context", lambda *a: called.append(1) or {})
    monkeypatch.setattr(ipo_alert, "Fetcher", lambda *a, **k: _F())
    ipo_alert.run(cfg(), _at(2026, 12, 25, 14, 35), dry_run=False)
    assert called == []


def test_day_number_skips_weekends(no_holidays):
    ipo = healthy(open_date=date(2026, 12, 10), close_date=date(2026, 12, 14))
    assert ipo_alert.day_number(ipo, date(2026, 12, 14), _F(), cfg()) == 3


# Dedupe + dry run -------------------------------------------------------------------------------
def test_emit_sends_once(monkeypatch):
    sent = []
    monkeypatch.setattr(ipo_alert, "send", lambda text, aid, dry: sent.append(aid) or True)
    ipo_alert.emit("x:final_verdict", "hello", dry_run=False)
    ipo_alert.emit("x:final_verdict", "hello", dry_run=False)
    assert sent == ["x:final_verdict"]
    assert st.already_sent("x:final_verdict")


def test_dry_run_prints_and_does_not_mark(capsys):
    ipo_alert.emit("y:new_ipo", "<b>hi</b>", dry_run=True)
    assert "[DRY RUN] y:new_ipo" in capsys.readouterr().out
    assert not st.already_sent("y:new_ipo")


def test_full_run_sends_final_verdict_once(monkeypatch, no_holidays):
    ipo = healthy()
    sent = []
    monkeypatch.setattr(ipo_alert, "Fetcher", lambda *a, **k: _F())
    monkeypatch.setattr(collect, "market_context", lambda *a: dict(GOOD_CTX, tracker_rows=[]))
    monkeypatch.setattr(collect, "discover", lambda *a: [healthy()])
    monkeypatch.setattr(collect, "enrich", lambda i, *a, **k: ipo)
    monkeypatch.setattr(ipo_alert, "_indexes", lambda *a: ({}, {}, {}))
    monkeypatch.setattr(ipo_alert, "send", lambda text, aid, dry: sent.append((aid, text)) or True)
    for _ in range(2):
        ipo_alert.run(cfg(), _at(2026, 12, 14, 14, 35), dry_run=False)
    ids = [a for a, _ in sent]
    assert ids == ["good-industries:strong_apply"]                  # the only message, sent once
    assert "STRONG APPLY" in sent[0][1] and "FINAL DAY" in sent[0][1]
    pred = st.predictions()["good-industries"]
    assert pred["verdict"] == "STRONG APPLY" and pred["issue_price"] == 200


def test_listing_result_recorded_against_prediction(monkeypatch):
    st.save_prediction("good-industries", {"name": "Good Industries Limited", "symbol": "GOODIND", "issue_price": 200,
                                           "listing_date": "2026-12-17", "low": 224, "base": 245, "high": 270,
                                           "p_above": 88, "verdict": "STRONG APPLY"})
    sent = []
    monkeypatch.setattr(ipo_alert, "send", lambda text, aid, dry: sent.append((aid, text)) or True)
    ctx = {"tracker_rows": [{"name": "Good Industries", "symbol": "GOODIND", "listing_open": 250.0, "listing_close": 262.0}]}
    ipo_alert.check_results(_F(), cfg(), ctx, _at(2026, 12, 17, 18, 45), dry_run=False)
    assert sent == []                                                # recorded for accuracy, no message
    acc = st.accuracy()
    assert acc == {"n": 1, "direction_hit_pct": 100.0, "in_range_pct": 100.0, "avg_abs_err_pct": 2.5}


# State + commands -------------------------------------------------------------------------------
def test_manual_gmp_expires():
    st.set_manual_gmp("abc", "ABC", 42)
    today = date.today()
    assert st.manual_gmp("abc", today)["value"] == 42
    assert st.manual_gmp("abc", date(today.year + 1, 1, 1)) is None


def _store(ipo):
    a = scoring.analyze(ipo, GOOD_CTX, cfg(), BRLM_STATS, date(2026, 12, 14), final=True)
    st.save_analysis(ipo.key, a)


def test_ipo_commands():
    _store(healthy())
    _store(healthy(name="Lalbaba Engineering Limited"))
    today = date(2026, 12, 14)
    lst = commands.handle("/ipo", today)[0]
    assert "Good Industries Limited" in lst and "Lalbaba Engineering Limited" in lst
    rep = commands.handle("/ipo lalbaba", today)
    assert "Rule checks" in "\n".join(rep) and "Lalbaba" in rep[0]
    _store(healthy(name="Good Foods Limited"))
    assert "Which one?" in commands.handle("/ipo good", today)[0]
    assert "No tracked IPO" in commands.handle("/ipo limited", today)[0]
    assert "No tracked IPO" in commands.handle("/ipo nonexistent", today)[0]
    ok = commands.handle("/ipo gmp lalbaba 85", today)[0]
    assert "Manual GMP ₹85" in ok and st.manual_gmp("lalbaba-engineering", date.today())["value"] == 85
    assert "Usage" in commands.handle("/ipo gmp lalbaba", today)[0]
    assert "No listed IPOs" in commands.handle("/ipo accuracy", today)[0]
    assert "No proposed calibration" in commands.handle("/ipo approve", today)[0]


def test_bot_routes_ipo_command(monkeypatch):
    import bot_commands as bc
    import gold_alert as ga

    _store(healthy())
    out = []
    monkeypatch.setattr(ga, "send_telegram", lambda text, *a, **k: out.append((text, k.get("parse_mode"))) or True)
    bc._handle_message({"text": "/ipo list", "date": int(_at(2026, 12, 14, 12, 0).timestamp())})
    assert out and out[0][1] == "HTML" and "Good Industries" in out[0][0]


def test_backtest_checkpoint_resumes_after_crash(monkeypatch):
    from ipo.sources import investorgain, nse

    rows = [{"name": f"Co{i}", "symbol": f"S{i}", "board": "mainboard", "listing_date": "2025-03-0%d" % (i + 1),
             "issue_price": 100.0, "last_gmp": 10.0, "listing_open": 110.0, "listing_close": 112.0} for i in range(4)]
    monkeypatch.setattr(investorgain, "tracker", lambda f, c, y, ttl: rows if y == 2025 else [])
    calls = []

    def cat(f, c, sym, ttl):
        calls.append(sym)
        if sym == "S2" and calls.count("S2") == 1:
            raise MemoryError("killed")  # crash in the middle of the run
        return {"times": {"qib": 20.0, "total": 10.0}}

    monkeypatch.setattr(nse, "category", cat)
    monkeypatch.setattr(nse, "detail", lambda *a, **k: {"brlms": ["X Capital"]})
    with pytest.raises(MemoryError):
        backtest.build_dataset(None, cfg(), date(2026, 12, 14))
    assert len(data_path("backtest_progress.jsonl").read_text().splitlines()) == 2   # S0, S1 saved
    out = backtest.build_dataset(None, cfg(), date(2026, 12, 14))
    assert sorted(r["symbol"] for r in out) == ["S0", "S1", "S2", "S3"]
    assert calls == ["S0", "S1", "S2", "S2", "S3"]                                    # S0/S1 not fetched again
    assert out[0]["qib"] == 20.0 and out[0]["listing_gain"] == 10.0


@pytest.mark.parametrize("now,urgent,max_budget", [
    (_at(2026, 12, 14, 14, 30), True, 300),          # 2:30 PM verdict: the 5-min run limit is the tighter one
    (_at(2026, 12, 14, 14, 36), True, 240 - 90),     # started late: downloads stop at 2:38:30, sent by 2:40
    (_at(2026, 12, 14, 16, 15), True, 300),          # 4:15 PM last call: out by 4:25
    (_at(2026, 12, 14, 12, 0), False, 300),
])
def test_time_limit_for_critical_runs(now, urgent, max_budget, monkeypatch):
    monkeypatch.setattr(ipo_alert, "_mono", lambda: 1000.0)
    f = _F()
    f.stale_ok = set()
    assert ipo_alert.set_time_limit(f, now, cfg()) is urgent
    assert f.deadline - 1000.0 == pytest.approx(max_budget)
    assert ("chittorgarh_static" in f.stale_ok) is urgent


def test_critical_run_skips_other_work_and_never_parses_rhp(monkeypatch, no_holidays):
    ipo, other = healthy(), healthy(name="Other Co Limited", open_date=date(2026, 12, 16), close_date=date(2026, 12, 18))
    seen, sent = [], []
    monkeypatch.setattr(ipo_alert, "Fetcher", lambda *a, **k: _F())
    monkeypatch.setattr(collect, "market_context", lambda *a: dict(GOOD_CTX, tracker_rows=[]))
    monkeypatch.setattr(collect, "discover", lambda *a: [other, ipo])
    monkeypatch.setattr(collect, "enrich", lambda i, *a, **k: seen.append((i.name, a[5])) or i)
    monkeypatch.setattr(ipo_alert, "_indexes", lambda *a: ({}, {}, {}))
    monkeypatch.setattr(ipo_alert, "check_results", lambda *a: pytest.fail("not in a 2:30 PM run"))
    monkeypatch.setattr(ipo_alert, "send", lambda text, aid, dry: sent.append(aid) or True)
    ipo_alert.run(cfg(), _at(2026, 12, 14, 14, 31), dry_run=False)
    assert seen == [("Good Industries Limited", False)]   # only the IPO with a due alert; RHP never parsed
    assert "good-industries:strong_apply" in sent


def test_calibration_message_uses_the_night_proposal(monkeypatch, no_holidays):
    sent = []
    monkeypatch.setattr(ipo_alert, "send", lambda text, aid, dry: sent.append(aid) or True)
    monkeypatch.setattr(ipo_alert, "calibrate", lambda *a: pytest.fail("backtest must not run in the day"))
    ipo_alert.monthly_calibration(_F(), cfg(), _at(2027, 1, 1, 19, 5), dry_run=False)
    assert sent == []                                     # not built yet: nothing sent, retried later
    backtest.calibrate(_rows(25, 80, 30, 20.0), cfg(), date(2027, 1, 1))
    ipo_alert.monthly_calibration(_F(), cfg(), _at(2027, 1, 1, 19, 5), dry_run=False)
    assert sent == ["calibration:2027-01"]


def test_night_job_parses_new_rhps_and_builds_calibration(monkeypatch):
    done = []
    monkeypatch.setattr(ipo_alert, "Fetcher", lambda *a, **k: _F())
    monkeypatch.setattr(collect, "discover", lambda *a: [healthy()])
    monkeypatch.setattr(collect, "market_context", lambda *a: {})
    monkeypatch.setattr(ipo_alert, "_indexes", lambda *a: ({}, {}, {}))
    monkeypatch.setattr(ipo_alert, "analyse", lambda ipo, *a, with_rhp: done.append(("rhp", with_rhp)))
    monkeypatch.setattr(ipo_alert, "calibrate", lambda f, c, d: done.append(("calibrate", d)))
    monkeypatch.setattr(ipo_alert, "send", lambda *a: pytest.fail("night job sends nothing"))
    ipo_alert.night(cfg(), _at(2026, 12, 12, 1, 30))
    assert done == [("rhp", True), ("calibrate", date(2026, 12, 12))]



def test_close_day_and_gmp_timing():
    assert backtest.close_day(date(2026, 12, 17)) == date(2026, 12, 14)     # Thu listing -> Mon close
    assert backtest.close_day(date(2026, 12, 15)) == date(2026, 12, 10)     # Tue listing -> Thu close
    trend = [["2026-12-17", 18.5], ["2026-12-16", 13.5], ["2026-12-15", 12.0], ["2026-12-14", 10.0], ["2026-12-12", 9.0]]
    t = backtest.gmp_timing(trend, "2026-12-17", 100.0)
    assert (t["gmp_close"], t["gmp_eve"], t["gmp_listing_day"]) == (10.0, 13.5, 18.5)   # no listing-day value used
    assert t["gmp_close_pct"] == 10.0


def test_calibration_uses_verdict_time_gmp_and_reports_lookahead_and_years():
    rows = _rows(25, 80, 30, 20.0)
    for i, r in enumerate(rows):
        r.update(last_gmp=30.0, gmp_eve=30.0, gmp_listing_day=30.0 if i % 5 else 36.0,
                 listing_date=f"{2024 + i % 3}-06-01")
    rows[0].update(gmp_close_pct=None)                       # no history for this one ...
    st.log_verdict_gmp({"name": "X0", "symbol": "X0", "pct": 40.0})   # ... but our own 2:30 PM log has it
    cal = backtest.calibrate(rows, cfg(), date(2026, 12, 14))
    assert cal["gmp_basis"] == {"logged": 1, "history": 24, "eve": 0, "none": 0}
    rows[1].update(gmp_close_pct=None, gmp_eve_pct=31.0)
    assert backtest._vt_gmp(rows[1], {}) == (31.0, "eve")
    assert cal["lookahead"]["changed"] == 5 and cal["lookahead"]["n"] == 25
    assert set(cal["by_year"]) == {"2024", "2025", "2026"} and sum(v["n"] for v in cal["by_year"].values()) == 25
    assert cal["all_buckets"]["qib"]["0–2"] == {"n": 0, "used": False}      # empty buckets are listed too
    rep = backtest.render_report(cal, cfg())
    assert "## By year" in rep and "Look-ahead check" in rep and "| 0–2 | 0 |" in rep


def test_final_verdict_logs_gmp_used(monkeypatch, no_holidays):
    ipo = healthy()
    monkeypatch.setattr(ipo_alert, "Fetcher", lambda *a, **k: _F())
    monkeypatch.setattr(collect, "market_context", lambda *a: dict(GOOD_CTX, tracker_rows=[]))
    monkeypatch.setattr(collect, "discover", lambda *a: [healthy()])
    monkeypatch.setattr(collect, "enrich", lambda i, *a, **k: ipo)
    monkeypatch.setattr(ipo_alert, "_indexes", lambda *a: ({}, {}, {}))
    monkeypatch.setattr(ipo_alert, "send", lambda *a: True)
    ipo_alert.run(cfg(), _at(2026, 12, 14, 14, 31), dry_run=False)
    log = st.verdict_gmp_log()
    rec = log["good industries"]
    assert rec["gmp"] == 68 and rec["method"] == "lower of 2" and rec["subscription"]["qib"] == 120



def _one_ipo_run(monkeypatch, ipo, now, verdict=None):
    sent = []
    monkeypatch.setattr(ipo_alert, "Fetcher", lambda *a, **k: _F())
    monkeypatch.setattr(collect, "market_context", lambda *a: dict(GOOD_CTX, tracker_rows=[]))
    monkeypatch.setattr(collect, "discover", lambda *a: [ipo])
    monkeypatch.setattr(collect, "enrich", lambda i, *a, **k: i)
    monkeypatch.setattr(ipo_alert, "_indexes", lambda *a: ({}, {}, {}))
    monkeypatch.setattr(ipo_alert, "send", lambda text, aid, dry: sent.append(aid) or True)
    if verdict:
        real = scoring.analyze
        monkeypatch.setattr(scoring, "analyze", lambda *a, **k: {**real(*a, **k), "verdict": verdict})
    ipo_alert.run(cfg(), now, dry_run=False)
    return sent


@pytest.mark.parametrize("now", [_at(2026, 12, 9, 18, 5), _at(2026, 12, 11, 16, 5), _at(2026, 12, 14, 17, 5),
                                 _at(2026, 12, 15, 18, 10), _at(2026, 12, 17, 9, 10)])
def test_no_ipo_messages_outside_the_final_day_verdict(monkeypatch, no_holidays, now):
    assert _one_ipo_run(monkeypatch, healthy(), now) == []      # new IPO, update, closed, allotment, listing day


def test_not_strong_at_2_30_then_strong_at_4_15(monkeypatch, no_holidays):
    assert _one_ipo_run(monkeypatch, healthy(), _at(2026, 12, 14, 14, 31), verdict="APPLY SMALL") == []
    assert _one_ipo_run(monkeypatch, healthy(), _at(2026, 12, 14, 15, 0), verdict="STRONG APPLY") == []  # not a slot
    assert _one_ipo_run(monkeypatch, healthy(), _at(2026, 12, 14, 16, 16), verdict="STRONG APPLY") == \
        ["good-industries:strong_apply"]
    assert st.predictions()["good-industries"]["verdict"] == "STRONG APPLY"


def test_avoid_is_silent_but_recorded(monkeypatch, no_holidays):
    assert _one_ipo_run(monkeypatch, healthy(), _at(2026, 12, 14, 14, 31), verdict="AVOID") == []
    assert st.predictions()["good-industries"]["verdict"] == "AVOID"
    assert st.verdict_gmp_log()["good industries"]["gmp"] == 68


def test_job_failed_alert_once_a_day(monkeypatch):
    sent = []
    monkeypatch.setattr(ipo_alert, "send", lambda text, aid, dry: sent.append((aid, text)) or True)

    def boom():
        raise RuntimeError("NSE schema changed")
    for _ in range(2):
        with pytest.raises(RuntimeError):
            ipo_alert.guarded(boom, "IPO job", _at(2026, 12, 15, 10, 0), dry_run=False)
    assert len(sent) == 1 and sent[0][1].startswith("🔴 IPO job FAILED (RuntimeError): NSE schema changed")
