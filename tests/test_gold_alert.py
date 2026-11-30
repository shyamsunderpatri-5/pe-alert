"""Regression tests for GE/gold_alert.py (math, idempotency, deadline, rollover, API sanity, IST)."""

import json
import sys
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "GE"))

import gold_alert as ga  # noqa: E402

KW = dict(monthly_amount=22000, dip_percent=1.5, one_day_fall_percent=1.0, deadline_day=28)


def run(price, d, st, **over):
    return ga.process_gold_price(price, current_date=d, state=st, **{**KW, **over})


def base_state(**over):
    st = {"month": "2026-11", "month_high": 13000.0, "month_low": 12950.0,
          "bought_price": None, "alerts_sent": ["start_of_month"],
          "last_price": 12990.0, "yesterday_price": 12980.0, "last_check_date": "2026-11-09"}
    st.update(over)
    return st


@pytest.fixture(autouse=True)
def _no_network(monkeypatch):
    monkeypatch.setattr(ga, "send_telegram", MagicMock(return_value=True))


# ---------------------------------------------------------------- math
class TestMath:
    def test_conversion_exact(self):
        p24, p22 = ga.calculate_22k_inr_per_gram(2000.0, 83.0)
        exact24 = 2000.0 * 83.0 / 31.1035
        assert p24 == round(exact24, 2)
        assert p22 == round(exact24 * 0.916, 2)  # from UNROUNDED 24K

    def test_dip_exact_boundary_triggers(self):
        st, msgs = run(12805.0, date(2026, 11, 10), base_state(last_price=12900.0))  # 13000*0.985
        assert any(m.startswith("BUY ALERT") for m in msgs)

    def test_dip_just_above_boundary_no_alert(self):
        st, msgs = run(12805.01, date(2026, 11, 10), base_state(last_price=12900.0))
        assert not any("BUY ALERT" in m for m in msgs)

    def test_one_day_fall_exact_1pct(self):
        st, msgs = run(12870.0, date(2026, 11, 10), base_state(last_price=13000.0))  # 13000*0.99
        assert any(m.startswith("BUY ALERT") and "1-day fall" in m for m in msgs)

    def test_ordinals(self):
        assert [ga._ordinal(n) for n in (1, 2, 3, 4, 11, 12, 13, 21, 22, 28, 31)] == \
            ["1st", "2nd", "3rd", "4th", "11th", "12th", "13th", "21st", "22nd", "28th", "31st"]


# ---------------------------------------------------------------- same-day idempotency
class TestSameDayRerun:
    def test_rerun_does_not_overwrite_reference_or_duplicate(self):
        d = date(2026, 11, 10)
        st1, m1 = run(12960.0, d, base_state())
        assert len(m1) == 1 and "DO NOT BUY" in m1[0]
        assert st1["yesterday_price"] == 12990.0
        st2, m2 = run(12950.0, d, st1)
        assert m2 == []                               # no duplicate status
        assert st2["yesterday_price"] == 12990.0      # reference preserved
        # next day compares against today's LAST price, not the stale reference
        st3, _ = run(12950.0, date(2026, 11, 11), st2)
        assert st3["yesterday_price"] == 12950.0

    def test_buy_alert_not_duplicated_on_rerun(self):
        d = date(2026, 11, 10)
        st1, m1 = run(12700.0, d, base_state())
        assert sum("BUY ALERT" in m for m in m1) == 1
        st2, m2 = run(12700.0, d, st1)
        assert not any(m.startswith(("BUY", "📉")) for m in m2)

    def test_deeper_dip_not_duplicated_on_rerun(self):
        d = date(2026, 11, 20)
        st = base_state(bought_price=12800.0, alerts_sent=["start_of_month", "buy_alert"],
                        last_price=12750.0)
        st1, m1 = run(12500.0, d, st)
        assert any("DEEPER DIP" in m for m in m1)
        st2, m2 = run(12490.0, d, st1)
        assert m2 == []

    def test_legacy_state_without_last_check_date(self):
        st = {"month": "2026-11", "month_high": 13000.0, "month_low": 12950.0,
              "yesterday_price": 13000.0, "bought_price": None, "alerts_sent": []}
        st1, msgs = run(12860.0, date(2026, 11, 15), st)  # 1.08% below legacy yesterday
        assert any(m.startswith("BUY ALERT") for m in msgs)


