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

    def test_lagging_history_table_uses_today_box(self):
        # Real page from 2026-12-01 18:00: history tables end 30 Nov, today box has 1 Dec.
        page = (Path(__file__).parent / "fixtures_ibja_lagging.html").read_text(encoding="utf-8")
        r = ga.parse_ibja_html(page)
        assert r["am"][date(2026, 12, 1)] == (12400.6, 11358.9)
        assert r["pm"][date(2026, 12, 1)] == (12527.1, 11474.8)
        p24, p22, prev = ga.ibja_today(r, date(2026, 12, 1))
        assert (p24, p22) == (12400.6, 11358.9)
        assert prev[0] == date(2026, 11, 30)

    def test_30_day_average_from_chart_spans_months(self):
        page = (Path(__file__).parent / "fixtures_ibja_lagging.html").read_text(encoding="utf-8")
        r = ga.parse_ibja_html(page)
        r["chart"] = ga.parse_ibja_chart(page)
        assert r["chart"][date(2026, 11, 25)] == 11087.1
        avg = ga.avg_22k_30d(r, date(2026, 12, 1))            # 1-30 Nov, today excluded
        assert 12000 < avg < 12600
        assert ga.avg_22k_30d({"am": {}, "pm": {}}, date(2026, 12, 1)) is None

    @staticmethod
    def _noon_page():
        """1 Dec page as seen at 12:05 PM: chart still ends 30 Nov, box has AM only."""
        import re
        page = (Path(__file__).parent / "fixtures_ibja_lagging.html").read_text(encoding="utf-8")
        page = page.replace(",&quot;01/12/2026&quot;]", "]").replace(",125271]", "]").replace(",114748]", "]")
        page = re.sub(r'(id="lbl\w+_PM">)[\d,]+', r"\1", page)
        return page

    def test_noon_box_used_when_chart_not_yet_updated(self):
        # Regression: alerts missed on 1 & 2 Dec because the chart only gets today's point in the evening.
        page = self._noon_page()
        assert ga.parse_ibja_chart(page) and max(ga.parse_ibja_chart(page)) == date(2026, 11, 30)
        r = ga.parse_ibja_html(page, today=date(2026, 12, 1))
        assert r["am"][date(2026, 12, 1)] == (12400.6, 11358.9)
        assert date(2026, 12, 1) not in r["pm"]
        assert ga.ibja_today(r, date(2026, 12, 1))[1] == 11358.9
        assert date(2026, 12, 1) not in ga.parse_ibja_html(page)["am"]  # no date given -> not trusted

    def test_stale_box_from_yesterday_ignored(self):
        # Box still shows 1 Dec (AM+PM, chart ends 1 Dec) when we check on 2 Dec -> not today's rate.
        page = (Path(__file__).parent / "fixtures_ibja_lagging.html").read_text(encoding="utf-8")
        r = ga.parse_ibja_html(page, today=date(2026, 12, 2))
        assert date(2026, 12, 2) not in r["am"]
        assert r["am"][date(2026, 12, 1)] == (12400.6, 11358.9)

    def test_today_box_ignored_when_chart_disagrees(self):
        page = (Path(__file__).parent / "fixtures_ibja_lagging.html").read_text(encoding="utf-8")
        page = page.replace('id="lblGold999_AM">124006', 'id="lblGold999_AM">999999') \
                   .replace('id="lblGold999_PM">125271', 'id="lblGold999_PM">999998')
        assert date(2026, 12, 1) not in ga.parse_ibja_html(page)["am"]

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
                                        shop_accounts=[11000, 11000], avg_30d=12200.0)
        assert msgs[0].startswith("🟢 GOLD BUY 1 of 2") and "🏪 Shop (22K): ₹11,000 → 0.940 g" in msgs[0]
        old = dict(st, month="2026-10")
        _, msgs = ga.process_gold_price(11700.0, current_date=date(2026, 11, 2), state=old, shop_accounts=[11000])
        summary = [m for m in msgs if m.startswith("Gold month over")]
        assert summary and "🏪" not in summary[0]


class TestInvestPercent:
    def test_ladder(self):
        assert pool.invest_percent(6.9) == 0
        assert pool.invest_percent(7.0) == 25
        assert pool.invest_percent(10.2) == 40
        assert pool.invest_percent(12.0) == 60
        assert pool.invest_percent(14.99) == 80
        assert pool.invest_percent(15.0) == 100 and pool.invest_percent(22.0) == 100

    def test_ladder_text(self):
        assert pool.ladder_text() == "7–9% → 25%, 9–11% → 40%, 11–13% → 60%, 13–15% → 80%, 15%+ → 100%"

    def test_indian_grouping(self):
        assert pool.inr(150000) == "1,50,000" and pool.inr(10000) == "10,000" and pool.inr(500) == "500"


