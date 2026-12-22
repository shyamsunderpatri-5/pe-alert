"""Costs / tax model of the test-only momentum portfolio."""

from datetime import date

import pytest

from growth import alt_costs as ac


def test_tax_netting_and_exemption():
    assert ac._tax(100_000, 0) == pytest.approx(20_000)
    assert ac._tax(-50_000, 300_000) == pytest.approx(0.125 * (250_000 - 125_000))   # ST loss offsets LT gain
    assert ac._tax(100_000, -50_000) == pytest.approx(20_000)                         # LT loss does not offset ST gain
    assert ac._tax(0, 100_000) == 0                                                    # under the exemption


def test_sell_costs_and_short_term_tax():
    b = ac.Book(100_000, True, True)
    b.buy("A", 100_000, date(2024, 2, 29))
    assert b.pos["A"]["value"] == pytest.approx(99_800)
    b.cash = 0
    b.pos["A"]["value"] = 199_600                    # doubled
    b.sell("A", date(2024, 8, 31))                    # held 6 months -> STCG
    proceeds = 199_600 * 0.998
    assert b.cash == pytest.approx(proceeds - 0.2 * (proceeds - 100_000))


def row(d, sym, mom, rel):
    return {"date": d, "symbol": sym, "hard_ok": True, "mom": mom, "path": [[rel ** (k / 3), 1.0] for k in (1, 2, 3)]}


def test_simulate_without_costs_matches_gross_and_costs_reduce():
    rows = [row("2024-02-29", s, m, 1.1) for s, m in (("A", 3), ("B", 2), ("C", 1))] + \
           [row("2024-05-31", s, m, 1.1) for s, m in (("A", 3), ("B", 2), ("C", 1))]
    g = ac.simulate(rows, 2, 1000.0, False, False)["marks"]
    assert g[-1][1] == pytest.approx(1000 * 1.1 * 1.1)
    n = ac.simulate(rows, 2, 1000.0, True, True)["marks"]
    assert n[-1][1] < g[-1][1]
    m = ac.metrics(g)
    assert m["mdd"] == 0 and m["cagr"] > 0


def test_slippage_and_filter_reduce_and_restrict():
    rows = [row("2024-02-29", s, m, 1.1) | {"liq": l} for s, m, l in (("A", 3, 1e8), ("B", 2, 1e6), ("C", 1, 1e8))] + \
           [row("2024-05-31", s, m, 1.1) | {"liq": l} for s, m, l in (("A", 3, 1e8), ("B", 2, 1e6), ("C", 1, 1e8))]
    plain = ac.simulate(rows, 2, 1000.0, True, False)["marks"][-1][1]
    slipped = ac.simulate(rows, 2, 1000.0, True, False, slip=0.01)["marks"][-1][1]
    assert slipped < plain
    only = ac.simulate(rows, 2, 1000.0, False, False, pred=lambda r: r["liq"] >= 1e8)["marks"][-1][1]
    assert only == pytest.approx(1000 * 1.1 * 1.1)
