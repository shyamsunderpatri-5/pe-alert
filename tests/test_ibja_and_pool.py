"""Tests for the IBJA India gold rate parser, shop-gram message block, and the PE carry-forward pool."""

import sys
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "GE"))
sys.path.insert(0, str(ROOT / "src"))

import gold_alert as ga  # noqa: E402
import pool  # noqa: E402

FIXTURE = (Path(__file__).parent / "fixtures_ibja.html").read_text(encoding="utf-8")


class TestIbja:
    def test_parse_am_pm_tables_per_gram(self):
        r = ga.parse_ibja_html(FIXTURE)
        assert r["am"][date(2026, 11, 27)] == (12531.6, 11478.9)   # 125316 / 10, 114789 / 10
        assert r["pm"][date(2026, 11, 27)] == (12629.9, 11569.0)
        assert date(2026, 11, 25) in r["am"]

    def test_today_not_published_returns_none(self):
        r = ga.parse_ibja_html(FIXTURE)
        assert ga.ibja_today(r, date(2026, 11, 30)) is None

    def test_today_with_previous_day(self):
        r = ga.parse_ibja_html(FIXTURE)
        p24, p22, prev = ga.ibja_today(r, date(2026, 11, 27))
        assert (p24, p22) == (12531.6, 11478.9)
        assert prev == (date(2026, 11, 26), 11265.2)

    def test_garbage_page(self):
        assert ga.parse_ibja_html("<html>nothing</html>") == {"am": {}, "pm": {}}


class TestPriceBlock:
    def test_shop_grams_for_two_accounts(self):
        b = ga.format_price_block(11000.0, 12000.0, date(2026, 12, 1), [11000, 11000])
        assert "22K ₹11,000/g | 24K ₹12,000/g" in b
        assert "₹11,000 → 1.000 g · ₹11,000 → 1.000 g · total ₹22,000 → 2.000 g" in b
        assert "01 Dec 2026" in b

    def test_block_appended_to_alerts_not_summary(self):
        st = {"month": "2026-11", "month_high": 12000.0, "month_low": 11500.0, "bought_price": None,
              "alerts_sent": ["start_of_month"], "last_price": 11900.0, "last_check_date": "2026-11-09"}
        _, msgs = ga.process_gold_price(11700.0, current_date=date(2026, 11, 10), state=st,
                                        price_24k=12770.0, rate_date=date(2026, 11, 10),
                                        shop_accounts=[11000, 11000])
        assert msgs[0].startswith("BUY ALERT") and "🏪 Shop (22K): ₹11,000 → 0.940 g" in msgs[0]
        old = dict(st, month="2026-10")
        _, msgs = ga.process_gold_price(11700.0, current_date=date(2026, 11, 2), state=old, shop_accounts=[11000])
        summary = [m for m in msgs if m.startswith("Gold month over")]
        assert summary and "🏪" not in summary[0]


class TestPool:
    def test_first_month_starts_with_monthly_amount(self):
        p = pool.accrue({}, date(2026, 12, 3), 10000)
        assert p == {"month": "2026-12", "balance": 10000}

    def test_same_month_no_double_add(self):
        p = pool.accrue({"month": "2026-12", "balance": 10000}, date(2026, 12, 20), 10000)
        assert p["balance"] == 10000

    def test_carry_forward_across_months(self):
        p = pool.accrue({"month": "2026-11", "balance": 5000}, date(2026, 12, 1), 10000)
        assert p["balance"] == 15000
        p = pool.accrue(p, date(2027, 2, 2), 10000)          # Jan + Feb skipped runs still counted
        assert p["balance"] == 35000 and p["month"] == "2027-02"

    def test_plan_tiers(self):
        assert pool.plan(35000, "MILD_VALUE") == (17500, 17500)
        assert pool.plan(15050, "MILD_VALUE") == (7500, 7550)   # rounded down to ₹100
        assert pool.plan(17500, "DEEP_VALUE") == (17500, 0)
        assert pool.plan(17500, "FAIR_VALUE") == (0, 17500)

    def test_spend(self):
        p = pool.spend({"month": "2026-12", "balance": 15000}, 7500, date(2026, 12, 9))
        assert p["balance"] == 7500 and p["last_invest"] == {"date": "2026-12-09", "amount": 7500}

    def test_indian_grouping(self):
        assert pool.inr(150000) == "1,50,000" and pool.inr(10000) == "10,000" and pool.inr(500) == "500"