class TestPeMessage:
    def _r(self, pe, disc, tier, trig):
        from models import EvalResult
        return EvalResult(date(2026, 12, 4), "NIFTY 500", pe, 23.0, 5, trig, disc, tier, "Fairly valued.", 0, [])

    def test_buy_alert_gives_percent_and_examples(self):
        import main
        m = main._build_message(self._r(20.65, 10.2, "MILD_VALUE", True), True, monthly_amount=10000)
        assert "INVEST 40% of your remaining PE money" in m
        assert "₹10,000 → ₹4,000 · ₹20,000 → ₹8,000 · ₹30,000 → ₹12,000" in m
        assert "Parag Parikh Flexi Cap Fund - Direct Growth" in m and "not SIP" in m
        assert "PE falls to 20.34 or lower" in m

    def test_in_zone_but_not_lower(self):
        import main
        m = main._build_message(self._r(20.9, 9.1, "MILD_VALUE", True), False, monthly_amount=10000,
                                last_alert_pe=20.65, last_alert_date="2026-12-02")
        assert "DO NOT INVEST TODAY" in m and "PE 20.65 on 2026-12-02" in m and "PE ≤ 20.34" in m

    def test_not_in_zone(self):
        import main
        m = main._build_message(self._r(23.5, -2.1, "FAIR_VALUE", False), False, monthly_amount=10000)
        assert "DO NOT INVEST TODAY" in m and "carries forward (+₹10,000 next month)" in m


class TestGoodreturnsFallback:
    """Backup source when IBJA hasn't published by the last cron run (2:35 PM)."""

    @staticmethod
    def _gr():
        page = (Path(__file__).parent / "fixtures_goodreturns.html").read_text(encoding="utf-8")
        return ga.parse_goodreturns_html(page)

    def test_parses_last_10_days(self):
        gr = self._gr()
        assert len(gr) == 10
        assert gr[date(2026, 12, 3)] == (12670.0, 11614.0)
        assert gr[date(2026, 12, 1)] == (12731.0, 11670.0)
        assert ga.parse_goodreturns_html("<html>nothing</html>") == {}

    def test_scaled_to_ibja_level(self):
        gr = self._gr()
        rates = {"am": {date(2026, 12, 1): (12400.6, 11358.9)}, "pm": {}, "chart": {date(2026, 11, 30): 11462.0}}
        ratio = ga.ibja_ratio(gr, rates)
        assert abs(ratio - 11670.0 / 11358.9) < 1e-9          # latest common day, AM preferred
        p24, p22, prev = ga.goodreturns_today(gr, date(2026, 12, 3), ratio)
        assert abs(p22 - 11614.0 / ratio) < 0.01
        assert prev[0] == date(2026, 12, 2)
        assert ga.goodreturns_today(gr, date(2026, 12, 4), ratio) is None
        assert ga.ibja_ratio(gr, None) is None
        assert ga.ibja_ratio(gr, {"am": {date(2026, 12, 1): (2.0, 1.0)}}) is None  # absurd ratio rejected

    def _setup(self, monkeypatch, ibja, gr, state=None):
        sent, saved = [], {}
        monkeypatch.setattr(ga, "load_state", lambda: dict(state or {}))
        monkeypatch.setattr(ga, "save_state", lambda s: saved.update(s))
        monkeypatch.setattr(ga, "send_telegram", lambda m: sent.append(m) or True)
        monkeypatch.setattr(ga, "fetch_ibja_rates", ibja)
        monkeypatch.setattr(ga, "fetch_goodreturns", gr)
        return sent, saved

    def test_last_run_uses_goodreturns_when_ibja_missing(self, monkeypatch):
        rates = {"am": {date(2026, 12, 1): (12400.6, 11358.9)}, "pm": {}, "chart": {}}
        sent, saved = self._setup(monkeypatch, lambda **k: rates, self._gr)
        assert ga.run_daily_check(current_date=date(2026, 12, 3), force_fallback=True)
        assert sent and "Goodreturns" in sent[0]
        assert saved["month"] == "2026-12"

    def test_before_last_run_waits_for_ibja(self, monkeypatch):
        rates = {"am": {}, "pm": {}, "chart": {}}
        boom = lambda: (_ for _ in ()).throw(AssertionError("must not call Goodreturns yet"))
        sent, saved = self._setup(monkeypatch, lambda **k: rates, boom)
        assert ga.run_daily_check(current_date=date(2026, 12, 3)) is True
        assert not sent and not saved

    def test_ibja_down_uses_stored_ratio(self, monkeypatch):
        def down(**k):
            raise RuntimeError("IBJA down")
        sent, saved = self._setup(monkeypatch, down, self._gr, {"gr_ratio": 1.025})
        assert ga.run_daily_check(current_date=date(2026, 12, 3), force_fallback=True)
        assert sent and "Goodreturns" in sent[0] and f"{round(11614 / 1.025):,}" in sent[0]

    def test_both_down_sends_warning_once(self, monkeypatch):
        def down(**k):
            raise RuntimeError("down")
        sent, saved = self._setup(monkeypatch, down, lambda: {})
        assert ga.run_daily_check(current_date=date(2026, 12, 3), force_fallback=True)
        assert len(sent) == 1 and "No gold rate today" in sent[0]
        assert saved["no_rate_notified"] == "2026-12-03"
