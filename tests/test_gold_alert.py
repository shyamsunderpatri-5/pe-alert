"""Regression tests for GE/gold_alert.py — fixed-date two-buy plan (15th + 28th), idempotency, rollover, API sanity,
IST, reminders on/off."""

import json
import sys
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "GE"))

import gold_alert as ga  # noqa: E402

# December 2026: 15th = Tuesday, 28th = Monday (no weekend shifts)
KW = dict(buy_amounts=[11000, 11000], buy1_deadline=15, buy2_deadline=28, reminders=True)


def run(price, d, st, **over):
    return ga.process_gold_price(price, current_date=d, state=st, **{**KW, **over})


def base_state(**over):
    st = {"month": "2026-12", "month_high": 13000.0, "month_low": 12950.0, "buys": [],
          "alerts_sent": ["start_of_month"], "last_price": 12990.0, "yesterday_price": 12980.0,
          "last_check_date": "2026-12-03", "price_sum": 0.0, "price_count": 0}
    st.update(over)
    return st


def one_buy(price=12800.0, d="2026-12-04", **over):
    return base_state(buys=[{"date": d, "price": price, "reason": "dip"}], last_buy_date=d, **over)


def buys_in(msgs, n):
    return [m for m in msgs if f"GOLD BUY {n} of 2 TODAY" in m]


@pytest.fixture(autouse=True)
def _no_network(monkeypatch):
    monkeypatch.setattr(ga, "send_telegram", MagicMock(return_value=True))


# ---------------------------------------------------------------- Buy 1 (15th)
class TestBuy1:
    @pytest.mark.parametrize("price,avg", [(11000.0, 13000.0), (14000.0, 13000.0), (12000.0, None)])
    def test_no_buy_before_the_15th_whatever_the_price(self, price, avg):
        for d in (1, 4, 14):
            _, msgs = run(price, date(2026, 12, d), base_state(), avg_30d=avg)
            assert msgs == []          # a "dip" no longer triggers anything

    def test_15th_buys_whatever_price(self):
        st, msgs = run(13100.0, date(2026, 12, 15), base_state(last_check_date="2026-12-14", last_price=13090.0),
                       avg_30d=12900.0)
        b = buys_in(msgs, 1)
        assert len(msgs) == 1 and b and b[0].startswith("🗓️") and "(fixed date: the 15th)" in b[0]
        assert "moved" not in b[0] and st["buys"][0]["reason"] == "fixed date"

    def test_reminder_shows_rate_and_30_day_average_for_info(self):
        _, msgs = run(12500.0, date(2026, 12, 15), base_state(), avg_30d=12650.0)
        m = buys_in(msgs, 1)[0]
        assert "For info: 22K ₹12,500/g · 30-day average ₹12,650/g (today 1.2% below)" in m
        _, msgs = run(12900.0, date(2026, 12, 15), base_state(), avg_30d=12650.0)
        assert "(today 2.0% above)" in msgs[0]
        _, msgs = run(12900.0, date(2026, 12, 15), base_state())
        assert "30-day average: not enough official rates" in msgs[0]

    def test_holiday_or_weekend_moves_forward_to_next_rate_day(self):
        # Nov 2026: the 15th is a Sunday -> the job's next run with a rate is Mon 16th
        st = base_state(month="2026-11", last_check_date="2026-11-13")
        _, msgs = run(12000.0, date(2026, 11, 13), st)
        assert msgs == []                                         # Friday before: not yet (no move back)
        st2, msgs = run(12000.0, date(2026, 11, 16), dict(st, last_check_date="2026-11-13"))
        assert buys_in(msgs, 1) and "moved from the 15th (no IBJA rate that day)" in msgs[0]

    def test_fixed_day_never_moves_back(self):
        assert ga._buy_deadline(date(2026, 11, 2), 15) == 15      # Sunday stays the 15th (moves forward at run)
        assert ga._buy_deadline(date(2027, 2, 2), 28) == 28
        assert ga._buy_deadline(date(2027, 2, 2), 30) == 28       # capped at month end

    def test_message_has_price_block_and_amount(self):
        _, msgs = run(12805.0, date(2026, 12, 15), base_state(), price_24k=13980.0, rate_date=date(2026, 12, 15),
                      avg_30d=13300.0)
        m = buys_in(msgs, 1)[0]
        assert "— ₹11,000" in m and "GOLDBEES before 3:30 PM" in m
        assert "22K ₹12,805/g | 24K ₹13,980/g" in m and "₹11,000 → 0.859 g" in m


