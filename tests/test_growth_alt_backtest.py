"""Test-only alternative strategies: streak counting, momentum, month marks, drawdown."""

from datetime import date

from growth import alt_backtest as ab


def ann(year, rev, eps, pat=None):
    return {"months": 12, "start": f"{year - 1}-04-01", "end": f"{year}-03-31", "filed": f"{year}-05-20",
            "revenue": rev, "eps": eps, "pat": pat if pat is not None else eps * 100}


def test_streak_counts_consecutive_years_and_breaks_on_a_miss():
    v = {"periods": [ann(2019, 100, 1), ann(2020, 120, 1.2), ann(2021, 100, 1.5), ann(2022, 130, 2.0),
                     ann(2023, 160, 2.6)]}
    px = [("2018-01-01", 10.0, 1.0), ("2023-06-01", 10.0, 1.0)]
    assert ab.streak(v, px, px, date(2023, 6, 30)) == 2        # 2021 revenue fell: streak is 2022, 2023
    v["periods"][2:] = [ann(2021, 150, 1.5), ann(2022, 200, 2.0), ann(2023, 260, 2.6)]
    assert ab.streak(v, px, px, date(2023, 6, 30)) == 4


def test_streak_needs_eps_growth_too_and_a_fresh_filing():
    v = {"periods": [ann(2022, 100, 1), ann(2023, 130, 1.1)]}
    px = [("2018-01-01", 10.0, 1.0), ("2023-06-01", 10.0, 1.0)]
    assert ab.streak(v, px, px, date(2023, 6, 30)) == 0        # revenue +30% but EPS +10%
    v = {"periods": [ann(2022, 100, 1), ann(2023, 130, 1.5)]}
    assert ab.streak(v, px, px, date(2023, 6, 30)) == 1
    assert ab.streak(v, px, px, date(2025, 6, 30)) == 0        # latest annual older than 18 months


def test_month_marks_and_drawdown():
    assert ab._month_end(date(2024, 11, 30), 3) == date(2025, 2, 28)
    assert ab._mdd([1, 2, 1, 3]) == -50.0
    assert ab._cagr([1.0, 1.0, 1.21], 24) - 10 < 1e-9


def test_flag_top_decile_and_combo():
    rows = [{"date": "2024-02-29", "hard_ok": True, "mom": float(i), "streak": 5, "ocf_pos": True, "val_ok": True}
            for i in range(20)]
    ab.flag(rows)
    assert sum(r["s_mom"] for r in rows) == 2 and rows[19]["s_mom"]
    assert rows[0]["s_c5"] and not rows[0]["s_c10"] and not rows[0]["s_c5m"] and rows[5]["s_c5m"]