# ---------------------------------------------------------------- deadline
class TestDeadline:
    def test_day_after_deadline_still_fires_if_not_bought(self):
        st, msgs = run(12990.0, date(2026, 11, 29), base_state())  # 28th run was missed
        assert any(m.startswith("BUY TODAY") and "29th" in m for m in msgs)
        assert st["bought_price"] == 12990.0

    def test_feb_28_deadline_and_summary_same_day(self):
        st = base_state(month="2027-02", last_check_date="2027-02-27")
        st2, msgs = run(12990.0, date(2027, 2, 28), st)
        assert any(m.startswith("BUY TODAY") for m in msgs)
        assert not any("Gold month over" in m for m in msgs)  # summary waits for next month
        assert sum((m.startswith("BUY TODAY")) or m.startswith("BUY ALERT") for m in msgs) == 1
        _, msgs3 = run(13000.0, date(2027, 3, 1), st2)
        summary = [m for m in msgs3 if "Gold month over: February 2027" in m]
        assert len(summary) == 1 and "First buy alert sent at ₹12,990/g" in summary[0]

    def test_deadline_beyond_month_length_capped(self):
        st = base_state(month="2027-02", last_check_date="2027-02-27")
        _, msgs = run(12990.0, date(2027, 2, 28), st, deadline_day=30)
        assert any(m.startswith("BUY TODAY") for m in msgs)

    def test_leap_feb_29(self):
        st = base_state(month="2028-02", last_check_date="2028-02-28",
                        alerts_sent=["start_of_month", "buy_alert", "deadline_alert"],
                        bought_price=12900.0)
        st2, msgs = run(12990.0, date(2028, 2, 29), st)
        assert not any("Gold month over" in m for m in msgs)
        _, msgs2 = run(12990.0, date(2028, 3, 1), st2)
        assert any("Gold month over: February 2028" in m for m in msgs2)

    def test_last_day_reminder_says_today(self):
        st = base_state(alerts_sent=["start_of_month", "buy_alert"], bought_price=12900.0,
                        last_check_date="2026-11-29")
        _, msgs = run(12990.0, date(2026, 11, 30), st)
        reminder = [m for m in msgs if "Month-end reminder" in m]
        assert len(reminder) == 1 and "TODAY (last day of the month)" in reminder[0]
        assert not any("Gold month over" in m for m in msgs)

    def test_no_deadline_before_day(self):
        _, msgs = run(12990.0, date(2026, 11, 27), base_state())
        assert not any(m.startswith("BUY TODAY") for m in msgs)


# ---------------------------------------------------------------- rollover & 1-buy guard
class TestRollover:
    def test_rollover_resets_everything(self):
        old = base_state(month="2026-10", bought_price=12000.0, last_buy_price=11900.0,
                         alerts_sent=["buy_alert", "deadline_alert", "month_summary"],
                         month_high=99999.0, month_low=1111.0, last_check_date="2026-10-31")
        st, msgs = run(13000.0, date(2026, 11, 1), old)
        assert st["month"] == "2026-11"
        assert st["month_high"] == st["month_low"] == 13000.0
        assert st["bought_price"] is None and st["last_buy_price"] is None
        assert st["alerts_sent"] == ["start_of_month"]
        assert any("Gold watch started" in m for m in msgs)

    def test_missed_month_summary_sent_on_rollover(self):
        old = base_state(month="2026-10", alerts_sent=["buy_alert"], bought_price=12000.0,
                         last_check_date="2026-10-30")
        _, msgs = run(13000.0, date(2026, 11, 2), old)
        assert any("Gold month over: October 2026" in m for m in msgs)
        assert any("Gold watch started for November 2026" in m for m in msgs)

    def test_strict_one_buy_alert_per_month_across_restarts(self, tmp_path):
        f = tmp_path / "s.json"
        st, msgs = run(12700.0, date(2026, 11, 10), base_state())
        assert sum(m.startswith("BUY ALERT") for m in msgs) == 1
        ga.save_state(st, f)  # "restart"
        st, msgs = run(12600.0, date(2026, 11, 11), ga.load_state(f))  # further 0.8% drop
        assert not any(m.startswith("BUY ALERT") or m.startswith("BUY TODAY") for m in msgs)
        st, msgs = run(12000.0, date(2026, 11, 12), st)  # big drop -> deeper dip only
        assert not any(m.startswith("BUY ALERT") for m in msgs)

    def test_corrupt_state_backed_up(self, tmp_path):
        f = tmp_path / "s.json"
        f.write_text("{not json", encoding="utf-8")
        assert ga.load_state(f) == {}
        assert (tmp_path / "s.corrupt.json").exists()