# ---------------------------------------------------------------- Buy 2 (28th)
class TestBuy2:
    def test_no_buy2_between_buy1_and_28th_even_far_below_buy1(self):
        st = one_buy(price=12800.0, d="2026-12-15", last_check_date="2026-12-15")
        for d, price in ((16, 12000.0), (21, 11000.0), (27, 10000.0)):
            st, msgs = run(price, date(2026, 12, d), st, avg_30d=13000.0)
            assert msgs == []

    def test_28th_buys(self):
        st, msgs = run(13300.0, date(2026, 12, 28), one_buy(d="2026-12-15", last_check_date="2026-12-24"))
        b = buys_in(msgs, 2)
        assert b and "(fixed date: the 28th)" in b[0] and len(st["buys"]) == 2

    def test_both_done_then_quiet(self):
        st = one_buy(d="2026-12-15")
        st["buys"].append({"date": "2026-12-28", "price": 12600.0, "reason": "fixed date"})
        st.update(last_check_date="2026-12-28", last_buy_date="2026-12-28")
        _, msgs = run(12000.0, date(2026, 12, 29), st)
        assert msgs == []

    def test_buy1_late_then_buy2_not_same_day(self):
        # Server down until the 28th: Buy 1 fires that day, Buy 2 the next rate day
        st, msgs = run(12990.0, date(2026, 12, 28), base_state(last_check_date="2026-12-14"))
        assert buys_in(msgs, 1) and not buys_in(msgs, 2)
        st2, msgs2 = run(12990.0, date(2026, 12, 29), dict(st, last_check_date="2026-12-28"))
        assert buys_in(msgs2, 2) and "moved from the 28th" in msgs2[0]

    def test_28th_with_no_rate_day_left_is_flagged_next_month(self):
        # Feb 2027: the 28th is a Sunday, no IBJA day left -> the 1st of March flags the missed buy
        st = one_buy(d="2027-02-15", month="2027-02", last_check_date="2027-02-26")
        _, msgs = run(12000.0, date(2027, 2, 26), st)
        assert msgs == []
        _, msgs = run(12000.0, date(2027, 3, 1), dict(st, last_check_date="2027-02-26"))
        assert any("⚠️ 1 gold buy(s) from February 2027" in m for m in msgs)


# ---------------------------------------------------------------- reminders off (automatic ETF SIP)
class TestRemindersOff:
    def test_off_sends_nothing_but_tracks(self):
        st, msgs = run(12000.0, date(2026, 12, 15), base_state(), reminders=False)
        assert msgs == [] and len(st["buys"]) == 1 and "buy_event" not in st

    def test_off_no_missed_buy_warning(self):
        old = base_state(month="2026-11", buys=[], last_check_date="2026-11-26")
        _, msgs = run(13000.0, date(2026, 12, 1), old, reminders=False)
        assert msgs == []

    def test_off_no_no_rate_notice_but_failure_alert_still_sent(self, monkeypatch):
        monkeypatch.setattr(ga, "BUY_REMINDERS", False)
        monkeypatch.setattr(ga, "save_state", lambda s: None)
        ga._notify_no_rate({}, date(2026, 12, 25), "holiday")
        assert not ga.send_telegram.called
        monkeypatch.setattr(ga, "load_state", lambda: {})
        monkeypatch.setattr(ga, "fetch_ibja_rates", MagicMock(side_effect=RuntimeError("site down")))
        monkeypatch.setattr(ga, "_past_no_rate_time", lambda: False)
        with pytest.raises(RuntimeError):
            ga.run_daily_check()
        assert "Gold rate check failed" in ga.send_telegram.call_args[0][0]

    @pytest.mark.parametrize("v,on", [(None, True), ("", True), ("1", True), ("yes", True), ("0", False),
                                      ("off", False), ("False", False)])
    def test_env_switch(self, v, on):
        assert ga._flag(v) is on


