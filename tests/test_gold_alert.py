"""Regression tests for GE/gold_alert.py — two-buy monthly plan, idempotency, rollover, API sanity, IST."""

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
KW = dict(below_avg_pct=3.0, buy_amounts=[11000, 11000],
          buy1_deadline=15, buy2_deadline=28, buy2_below_buy1_pct=1.0)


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


# ---------------------------------------------------------------- Buy 1
class TestBuy1:
    def test_below_30d_avg_exact_boundary_triggers(self):
        st, msgs = run(12610.0, date(2026, 12, 4), base_state(), avg_30d=13000.0)   # 13000 * 0.97
        assert buys_in(msgs, 1) and "3.0% below its 30-day average ₹13,000/g" in buys_in(msgs, 1)[0]
        assert st["buys"][0]["price"] == 12610.0 and st["buys"][0]["reason"] == "below 30-day avg"

    def test_just_above_avg_boundary_no_buy(self):
        _, msgs = run(12610.01, date(2026, 12, 4), base_state(), avg_30d=13000.0)
        assert msgs == []          # no buy situation: no message at all (no daily "NO BUY TODAY")

    def test_first_of_month_buys_when_cheap_vs_last_30_days(self):
        # 2026-12-01 real case: 22K 11,358.9 vs 30-day avg ~12,280 -> buy (old month-high rule could not)
        st, msgs = run(11358.9, date(2026, 12, 1), {}, avg_30d=12280.0)
        assert buys_in(msgs, 1) and "7.5% below its 30-day average" in buys_in(msgs, 1)[0]

    def test_user_example_rebound_above_avg_no_buy(self):
        # 20,000 -> 22,000 -> 21,000: old rule bought at 21,000 (4.5% below month high / 1-day fall)
        st = base_state(month_high=22000.0, last_price=22000.0)
        _, msgs = run(21000.0, date(2026, 12, 4), st, avg_30d=20800.0)
        assert not buys_in(msgs, 1)

    def test_one_day_fall_alone_no_longer_buys(self):
        _, msgs = run(12870.0, date(2026, 12, 4), base_state(last_price=13000.0), avg_30d=12900.0)
        assert not buys_in(msgs, 1)

    def test_no_average_only_deadline(self):
        st, msgs = run(10000.0, date(2026, 12, 4), base_state())
        assert msgs == [] and st.get("zone") is None        # no average: no zone, quiet until the deadline

    def test_deadline_15th_buys_whatever_price(self):
        st, msgs = run(13100.0, date(2026, 12, 15), base_state(last_check_date="2026-12-14", last_price=13090.0))
        b = buys_in(msgs, 1)
        assert b and b[0].startswith("⏰") and "Buy 1 deadline" in b[0]
        assert st["buys"][0]["reason"] == "deadline"

    def test_no_buy_before_deadline_without_dip(self):
        _, msgs = run(12990.0, date(2026, 12, 14), base_state(last_check_date="2026-12-13"))
        assert not buys_in(msgs, 1)

    def test_weekend_deadline_moves_to_friday(self):
        # Nov 2026: 15th is Sunday -> Buy 1 deadline Fri 13th; 28th Saturday -> Fri 27th
        assert ga._buy_deadline(date(2026, 11, 2), 15) == 13
        assert ga._buy_deadline(date(2026, 11, 2), 28) == 27
        assert ga._buy_deadline(date(2027, 2, 2), 28) == 26       # Feb 28 2027 is Sunday

    def test_message_has_price_block_and_amount(self):
        _, msgs = run(12805.0, date(2026, 12, 4), base_state(), price_24k=13980.0, rate_date=date(2026, 12, 4),
                      avg_30d=13300.0)
        m = buys_in(msgs, 1)[0]
        assert "— ₹11,000" in m and "GOLDBEES before 3:30 PM" in m
        assert "22K ₹12,805/g | 24K ₹13,980/g" in m and "₹11,000 → 0.859 g" in m


