"""Tests for GE/etf_alert.py — pure evaluate() logic, deadline, rollover, market-hours guard."""

import sys
from datetime import date, datetime, timedelta
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "GE"))
import etf_alert as ea  # noqa: E402

IST = ea.IST
KW = dict(symbol="GOLDBEES", monthly_amount=22000, dip_percent=1.5, one_day_fall_percent=1.0,
          deadline_day=28, deadline_time="14:00", status_time="15:15")


def at(y, m, d, hh=10, mm=0):
    return datetime(y, m, d, hh, mm, tzinfo=IST)


def quote(price, bars):
    return {"price": price, "trade_time": None, "bars": bars}


# Dec 2026: Dec 1 (Tue) .. ; prev month bar on Nov 30
BARS = [(date(2026, 11, 30), 104.0, 102.0, 103.0),
        (date(2026, 12, 1), 104.0, 102.5, 103.5),
        (date(2026, 12, 2), 105.0, 103.0, 104.0)]


def st_dec(**over):
    s = {"month": "2026-12", "alerts_sent": [], "month_high": 105.0, "month_low": 102.5}
    s.update(over)
    return s


def run(price, now, st, bars=BARS, **over):
    return ea.evaluate(quote(price, bars), now, st, **{**KW, **over})


class TestRules:
    def test_no_alert_small_move(self):
        _, msgs = run(103.8, at(2026, 12, 3), st_dec())
        assert msgs == []

    def test_dip_from_month_high(self):
        # month high 105 -> 1.5% => 103.425; prev close 104 -> 1% => 102.96
        st, msgs = run(103.40, at(2026, 12, 3), st_dec())
        assert len(msgs) == 1 and msgs[0].startswith("🟢 BUY ALERT")
        assert "below this month's high ₹105.00" in msgs[0]
        assert "212 units" in msgs[0]            # 22000 // 103.40
        assert st["buy_alert_price"] == 103.40 and "buy_alert" in st["alerts_sent"]

    def test_only_one_buy_alert_per_month(self):
        st, _ = run(103.40, at(2026, 12, 3, 10), st_dec())
        st, msgs = run(103.30, at(2026, 12, 3, 10, 15), st)
        assert msgs == []

    def test_one_day_fall_rule(self):
        bars = [(date(2026, 12, 1), 100.0, 99.0, 100.0), (date(2026, 12, 2), 100.2, 99.5, 100.0)]
        _, msgs = run(98.95, at(2026, 12, 3), st_dec(), bars=bars)
        assert msgs and "below yesterday's close ₹100.00" in msgs[0]

    def test_month_high_includes_live_price(self):
        st, _ = run(106.0, at(2026, 12, 3), st_dec())
        assert st["month_high"] == 106.0

    def test_deeper_dip_next_day_once(self):
        st = st_dec(alerts_sent=["buy_alert"], buy_alert_price=103.4, buy_alert_date="2026-12-02")
        st, msgs = run(102.4, at(2026, 12, 3, 11), st)   # 104 * 0.985 = 102.44
        assert msgs and msgs[0].startswith("📉 DEEPER DIP")
        _, msgs2 = run(102.0, at(2026, 12, 3, 11, 15), st)
        assert msgs2 == []

    def test_bad_data_rejected(self):
        with pytest.raises(ValueError):
            run(50.0, at(2026, 12, 3), st_dec())


class TestDeadline:
    def test_buy_today_on_deadline_after_time(self):
        bars = BARS + [(date(2026, 12, 25), 105.0, 103.5, 104.0)]
        _, early = run(104.2, at(2026, 12, 28, 13, 45), st_dec(), bars=bars)
        assert early == []
        st, msgs = run(104.2, at(2026, 12, 28, 14, 0), st_dec(), bars=bars)
        assert msgs and msgs[0].startswith("⏰ BUY TODAY")
        assert "buy_alert" in st["alerts_sent"] and "deadline_alert" in st["alerts_sent"]

    def test_reminder_if_already_alerted(self):
        st = st_dec(alerts_sent=["buy_alert"], buy_alert_price=103.4, buy_alert_date="2026-12-10")
        _, msgs = run(104.2, at(2026, 12, 28, 14, 15), st)
        assert len(msgs) == 1 and "Month-end reminder" in msgs[0] and "TODAY" in msgs[0]

    def test_deadline_capped_to_last_weekday(self):
        # Feb 2027: 28th is a Sunday -> last weekday is Fri 26th
        assert ea.effective_deadline(date(2027, 2, 10), 28) == 26
        # Nov 2026: 28th is Saturday -> 27th
        assert ea.effective_deadline(date(2026, 11, 5), 28) == 27

    def test_missed_deadline_fires_next_trading_day(self):
        bars = BARS + [(date(2026, 12, 28), 105.0, 103.5, 104.0)]
        _, msgs = run(104.2, at(2026, 12, 29, 14, 30), st_dec(), bars=bars)
        assert msgs and msgs[0].startswith("⏰ BUY TODAY")


class TestRolloverAndStatus:
    def test_rollover_sends_summary_then_start(self):
        old = {"month": "2026-11", "month_high": 115.2, "month_low": 99.9, "alerts_sent": ["buy_alert"],
               "buy_alert_price": 104.5}
        st, msgs = run(103.6, at(2026, 12, 1, 9, 30), old,
                       bars=[(date(2026, 11, 30), 104.0, 102.0, 103.0), (date(2026, 12, 1), 103.8, 103.4, 103.6)])
        assert "month summary — November 2026" in msgs[0] and "₹104.50" in msgs[0]
        assert "watch started for December 2026" in msgs[1]
        assert st["month"] == "2026-12" and st["alerts_sent"] == []

    def test_daily_status_once_after_status_time(self):
        st, msgs = run(103.8, at(2026, 12, 3, 15, 0), st_dec())
        assert msgs == []
        st, msgs = run(103.8, at(2026, 12, 3, 15, 15), st)
        assert len(msgs) == 1 and "NO BUY TODAY" in msgs[0]
        _, msgs = run(103.8, at(2026, 12, 3, 15, 30), st)
        assert msgs == []

    def test_no_status_if_alert_sent_today(self):
        st, msgs = run(103.40, at(2026, 12, 3, 11), st_dec())
        assert msgs
        _, msgs = run(103.5, at(2026, 12, 3, 15, 15), st)
        assert msgs == []


class TestMarketGuard:
    def test_weekend_and_hours(self):
        tt = at(2026, 12, 4, 15, 29)
        assert not ea.market_is_live(at(2026, 12, 5, 11), tt)        # Saturday
        assert not ea.market_is_live(at(2026, 12, 3, 9, 0), at(2026, 12, 3, 9, 0))
        assert ea.market_is_live(at(2026, 12, 3, 11), at(2026, 12, 3, 10, 55))

    def test_holiday_stale_trade(self):
        # Weekday but last trade was yesterday -> holiday
        assert not ea.market_is_live(at(2026, 12, 25, 11), at(2026, 12, 24, 15, 29))