# ---------------------------------------------------------------- same-day idempotency
class TestSameDayRerun:
    def test_rerun_does_not_overwrite_reference_or_duplicate(self):
        d = date(2026, 12, 4)
        st1, m1 = run(12960.0, d, base_state())
        assert m1 == []
        assert st1["yesterday_price"] == 12990.0
        st2, m2 = run(12950.0, d, st1)
        assert m2 == [] and st2["yesterday_price"] == 12990.0
        st3, _ = run(12950.0, date(2026, 12, 7), st2)
        assert st3["yesterday_price"] == 12950.0

    def test_buy_not_duplicated_on_rerun(self):
        d = date(2026, 12, 15)
        st1, m1 = run(12700.0, d, base_state(), avg_30d=13200.0)
        assert len(buys_in(m1, 1)) == 1
        _, m2 = run(12600.0, d, st1)
        assert not buys_in(m2, 1) and not buys_in(m2, 2)

    def test_month_average_counts_each_day_once(self):
        st, _ = run(12900.0, date(2026, 12, 4), base_state())
        st, _ = run(12900.0, date(2026, 12, 4), st)
        assert st["price_count"] == 1


# ---------------------------------------------------------------- rollover
class TestRollover:
    def test_rollover_summary_with_both_buys_and_average(self):
        old = base_state(month="2026-11", buys=[{"date": "2026-11-06", "price": 12000.0, "reason": "dip"},
                                                {"date": "2026-11-20", "price": 11800.0, "reason": "below Buy 1"}],
                         month_high=12500.0, month_low=11700.0, price_sum=12100.0 * 20, price_count=20,
                         last_check_date="2026-11-27")
        st, msgs = run(13000.0, date(2026, 12, 1), old)
        assert msgs == []           # no month-end summary or start-of-month plan any more
        assert st["buys"] == [] and st["month"] == "2026-12"

    def test_missed_buy_flagged_next_month(self):
        old = base_state(month="2026-11", buys=[{"date": "2026-11-06", "price": 12000.0, "reason": "dip"}],
                         last_check_date="2026-11-26")
        _, msgs = run(13000.0, date(2026, 12, 1), old)
        assert any("⚠️ 1 gold buy(s) from November 2026" in m and "₹11,000" in m for m in msgs)

    def test_old_format_state_no_false_warning(self):
        old = {"month": "2026-11", "month_high": 11124.63, "month_low": 9681.25, "bought_price": 10730.98,
               "alerts_sent": ["buy_alert", "deadline_alert", "month_summary"], "last_check_date": "2026-11-30",
               "last_price": 11569.0}
        _, msgs = run(11600.0, date(2026, 12, 1), old)
        assert msgs == []

    def test_summary_not_on_last_day(self):
        st = one_buy(d="2026-12-15", last_check_date="2026-12-30")
        st["buys"].append({"date": "2026-12-28", "price": 12600.0, "reason": "fixed date"})
        _, msgs = run(12990.0, date(2026, 12, 31), st)
        assert not any("Gold month over" in m for m in msgs)

    def test_corrupt_state_backed_up(self, tmp_path):
        f = tmp_path / "s.json"
        f.write_text("{not json", encoding="utf-8")
        assert ga.load_state(f) == {}
        assert (tmp_path / "s.corrupt.json").exists()


# ---------------------------------------------------------------- misc / API sanity (legacy fetchers kept)
def _get(json_data, status=200):
    m = MagicMock(status_code=status)
    m.json.return_value = json_data
    return m


