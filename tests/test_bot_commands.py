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
        st, msgs = ga.process_gold_price(11300.0, current_date=date(2026, 12, 28), state=st, avg_30d=12000.0,
                                         reminders=True)
        assert any("GOLD BUY 2 of 2 TODAY" in m for m in msgs)
        assert not any("GOLD BUY 1 of 2" in m for m in msgs)


class TestSkip:
    def test_skip_removes_last_alert_buy_and_rule_can_fire_again(self):
        st0 = dec(buys=[{"date": "2026-12-03", "price": 11400.0, "reason": "below 30-day avg"}],
                  last_buy_date="2026-12-03")
        st, r = bot.handle("/skip", st0, D)
        assert st["buys"] == [] and "Removed Buy 1" in r
        st, msgs = ga.process_gold_price(11200.0, current_date=date(2026, 12, 15), state=st, avg_30d=12000.0,
                                         reminders=True)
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


# ---------------------------------------------------------------- /gold and /pe (read-only live quotes)
FIX = Path(__file__).parent


def _rates(today_am=None):
    """Official IBJA data from the 30-day PDF fixture (3 Dec AM present unless removed)."""
    pdf = ga.parse_ibja_pdf_text((FIX / "fixtures_ibja_30days.txt").read_text(encoding="utf-8"))
    r = {"am": dict(pdf["am"]), "pm": dict(pdf["pm"]), "holidays": pdf["holidays"]}
    if today_am is None:
        r["am"].pop(date(2026, 12, 3), None)
    else:
        r["am"][date(2026, 12, 3)] = today_am
    return r


class TestQuoteGold:
    def test_official_rate_and_buy2_trigger_same_as_alert(self):
        st = dec(buys=[{"date": "2026-12-01", "price": 11474.8, "reason": "x"}])
        r = _rates((12602.5, 11543.9))
        out = bot.quote_gold(date(2026, 12, 3), st, r)
        assert "IBJA AM 03 Dec (official): 22K ₹11,543.90/g | 24K ₹12,602.50/g" in out
        avg = ga.avg_22k_30d(r["am"], date(2026, 12, 3))
        assert "Next: Buy 2 of 2 on 28 Dec (fixed date" in out and "trigger" not in out
        assert f"₹{avg:,.2f}/g" in out and "official AM, 20 trading days" in out

    def test_not_published_shows_latest_official_no_estimate(self):
        out = bot.quote_gold(date(2026, 12, 3), dec(), _rates())
        assert "hasn't published today's AM rate" in out
        assert "Latest official IBJA AM (02 Dec): 22K ₹11,358.00/g" in out
        assert "MET" not in out and "not met" not in out and "stimate" not in out
        assert "Next: Buy 1 of 2 on 15 Dec" in out

    def test_holiday(self):
        out = bot.quote_gold(date(2026, 11, 24), dec(month="2026-11"), _rates())
        assert "market holiday" in out

    def test_both_done(self):
        st = dec(buys=[{"date": "2026-12-01", "price": 11474.8, "reason": "x"},
                       {"date": "2026-12-02", "price": 11300.0, "reason": "x"}])
        out = bot.quote_gold(date(2026, 12, 3), st, _rates((12602.5, 11543.9)))
        assert "Both buys done" in out and "₹11,475" in out

    def test_site_down(self, monkeypatch):
        def down(**k):
            raise RuntimeError("timeout")
        monkeypatch.setattr(ga, "fetch_ibja_rates", down)
        assert bot.quote_gold(date(2026, 12, 3), dec()).startswith("⚠️ IBJA website not reachable")


class TestRouting:
    def _msg(self, text):
        return {"text": text, "date": 1796280000, "chat": {"id": 1}}

    def test_gold_and_pe_do_not_touch_state(self, monkeypatch):
        monkeypatch.setattr(bot, "quote_gold", lambda today, st: "GOLD!")
        monkeypatch.setattr(bot, "quote_pe", lambda: "PE!")
        monkeypatch.setattr(ga, "load_state", lambda: dec())
        saved = MagicMock()
        monkeypatch.setattr(ga, "save_state", saved)
        bot._handle_message(self._msg("/gold"))
        bot._handle_message(self._msg("pe"))
        bot._handle_message(self._msg("/gold@MyBot"))
        assert not saved.called
        texts = [c.args[0] for c in ga.send_telegram.call_args_list]
        assert texts.count("GOLD!") == 2 and "PE!" in texts

    def test_error_is_reported_not_raised(self, monkeypatch):
        def boom():
            raise RuntimeError("NSE down")
        monkeypatch.setattr(bot, "quote_pe", boom)
        bot._handle_message(self._msg("/pe"))
        assert "NSE down" in ga.send_telegram.call_args_list[-1].args[0]

    def test_help_lists_new_commands(self):
        _, reply = bot.handle("/help", dec(), D)
        assert "/gold" in reply and "/pe" in reply
