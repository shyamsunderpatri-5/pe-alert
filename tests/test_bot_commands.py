"""Tests for GE/bot_commands.py — Telegram /bought, /skip, /status and pending buys at month rollover."""

import sys
from datetime import date
from pathlib import Path
from unittest.mock import MagicMock

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "GE"))

import bot_commands as bot  # noqa: E402
import gold_alert as ga  # noqa: E402

D = date(2026, 12, 5)


def dec(**over):
    st = {"month": "2026-12", "buys": [], "alerts_sent": ["start_of_month"], "last_price": 11400.0,
          "last_check_date": "2026-12-05", "month_high": 11500.0, "month_low": 11300.0}
    st.update(over)
    return st


@pytest.fixture(autouse=True)
def _no_network(monkeypatch):
    monkeypatch.setattr(ga, "send_telegram", MagicMock(return_value=True))


class TestBought:
    def test_records_buy1_with_price(self):
        st, r = bot.handle("/bought 11,475", dec(), D)
        assert st["buys"] == [{"date": "2026-12-05", "price": 11475.0, "reason": "you confirmed in Telegram"}]
        assert st["last_buy_date"] == "2026-12-05" and "Recorded Buy 1 of 2" in r

    def test_no_price_uses_todays_ibja(self):
        st, _ = bot.handle("/bought", dec(), D)
        assert st["buys"][0]["price"] == 11400.0

    def test_no_price_before_todays_check_asks(self):
        st, r = bot.handle("/bought", dec(last_check_date="2026-12-04"), D)
        assert st["buys"] == [] and "Send the price per gram" in r

    def test_per_10g_rate_converted(self):
        st, _ = bot.handle("/bought ₹1,14,748", dec(), D)
        assert st["buys"][0]["price"] == 11474.8

    def test_typo_far_from_market_rejected(self):
        st, r = bot.handle("/bought 1475", dec(), D)
        assert st["buys"] == [] and "far from" in r

    def test_same_day_as_alert_updates_price_not_duplicate(self):
        alert = dec(buys=[{"date": "2026-12-05", "price": 11400.0, "reason": "below 30-day avg"}],
                    last_buy_date="2026-12-05")
        st, r = bot.handle("/bought 11520", alert, D)
        assert len(st["buys"]) == 1 and st["buys"][0]["price"] == 11520.0 and "updated" in r

    def test_both_done_refuses_third(self):
        two = dec(buys=[{"date": "2026-12-01", "price": 11475.0, "reason": "x"},
                        {"date": "2026-12-03", "price": 11300.0, "reason": "y"}])
        st, r = bot.handle("/bought 11400", two, D)
        assert len(st["buys"]) == 2 and "already recorded" in r

    def test_bought_buy1_then_alert_logic_moves_to_buy2(self):
        st, _ = bot.handle("/bought 11475", dec(last_check_date="2026-12-04"), D)
        st, msgs = ga.process_gold_price(11300.0, current_date=date(2026, 12, 8), state=st, avg_30d=12000.0)
        assert any("GOLD BUY 2 of 2 TODAY" in m for m in msgs)
        assert not any("GOLD BUY 1 of 2" in m for m in msgs)


class TestSkip:
    def test_skip_removes_last_alert_buy_and_rule_can_fire_again(self):
        st0 = dec(buys=[{"date": "2026-12-03", "price": 11400.0, "reason": "below 30-day avg"}],
                  last_buy_date="2026-12-03")
        st, r = bot.handle("/skip", st0, D)
        assert st["buys"] == [] and "Removed Buy 1" in r
        st, msgs = ga.process_gold_price(11200.0, current_date=date(2026, 12, 8), state=st, avg_30d=12000.0)
        assert any("GOLD BUY 1 of 2 TODAY" in m for m in msgs)

    def test_skip_nothing(self):
        _, r = bot.handle("/skip", dec(), D)
        assert "Nothing to skip" in r


class TestNewMonthAndMisc:
    def test_bought_before_first_check_of_month_carries_over(self):
        nov = {"month": "2026-11", "buys": [{"date": "2026-11-30", "price": 11000.0, "reason": "x"}] * 2,
               "alerts_sent": ["month_summary"], "month_high": 12000.0, "month_low": 11000.0, "last_price": 11400.0}
        st, r = bot.handle("/bought 11475", nov, date(2027, 1, 1))
        assert st["pending_buys"][0]["date"] == "2027-01-01" and st["month"] == "2026-11"
        st, msgs = ga.process_gold_price(11450.0, current_date=date(2027, 1, 4), state=st, avg_30d=11500.0)
        assert st["month"] == "2027-01" and len(st["buys"]) == 1 and st["buys"][0]["price"] == 11475.0
        assert not any("GOLD BUY 1 of 2" in m for m in msgs)

    def test_status_and_help(self):
        _, r = bot.handle("/status", dec(buys=[{"date": "2026-12-01", "price": 11475.0, "reason": "x"}]), D)
        assert "Buy 1: ₹11,475/g on 01/12" in r and "Next: Buy 2 of 2" in r
        _, r = bot.handle("hello", dec(), D)
        assert "/bought" in r and "/skip" in r


class TestPoll:
    def test_only_owner_chat_obeyed_and_offset_saved(self, monkeypatch, tmp_path):
        monkeypatch.setattr(bot, "OFFSET_FILE", tmp_path / "off.json")
        monkeypatch.setattr(ga, "TELEGRAM_BOT_TOKEN", "t")
        monkeypatch.setattr(ga, "TELEGRAM_CHAT_ID", "42")
        saved = {}
        monkeypatch.setattr(ga, "load_state", lambda: dec())
        monkeypatch.setattr(ga, "save_state", lambda s: saved.update(s))
        ts = 1796444000                                    # 2026-12-05 IST
        updates = {"result": [
            {"update_id": 7, "message": {"chat": {"id": 999}, "text": "/bought 11475", "date": ts}},
            {"update_id": 8, "message": {"chat": {"id": 42}, "text": "/bought 11475", "date": ts}},
        ]}
        resp = MagicMock(json=lambda: updates, raise_for_status=lambda: None)
        monkeypatch.setattr(bot.requests, "get", MagicMock(return_value=resp))
        assert bot.poll() == 1
        assert saved["buys"][0]["price"] == 11475.0
        assert bot._load_offset() == 9
