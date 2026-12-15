"""Tests for the IBJA India gold rate parser, shop-gram message block, and the PE carry-forward pool."""

import sys
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "GE"))
sys.path.insert(0, str(ROOT / "src"))

import gold_alert as ga  # noqa: E402
import pool  # noqa: E402

PDF_TEXT = (Path(__file__).parent / "fixtures_ibja_30days.txt").read_text(encoding="utf-8")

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

    def test_30_day_average_uses_official_am_rates_only(self):
        pdf = ga.parse_ibja_pdf_text(PDF_TEXT)
        avg = ga.avg_22k_30d(pdf["am"], date(2026, 12, 3))     # 3 Nov - 2 Dec AM (20 trading days), today excluded
        am = [v[1] for d, v in pdf["am"].items() if date(2026, 11, 3) <= d < date(2026, 12, 3)]
        assert len(am) == 20 and avg == round(sum(am) / len(am), 2)
        pm = [v[1] for d, v in pdf["pm"].items() if date(2026, 11, 3) <= d < date(2026, 12, 3)]
        assert avg != round(sum(pm) / len(pm), 2)               # PM rates are not mixed in
        assert ga.avg_22k_30d({}, date(2026, 12, 3)) is None
        few = {d: v for d, v in list(pdf["am"].items())[:5]}
        assert ga.avg_22k_30d(few, date(2026, 12, 3)) is None   # < 15 trading days -> no average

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
        old = dict(st, month="2026-10", buys=[])               # missed buys: short warning, no price block
        _, msgs = ga.process_gold_price(11700.0, current_date=date(2026, 11, 2), state=old, shop_accounts=[11000])
        warn = [m for m in msgs if m.startswith("⚠️")]
        assert warn and "🏪" not in warn[0]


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
        assert "Next alert:* only if PE reaches 20.47 or lower (11% below median → invest 60%)." in m

    def test_custom_header_and_deepest_level(self):
        import main
        m = main._build_message(self._r(19.5, 15.2, "DEEP_VALUE", True), True, header="⏰ *REMINDER*")
        assert m.startswith("⏰ *REMINDER* (2026-12-04)") and "INVEST 100%" in m and "none — PE is at the deepest level" in m


class TestIbjaPdf:
    """IBJA's official 30-day PDF (text as extracted by pypdf on 3 Dec 2026, ~3 PM)."""

    def test_parses_am_pm_per_gram(self):
        r = ga.parse_ibja_pdf_text(PDF_TEXT)
        assert r["am"][date(2026, 12, 2)] == (12399.6, 11358.0)
        assert r["pm"][date(2026, 12, 2)] == (12493.3, 11443.9)
        assert r["am"][date(2026, 12, 1)] == (12400.6, 11358.9)   # matches the home page box
        assert r["pm"][date(2026, 12, 1)] == (12527.1, 11474.8)

    def test_today_am_only_row(self):
        r = ga.parse_ibja_pdf_text(PDF_TEXT)
        assert r["am"][date(2026, 12, 3)] == (12602.5, 11543.9)   # = the 3 Dec alert price
        assert date(2026, 12, 3) not in r["pm"]

    def test_missing_pm_dash_and_holidays_and_weekends(self):
        r = ga.parse_ibja_pdf_text(PDF_TEXT)
        assert r["am"][date(2026, 11, 10)][1] == 13045.7 and date(2026, 11, 10) not in r["pm"]
        assert r["holidays"] == {date(2026, 11, 24), date(2026, 11, 9)}
        assert date(2026, 11, 29) not in r["am"]                  # SUN
        assert ga.parse_ibja_pdf_text("garbage") == {"am": {}, "pm": {}, "holidays": set()}

    def test_dec_2026_layout_no_space_after_date(self):
        # pypdf text of the 15 Dec 2026 PDF: the date runs into the first rate, no thousands separators
        text = ("10 Gms 10 Gms 10 Gms 10 Gms 10 Gms 10 Gms 10 Gms 10 Gms 10 Gms 10 Gms 1 Kg 1 Kg\n"
                "15-Dec-26125956 125452 115376 94467 73684 148001\n"
                "14-Dec-26126178 125780 125673 125276 115579 115214 94634 94335 73814 73581 149999 148282\n"
                "13-Dec-26 SUN\n12-Dec-26 SAT\n"
                "11-Dec-26125145 127241 124644 126732 114633 116553 93859 95431 73210 74436 148788 152967\n")
        r = ga.parse_ibja_pdf_text(text)
        assert r["am"][date(2026, 12, 15)] == (12595.6, 11537.6) and date(2026, 12, 15) not in r["pm"]
        assert r["am"][date(2026, 12, 14)] == (12617.8, 11557.9)     # = the home-page AM rate of 14 Dec
        assert r["pm"][date(2026, 12, 14)] == (12578.0, 11521.4)
        assert r["am"][date(2026, 12, 11)] == (12514.5, 11463.3)
        assert date(2026, 12, 13) not in r["am"] and len(r["am"]) == 3

    def test_pdf_link_found(self):
        page = '<a href="../UploadedFiles/30DaysPdf/Pdf_1_2026 Daily Opening and Closing Market Rate.pdf">x</a>'
        assert ga._ibja_pdf_url(page) == ("https://ibjarates.com/UploadedFiles/30DaysPdf/"
                                          "Pdf_1_2026%20Daily%20Opening%20and%20Closing%20Market%20Rate.pdf")
        assert ga._ibja_pdf_url("<html></html>") is None