class TestApiSanity:
    def test_conversion_exact(self):
        p24, p22 = ga.calculate_22k_inr_per_gram(2000.0, 83.0)
        exact24 = 2000.0 * 83.0 / 31.1035
        assert p24 == round(exact24, 2) and p22 == round(exact24 * 0.916, 2)

    def test_ordinals(self):
        assert [ga._ordinal(n) for n in (1, 2, 3, 4, 11, 12, 13, 21, 22, 28, 31)] == \
            ["1st", "2nd", "3rd", "4th", "11th", "12th", "13th", "21st", "22nd", "28th", "31st"]

    @pytest.mark.parametrize("bad", [None, 0, -5, "abc", float("nan"), 1e9])
    def test_bad_gold_price_rejected(self, bad):
        with patch.object(ga.requests, "get", return_value=_get({"price": bad})):
            with pytest.raises(ValueError):
                ga.fetch_usd_gold_oz()

    def test_invalid_price_never_mutates_state(self):
        st = base_state()
        snapshot = json.dumps(st, sort_keys=True)
        for bad in (0, None, -1, float("inf")):
            with pytest.raises(ValueError):
                run(bad, date(2026, 12, 4), st)
        assert json.dumps(st, sort_keys=True) == snapshot


# ---------------------------------------------------------------- delivery safety
class TestDelivery:
    def test_state_not_saved_when_telegram_fails(self, monkeypatch, tmp_path):
        f = tmp_path / "s.json"
        monkeypatch.setattr(ga, "load_state", lambda: base_state())
        monkeypatch.setattr(ga, "save_state", lambda s: f.write_text(json.dumps(s)))
        ga.send_telegram.return_value = False
        ok = ga.run_daily_check(simulated_price=12700.0, current_date=date(2026, 12, 15), simulated_avg=13200.0)
        assert ok is False and not f.exists()

    def test_state_saved_when_delivered(self, monkeypatch, tmp_path):
        f = tmp_path / "s.json"
        monkeypatch.setattr(ga, "load_state", lambda: base_state())
        monkeypatch.setattr(ga, "save_state", lambda s: f.write_text(json.dumps(s)))
        ok = ga.run_daily_check(simulated_price=12700.0, current_date=date(2026, 12, 15), simulated_avg=13200.0)
        assert ok is True and json.loads(f.read_text())["buys"][0]["price"] == 12700.0


# ---------------------------------------------------------------- timezone
class TestTimezone:
    def test_today_ist_fixed_offset(self):
        assert ga.today_ist() == datetime.now(timezone(timedelta(hours=5, minutes=30))).date()

    def test_ist_offset_constant(self):
        assert ga.IST.utcoffset(None) == timedelta(hours=5, minutes=30)



class TestOnlyBuyInstructions:
    """The ONLY gold messages are the two fixed-date buy reminders and the missed-buy warning."""

    def test_nothing_on_other_days(self):
        st = base_state()
        for d in range(1, 15):                          # before the 15th: silent, even on deep dips
            st, m = run(12000.0 - d * 50, date(2026, 12, d), st, avg_30d=12500.0)
            assert m == []
        st, m = run(12000.0, date(2026, 12, 15), st, avg_30d=12500.0)
        assert buys_in(m, 1)
        for d in range(16, 28):                         # between the buys: silent
            st, m = run(11000.0 - d * 50, date(2026, 12, d), st, avg_30d=12500.0)
            assert m == []
        st, m = run(12000.0, date(2026, 12, 28), st, avg_30d=12500.0)
        assert buys_in(m, 2)
        for d in (29, 30, 31):
            st, m = run(12000.0, date(2026, 12, d), st)
            assert m == []

    def test_buy_day_records_event_for_shared_channel(self):
        st, m = run(11600.0, date(2026, 12, 15), base_state(), avg_30d=12000.0)
        assert len(m) == 1 and buys_in(m, 1)
        assert st["buy_event"] == {"date": "2026-12-15", "n": 1, "deadline": True}
