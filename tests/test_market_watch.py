"""Tests for the Khazana / market / GOLDBEES observation log and the live extras in gold messages."""

import json
import sys
from datetime import date, datetime
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "GE"))

import gold_alert as ga  # noqa: E402
import market_watch as mw  # noqa: E402

KHAZANA_PAGE = """<div class="ticker"><span>GOLD - 22KT:</span> <b>&#8377;11,655.00/gm</b>
<span>GOLD - 24KT:</span> <b>&#8377;12,716.00/gm</b><span>GOLD - 18KT:</span> &#8377;9,536.00
<span>SILVER:</span> &#8377;158.00</div>"""

YAHOO = {"chart": {"result": [{"meta": {"regularMarketPrice": 102.56, "chartPreviousClose": 102.42,
                                         "regularMarketTime": 1796378400}}]}}


class TestKhazanaParser:
    def test_ticker_rates(self):
        assert mw.parse_khazana_html(KHAZANA_PAGE) == {"22k": 11655.0, "24k": 12716.0}

    def test_layout_change_raises(self):
        with pytest.raises(ValueError):
            mw.parse_khazana_html("<html>no rates</html>")

    def test_absurd_value_rejected(self):
        with pytest.raises(ValueError):
            mw.parse_khazana_html("GOLD - 22KT: ₹11.00/gm")


RETAIL_PAGE = ('<span id="24K-price" class="x">&#x20b9;12,715</span> '
               '<span id="22K-price">&#x20b9;11,655</span><span id="18K-price">&#x20b9;9,536</span>')


class TestRetail:
    def test_parse(self):
        assert mw.parse_retail_html(RETAIL_PAGE) == {"22k": 11655.0, "24k": 12715.0}

    def test_missing(self):
        with pytest.raises(ValueError):
            mw.parse_retail_html("<html></html>")


class TestGoldbees:
    def test_parse(self):
        gb = mw.parse_goldbees_json(YAHOO)
        assert gb["price"] == 102.56 and gb["prev_close"] == 102.42
        assert gb["time"].endswith("+05:30")

    def test_out_of_range(self):
        bad = json.loads(json.dumps(YAHOO))
        bad["chart"]["result"][0]["meta"]["regularMarketPrice"] = 0
        with pytest.raises(ValueError):
            mw.parse_goldbees_json(bad)


class TestIbjaLatest:
    def test_pm_beats_am_same_day_and_newest_day_wins(self):
        rates = {"am": {date(2026, 12, 3): (12602.5, 11543.9), date(2026, 12, 4): (12524.2, 11472.2)},
                 "pm": {date(2026, 12, 3): (12769.5, 11696.9), date(2026, 12, 4): (12574.7, 11518.4)}}
        assert mw.latest_ibja(rates) == {"date": "2026-12-04", "session": "PM", "22k": 11518.4, "24k": 12574.7}
        del rates["pm"][date(2026, 12, 4)]
        assert mw.latest_ibja(rates)["session"] == "AM"

    def test_empty(self):
        with pytest.raises(ValueError):
            mw.latest_ibja({"am": {}, "pm": {}})