# ---------------------------------------------------------------- Buy 2
class TestBuy2:
    def test_buy2_any_day_after_buy1_no_wait_for_16th(self):
        st, msgs = run(12672.0, date(2026, 12, 5), one_buy(last_check_date="2026-12-04", last_price=12700.0))
        assert buys_in(msgs, 2) and len(st["buys"]) == 2          # 12800 * 0.99, day after Buy 1

    def test_buy2_avg_rule_never_above_buy1(self):
        # falling market: 30-day avg lags high, 11,700 is 3%+ below it but above Buy 1 11,475 -> wait
        st = one_buy(price=11475.0, d="2026-12-01", last_check_date="2026-12-15", last_price=11650.0)
        _, msgs = run(11700.0, date(2026, 12, 16), st, avg_30d=12100.0)
        # in the buy zone (3.3% below avg) but above Buy 1: zone message with the Buy 2 level, no buy
        assert not buys_in(msgs, 2) and len(msgs) == 1 and msgs[0].startswith("🟢 GOLD BUY ZONE")
        assert "Buy 2 of 2 (₹11,000) triggers at 22K ≤ ₹11,475/g" in msgs[0]

    def test_one_pct_below_buy1_triggers(self):
        st, msgs = run(12672.0, date(2026, 12, 16), one_buy(last_check_date="2026-12-15", last_price=12700.0))
        b = buys_in(msgs, 2)                                      # 12800 * 0.99 = 12672
        assert b and "1.0% below your Buy 1 price ₹12,800/g" in b[0]
        assert len(st["buys"]) == 2

    def test_above_buy1_and_near_avg_does_not_trigger(self):
        st = one_buy(price=12700.0, last_check_date="2026-12-17", last_price=12990.0)
        _, msgs = run(12950.0, date(2026, 12, 18), st, avg_30d=13100.0)        # only 1.1% below avg
        assert not buys_in(msgs, 2)

    def test_three_pct_below_avg_triggers_buy2(self):
        st = one_buy(price=12650.0, last_check_date="2026-12-17", last_price=12700.0)
        _, msgs = run(12600.0, date(2026, 12, 18), st, avg_30d=13000.0)        # 3.1% below avg, <= Buy 1
        assert buys_in(msgs, 2) and "below its 30-day average" in buys_in(msgs, 2)[0]

    def test_deadline_28th(self):
        st, msgs = run(13300.0, date(2026, 12, 28), one_buy(last_check_date="2026-12-24", last_price=13290.0))
        b = buys_in(msgs, 2)
        assert b and b[0].startswith("⏰") and "Buy 2 deadline" in b[0]

    def test_both_done_then_quiet_status(self):
        st = one_buy()
        st["buys"].append({"date": "2026-12-20", "price": 12600.0, "reason": "below Buy 1"})
        st.update(last_check_date="2026-12-21", last_buy_date="2026-12-20")
        _, msgs = run(12000.0, date(2026, 12, 22), st)
        assert msgs == []           # both done, no average/zone: quiet

    def test_buy1_late_then_buy2_not_same_day(self):
        # Server was down until the 20th: Buy 1 fires (deadline passed), Buy 2 waits for another day
        st, msgs = run(12990.0, date(2026, 12, 20), base_state(last_check_date="2026-12-19"))
        assert buys_in(msgs, 1) and not buys_in(msgs, 2)
        st2, msgs2 = run(12990.0, date(2026, 12, 28), dict(st, last_check_date="2026-12-27"))
        assert buys_in(msgs2, 2)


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
        d = date(2026, 12, 4)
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
        _, msgs = run(12990.0, date(2026, 12, 31), one_buy(last_check_date="2026-12-30"))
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
        ok = ga.run_daily_check(simulated_price=12700.0, current_date=date(2026, 12, 4), simulated_avg=13200.0)
        assert ok is False and not f.exists()

    def test_state_saved_when_delivered(self, monkeypatch, tmp_path):
        f = tmp_path / "s.json"
        monkeypatch.setattr(ga, "load_state", lambda: base_state())
        monkeypatch.setattr(ga, "save_state", lambda s: f.write_text(json.dumps(s)))
        ok = ga.run_daily_check(simulated_price=12700.0, current_date=date(2026, 12, 4), simulated_avg=13200.0)
        assert ok is True and json.loads(f.read_text())["buys"][0]["price"] == 12700.0


# ---------------------------------------------------------------- timezone
class TestTimezone:
    def test_today_ist_fixed_offset(self):
        assert ga.today_ist() == datetime.now(timezone(timedelta(hours=5, minutes=30))).date()

    def test_ist_offset_constant(self):
        assert ga.IST.utcoffset(None) == timedelta(hours=5, minutes=30)