# ---------------------------------------------------------------- API sanity
def _get(json_data, status=200):
    m = MagicMock(status_code=status)
    m.json.return_value = json_data
    return m


class TestApiSanity:
    @pytest.mark.parametrize("bad", [None, 0, -5, "abc", float("nan"), 1e9])
    def test_bad_gold_price_rejected(self, bad):
        with patch.object(ga.requests, "get", return_value=_get({"price": bad})):
            with pytest.raises(ValueError):
                ga.fetch_usd_gold_oz()

    @pytest.mark.parametrize("bad", [None, 0, 0.0123, 1e6])
    def test_bad_fx_rejected(self, bad):
        with patch.object(ga.requests, "get", return_value=_get({"result": "success", "rates": {"INR": bad}})):
            with pytest.raises(ValueError):
                ga.fetch_usd_inr_rate()

    def test_fx_error_result_rejected(self):
        with patch.object(ga.requests, "get", return_value=_get({"result": "error"})):
            with pytest.raises(ValueError):
                ga.fetch_usd_inr_rate()

    def test_invalid_price_never_mutates_state(self):
        st = base_state()
        snapshot = json.dumps(st, sort_keys=True)
        for bad in (0, None, -1, float("inf")):
            with pytest.raises(ValueError):
                run(bad, date(2026, 11, 10), st)
        assert json.dumps(st, sort_keys=True) == snapshot

    def test_suspicious_jump_rejected_and_failure_notified(self, monkeypatch):
        monkeypatch.setattr(ga, "fetch_usd_gold_oz", lambda: 2000.0)
        monkeypatch.setattr(ga, "fetch_usd_inr_rate", lambda: 83.0)  # 22K ~ 4889
        with pytest.raises(RuntimeError):
            ga.get_live_gold_price(retries=2, retry_gap_sec=0, reference_price=13000.0)
        ga.send_telegram.assert_called_once()
        assert "failed today" in ga.send_telegram.call_args.args[0]

    def test_retry_then_success(self, monkeypatch):
        calls = {"n": 0}

        def flaky():
            calls["n"] += 1
            if calls["n"] < 3:
                raise ConnectionError("boom")
            return 4000.0
        monkeypatch.setattr(ga, "fetch_usd_gold_oz", flaky)
        monkeypatch.setattr(ga, "fetch_usd_inr_rate", lambda: 85.0)
        _, p22 = ga.get_live_gold_price(retries=3, retry_gap_sec=0)
        assert p22 == round(4000 * 85 / 31.1035 * 0.916, 2)
        ga.send_telegram.assert_not_called()


# ---------------------------------------------------------------- delivery safety
class TestDelivery:
    def test_state_not_saved_when_telegram_fails(self, monkeypatch, tmp_path):
        f = tmp_path / "s.json"
        monkeypatch.setattr(ga, "_STATE_FILE", f)
        monkeypatch.setattr(ga, "load_state", lambda: base_state())
        monkeypatch.setattr(ga, "save_state", lambda s: f.write_text(json.dumps(s)))
        ga.send_telegram.return_value = False
        ok = ga.run_daily_check(simulated_price=12700.0, current_date=date(2026, 11, 10))
        assert ok is False and not f.exists()

    def test_state_saved_when_delivered(self, monkeypatch, tmp_path):
        f = tmp_path / "s.json"
        monkeypatch.setattr(ga, "load_state", lambda: base_state())
        monkeypatch.setattr(ga, "save_state", lambda s: f.write_text(json.dumps(s)))
        ok = ga.run_daily_check(simulated_price=12700.0, current_date=date(2026, 11, 10))
        assert ok is True and json.loads(f.read_text())["bought_price"] == 12700.0


# ---------------------------------------------------------------- timezone
class TestTimezone:
    def test_today_ist_fixed_offset(self):
        assert ga.today_ist() == datetime.now(timezone(timedelta(hours=5, minutes=30))).date()

    def test_ist_offset_constant(self):
        assert ga.IST.utcoffset(None) == timedelta(hours=5, minutes=30)