class TestAmHistory:
    def test_saved_in_state_and_used_when_pdf_missing(self):
        pdf = ga.parse_ibja_pdf_text(PDF_TEXT)
        st: dict = {}
        ga.merge_am_history(st, {"am": pdf["am"]}, date(2026, 12, 3))
        assert st["am_history"]["2026-12-02"] == 11358.0
        # next day the PDF fails: only the page's few days come in, the saved history fills the rest
        hist = ga.merge_am_history(st, {"am": {date(2026, 12, 4): (12500.0, 11450.0)}}, date(2026, 12, 4))
        assert ga.avg_22k_30d(hist, date(2026, 12, 4)) is not None

    def test_old_entries_pruned(self):
        st = {"am_history": {"2026-08-01": 10000.0, "2026-12-01": 11358.9}}
        ga.merge_am_history(st, {}, date(2026, 12, 3))
        assert list(st["am_history"]) == ["2026-12-01"]


class TestTrigger:
    def test_buy1_is_3pct_below_avg(self):
        lvl, why = ga.next_buy_trigger([], 12000.0)
        assert lvl == 11640.0 and "3% below 30-day avg" in why

    def test_buy2_takes_higher_of_the_two_rules(self):
        b = [{"price": 11474.8}]
        assert ga.next_buy_trigger(b, 12000.0)[0] == 11474.8          # avg x 0.97 above Buy 1 -> Buy 1
        assert abs(ga.next_buy_trigger(b, 11600.0)[0] - 11360.052) < 1e-6   # 1% below Buy 1 is higher
        assert abs(ga.next_buy_trigger(b, None)[0] - 11360.052) < 1e-6


class TestNoEstimates:
    """No official IBJA AM rate -> no buy decision and one notice; never a guessed price."""

    def _setup(self, monkeypatch, ibja, state=None):
        sent, saved = [], {}
        monkeypatch.setattr(ga, "load_state", lambda: dict(state or {}))
        monkeypatch.setattr(ga, "save_state", lambda s: saved.update(s))
        monkeypatch.setattr(ga, "send_telegram", lambda m: sent.append(m) or True)
        monkeypatch.setattr(ga, "fetch_ibja_rates", ibja)
        return sent, saved

    def test_before_last_run_waits_quietly(self, monkeypatch):
        sent, saved = self._setup(monkeypatch, lambda **k: {"am": {}, "pm": {}, "holidays": set()})
        assert ga.run_daily_check(current_date=date(2026, 12, 3)) is True
        assert not sent and not saved

    def test_last_run_sends_no_rate_notice_once(self, monkeypatch):
        rates = {"am": {date(2026, 12, 2): (12399.6, 11358.0)}, "pm": {}, "holidays": set()}
        sent, saved = self._setup(monkeypatch, lambda **k: rates)
        assert ga.run_daily_check(current_date=date(2026, 12, 3), force_last_run=True)
        assert ga.run_daily_check(current_date=date(2026, 12, 15), force_last_run=True)   # even on a deadline day
        assert sent == []                                          # no "no rate" messages any more

    def test_holiday_notice_right_away(self, monkeypatch):
        rates = {"am": {}, "pm": {}, "holidays": {date(2026, 11, 24)}}
        sent, _ = self._setup(monkeypatch, lambda **k: rates)
        ga.run_daily_check(current_date=date(2026, 11, 24))
        assert sent == []

    def test_site_down_on_last_run(self, monkeypatch):
        def down(**k):
            raise RuntimeError("IBJA down")
        sent, _ = self._setup(monkeypatch, down)
        import pytest
        with pytest.raises(RuntimeError):
            ga.run_daily_check(current_date=date(2026, 12, 3), force_last_run=True)
        assert len(sent) == 1 and "could not be reached" in sent[0]

    def test_alert_uses_official_am_and_am_only_average(self, monkeypatch):
        pdf = ga.parse_ibja_pdf_text(PDF_TEXT)
        rates = {"am": pdf["am"], "pm": pdf["pm"], "holidays": pdf["holidays"], "pdf_ok": True}
        st = {"month": "2026-12", "buys": [{"date": "2026-12-01", "price": 11474.8, "reason": "x"}],
              "alerts_sent": ["start_of_month"], "month_high": 11358.9, "month_low": 11358.9,
              "last_price": 11358.0, "last_check_date": "2026-12-02"}
        sent, saved = self._setup(monkeypatch, lambda **k: rates, st)
        assert ga.run_daily_check(current_date=date(2026, 12, 3))
        assert saved["last_price"] == 11543.9
        assert saved["avg_30d"] == ga.avg_22k_30d(pdf["am"], date(2026, 12, 3))
        assert sent == []          # no buy due (Buy 2 waits below Buy 1): silent
        st0 = dict(st, buys=[])                                     # same day with Buy 1 pending: buy message
        sent2, _ = self._setup(monkeypatch, lambda **k: rates, st0)
        assert ga.run_daily_check(current_date=date(2026, 12, 3))
        assert "IBJA AM, 03 Dec 2026" in sent2[0] and "Goodreturns" not in sent2[0]