class TestBuyZones:
    """Messages only when gold enters a zone, moves to a stronger one, every 7 days in it, and once on leaving."""

    AVG = 12000.0

    def day(self, price, d, st):
        return run(price, d, st, avg_30d=self.AVG)

    def test_enter_stay_quiet_stronger_remind_exit(self):
        st = one_buy(price=11000.0, d="2026-12-01")              # Buy 1 done low; Buy 2 waits for <= 11,000
        st, m = self.day(11620.0, date(2026, 12, 7), st)         # 3.2% below avg: enters buy zone
        assert len(m) == 1 and m[0].startswith("🟢 GOLD BUY ZONE") and st["zone"] == "buy"
        st, m = self.day(11600.0, date(2026, 12, 8), st)         # still in zone: quiet
        assert m == []
        st, m = self.day(11400.0, date(2026, 12, 9), st)         # 5.0% below: stronger zone
        assert len(m) == 1 and m[0].startswith("🟢🟢 GOLD MOVED TO THE STRONG BUY ZONE")
        assert "Buy 2 of 2 (₹11,000) triggers at 22K ≤ ₹11,000/g" in m[0]
        st2, m2 = self.day(11380.0, date(2026, 12, 9), dict(st, buys=[{"date": "2026-12-01", "price": 11500.0,
                                                                    "reason": "x"}], zone_date=None, zone="buy",
                                                             zone_alert_level="buy", last_check_date="2026-12-08"))
        assert len(m2) == 1 and buys_in(m2, 2)                   # a buy instruction replaces the zone message
        st, m = self.day(11610.0, date(2026, 12, 10), st)        # back to buy level: no message
        assert m == [] and st["zone"] == "buy"
        st, m = self.day(11610.0, date(2026, 12, 16), st)        # 7 days after the last zone message: reminder
        assert len(m) == 1 and m[0].startswith("⏰ Reminder: gold still in the buy zone (since 07/12)")
        st, m = self.day(11900.0, date(2026, 12, 17), st)        # leaves: one short message, no price block
        assert m == ["⚪ Gold buy zone ended — 22K ₹11,900/g is only 0.8% below its 30-day average ₹12,000/g "
                     "(zone starts 3% below)."]
        st, m = self.day(11950.0, date(2026, 12, 18), st)
        assert m == [] and st.get("zone") is None

    def test_entering_with_buy1_pending_sends_only_the_buy(self):
        st, m = self.day(11600.0, date(2026, 12, 4), base_state())
        assert len(m) == 1 and buys_in(m, 1) and st["zone"] == "buy" and st["last_buy_alert_date"] == "2026-12-04"
        assert st["zone_event"] == {"date": "2026-12-04", "kind": "enter", "zone": "buy"}

    def test_same_day_rerun_no_repeat(self):
        st = one_buy(price=11500.0, d="2026-12-01")
        st, m = self.day(11620.0, date(2026, 12, 7), st)
        st2, m2 = self.day(11620.0, date(2026, 12, 7), st)
        assert len(m) == 1 and m2 == []

    def test_zone_survives_month_rollover(self):
        st = one_buy(price=11500.0, d="2026-11-02", month="2026-11")
        st["buys"].append({"date": "2026-11-20", "price": 11300.0, "reason": "below Buy 1"})
        st.update(zone="buy", zone_date="2026-11-30", zone_since="2026-11-27", zone_alert_date="2026-11-27",
                  zone_alert_level="buy")
        st, m = self.day(11600.0, date(2026, 12, 1), st)         # new month, still in zone: Buy 1 fires
        assert buys_in(m, 1) and st["zone_since"] == "2026-11-27"

    def test_deadline_due(self):
        assert ga.deadline_due({"month": "2026-12", "buys": []}, date(2026, 12, 15))
        assert not ga.deadline_due({"month": "2026-12", "buys": []}, date(2026, 12, 14))
        assert ga.deadline_due({"month": "2026-12", "buys": [{"price": 1}]}, date(2026, 12, 28))
        assert not ga.deadline_due({"month": "2026-12", "buys": [{"price": 1}, {"price": 1}]}, date(2026, 12, 28))