class TestObserve:
    def test_row_and_gap(self, monkeypatch):
        monkeypatch.setattr(mw, "fetch_khazana", lambda: {"22k": 11655.0, "24k": 12716.0})
        monkeypatch.setattr(ga, "fetch_usd_gold_oz", lambda: 3734.01)
        monkeypatch.setattr(ga, "fetch_usd_inr_rate", lambda: 93.0873)
        monkeypatch.setattr(mw, "fetch_goldbees", lambda: {"price": 102.56, "prev_close": 102.42, "time": None})
        monkeypatch.setattr(mw, "fetch_ibja_latest", lambda today=None: {
            "date": "2026-12-04", "session": "PM", "22k": 11518.4, "24k": 12574.7})
        monkeypatch.setattr(mw, "fetch_retail", lambda: {"22k": 11655.0, "24k": 12715.0})
        r = mw.observe(datetime(2026, 12, 4, 20, 12, tzinfo=ga.IST))
        assert r["ibja_session"] == "PM" and r["ibja_22k_gst"] == round(11518.4 * 1.03, 2)
        assert r["retail_22k"] == 11655.0 and r["gap_retail_pct"] == 0.0
        assert r["gap_ibja_pct"] == round((11655 / (11518.4 * 1.03) - 1) * 100, 2)
        assert r["ts"] == "2026-12-04T20:12+05:30"
        assert r["khazana_22k"] == 11655.0 and r["goldbees"] == 102.56
        assert abs(r["implied_22k"] - r["spot_22k"] * 1.15 * 1.03) < 0.02
        assert r["gap_pct"] < -3                      # Khazana lagging an evening rally

    def test_one_source_failing_is_recorded_not_guessed(self, monkeypatch):
        def boom():
            raise ValueError("down")
        monkeypatch.setattr(mw, "fetch_khazana", boom)
        monkeypatch.setattr(ga, "fetch_usd_gold_oz", lambda: 3700.0)
        monkeypatch.setattr(ga, "fetch_usd_inr_rate", lambda: 93.0)
        monkeypatch.setattr(mw, "fetch_goldbees", boom)
        monkeypatch.setattr(mw, "fetch_ibja_latest", lambda today=None: boom())
        monkeypatch.setattr(mw, "fetch_retail", boom)
        r = mw.observe()
        assert "khazana_22k" not in r and "gap_pct" not in r
        assert r["khazana_err"] == "down" and r["goldbees_err"] == "down" and r["xau"] == 3700.0

    def test_append_and_load(self, tmp_path):
        f = tmp_path / "w.jsonl"
        mw.append_row({"ts": "2026-12-04T10:00+05:30", "khazana_22k": 1.0}, f)
        mw.append_row({"ts": "2026-12-04T10:15+05:30", "khazana_22k": 2.0}, f)
        f.write_text(f.read_text(encoding="utf-8") + "garbage\n", encoding="utf-8")
        assert [r["khazana_22k"] for r in mw.load_rows(f)] == [1.0, 2.0]


class TestReport:
    def test_changes_and_gaps(self):
        rows = [
            {"ts": "2026-12-04T10:45+05:30", "khazana_22k": 11910.0, "retail_22k": 11910.0, "gap_pct": 0.5,
             "gap_retail_pct": 0.0},
            {"ts": "2026-12-04T12:30+05:30", "khazana_22k": 11800.0, "retail_22k": 11910.0, "gap_pct": 0.1,
             "gap_retail_pct": -0.92},
            {"ts": "2026-12-04T20:00+05:30", "khazana_22k": 11655.0, "retail_22k": 11655.0, "gap_pct": -3.9,
             "gap_retail_pct": 0.0},
            {"ts": "2026-12-04T20:15+05:30", "khazana_err": "x"},
        ]
        out = mw.report(rows, now=datetime(2026, 12, 5, 9, 0, tzinfo=ga.IST))
        assert "Khazana 22K changed 2 times" in out
        assert "Goodreturns) 22K changed 1 times" in out
        assert "same in 2 of 3 checks" in out
        assert "12-04 12:30  ₹11,910 → ₹11,800" in out
        assert "≥1% below the market (pay-now chances): 1" in out
        assert "khazana 1" in out

    def test_empty(self):
        assert mw.report([]) == "No observations yet."


class TestPriceBlockExtras:
    def test_khazana_and_goldbees_lines(self):
        b = ga.format_price_block(11472.0, 12524.0, date(2026, 12, 4), [11000, 11000],
                                  market={"khazana_22k": 11655.0,
                                          "goldbees": {"price": 102.56, "prev_close": 102.42}})
        assert "🏪 Khazana app now: 22K ₹11,655/g (GST incl.)" in b
        assert "₹11,000 → 0.944 g" in b                       # grams at Khazana's real rate
        assert "📈 GOLDBEES ₹102.56 (+0.1% vs prev close)" in b

    def test_without_extras_unchanged(self):
        b = ga.format_price_block(11000.0, 12000.0, date(2026, 12, 1), [11000, 11000])
        assert "Khazana" not in b and "📈 Gold ETF: buy before 3:30 PM today." in b
