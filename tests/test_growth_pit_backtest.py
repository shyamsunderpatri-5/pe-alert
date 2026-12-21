"""Point-in-time backtest pieces on synthetic data: split/bonus-adjusted prices, the pool (delisted stocks in,
illiquid out), universe-average excess, once-per-year counting, component IC, walk-forward gate."""

import random
from datetime import date, timedelta

from growth import bt_analysis as ba
from growth import pit_universe, store
from growth.config import load_config

CFG = load_config(with_approved=False)


def _days(start: date, n: int):
    d, out = start, []
    while len(out) < n:
        if d.weekday() < 5:
            out.append(d)
        d += timedelta(days=1)
    return out


def _write(sym, closes, start=date(2019, 1, 1), value=5e7, prev=None):
    for i, (d, c) in enumerate(zip(_days(start, len(closes)), closes)):
        row = (c, value) if prev is None else (c, value, prev[i])
        store.append_prices("IN", d, {sym: row}, force=True)


def _corp(actions):
    store.save_json("prices/IN/_corp_actions.json", {"months": [], "actions": actions})


def test_bonus_adjusted_prices_point_in_time():
    # 1:1 bonus on day 3 (NSE corporate actions): close halves; NSE's previous close is NOT adjusted (100)
    _write("BON", [100, 100, 51, 52], prev=[None, 100, 100, 51])
    ex = _days(date(2019, 1, 1), 3)[2].isoformat()
    _corp({"BON": [[ex, 2.0]]})
    raw = store.load_prices("IN", "BON")
    adj = store.load_prices("IN", "BON", adjusted=True)
    assert [c for _d, c, _v in raw] == [100, 100, 51, 52]
    assert [round(c, 2) for _d, c, _v in adj] == [50, 50, 51, 52]   # no fake -49% return
    d2 = date.fromisoformat(raw[1][0])
    assert [c for _d, c, _v in store.load_prices("IN", "BON", d2, adjusted=True)] == [100, 100]  # ex-date not known yet


def test_prev_close_jumps_without_a_corporate_action_are_ignored():
    # e.g. the day after a special weekend session (Budget day, Muhurat) that the stored prices lack
    _write("NOADJ", [100, 101, 95], prev=[None, 100.5, 104])
    _corp({})
    assert [c for _d, c, _v in store.load_prices("IN", "NOADJ", adjusted=True)] == [100, 101, 95]


def test_nse_corporate_action_subjects():
    from growth.sources.nse import share_multiplier as m
    assert m("Bonus 1:1") == 2.0 and m("Bonus 1:2") == 1.5 and m("Bonus 2:1") == 3.0
    assert m("Face Value Split (Sub-Division) - From Rs 10/- Per Share To Re 1/- Per Share") == 10.0
    assert m("Consolidation Of Shares From Re 1/- Per Share To Rs 10/- Per Share") == 0.1
    assert m("Annual General Meeting/Bonus 1:1/Dividend - Rs 2 Per Share") == 2.0
    for s in ("Scheme Of Arrangement - Bonus Ncrps 4:1", "Rights 2:5 @ Premium Rs 5.80/-", "Dividend - Rs 4 Per Share"):
        assert m(s) is None


def test_mcap_after_1_to_1_bonus_end_to_end():
    """Filed shares 10 cr (balance date before the bonus); traded close 200 -> 100 on the ex-date."""
    from growth import metrics
    closes = [200.0] * 30 + [100.0] * 30
    _write("BONCO", closes)
    days = _days(date(2019, 1, 1), 60)
    _corp({"BONCO": [[days[30].isoformat(), 2.0]]})
    view = {"periods": [], "balance": [{"date": days[0].isoformat(), "filed": days[5].isoformat(), "shares": 10e7}]}
    as_of = days[-1]
    m = metrics.compute(view, store.load_prices("IN", "BONCO", as_of), [], as_of,
                        adj_prices=store.load_prices("IN", "BONCO", as_of, adjusted=True))
    assert m["shares"] == 20e7 and m["mcap"] == 100.0 * 20e7
    before = days[20]
    m0 = metrics.compute(view, store.load_prices("IN", "BONCO", before), [], before,
                         adj_prices=store.load_prices("IN", "BONCO", before, adjusted=True))
    assert m0["shares"] == 10e7 and m0["mcap"] == 200.0 * 10e7          # point-in-time: bonus not known yet


def test_old_three_column_rows_still_load():
    store.append_prices("IN", date(2020, 1, 1), {"OLD": (10.0, 1e6)})
    store.append_prices("IN", date(2020, 1, 1), {"OLD": (10.0, 1e6, 9.9)}, force=True)
    assert store.load_prices("IN", "OLD") == [("2020-01-01", 10.0, 1e6)]


def test_pool_includes_delisted_and_excludes_illiquid():
    _write("LIVE", [100.0] * 900, value=5e7)
    _write("GONE", [100.0] * 300, value=5e7)            # stops trading in early 2020 (delisted)
    _write("THIN", [100.0] * 900, value=1e5)            # below the liquidity floor
    _write("PENNY", [5.0] * 900, value=5e7)             # below the price floor
    dates = [date(2019, 11, 30), date(2021, 11, 30)]
    pool = {r["symbol"]: r["dates"] for r in pit_universe.build_pool(CFG, dates)}
    assert pool["LIVE"] == ["2019-11-30", "2021-11-30"]
    assert pool["GONE"] == ["2019-11-30"]
    assert "THIN" not in pool and "PENNY" not in pool
    assert [r["symbol"] for r in pit_universe.load_pool()] == sorted(pool, key=pit_universe._order)


# -- analysis -----------------------------------------------------------------------------------------------------
def _rows(n_dates=12, n=60, signal="growth", seed=1, start_year=2019):
    rnd = random.Random(seed)
    rows = []
    for k in range(n_dates):
        d = date(start_year + k // 4, (2, 5, 8, 11)[k % 4], 28).isoformat()
        for i in range(n):
            cats = {c: rnd.uniform(0, 100) for c in ba.CATS}
            ret = (cats[signal] - 50) * 0.6 + rnd.gauss(0, 15)   # the chosen component drives returns
            rows.append({"key": f"IN:S{i}", "symbol": f"S{i}", "date": d, "overall": round(sum(cats.values()) / 7),
                         "cats": cats, "ok_wo_overall": True, "qualified": False, "qualified_if_step_ok": False,
                         "fwd": {"h1": {"ret": ret, "excess": ret - 5, "ended_early": False}}})
    return rows


def test_universe_excess_is_relative_to_same_date_average():
    rows = _rows(n_dates=2, n=20)
    ba.add_universe_excess(rows, [1])
    for d in {r["date"] for r in rows}:
        xs = [r["xu"]["h1"] for r in rows if r["date"] == d]
        assert abs(sum(xs)) < 1e-6


def test_once_per_year():
    rows = [{"symbol": "NCC", "date": d} for d in ("2024-05-31", "2024-08-31", "2024-11-30", "2025-02-28")]
    assert [r["date"] for r in ba.once_per_year(rows)] == ["2024-05-31", "2025-02-28"]


def test_component_ic_finds_the_driver_and_report_labels_it():
    rows = _rows(signal="momentum")
    ba.add_universe_excess(rows, [1])
    ic_m, nd = ba.mean_ic(rows, lambda r: r["cats"]["momentum"], 1)
    ic_g, _ = ba.mean_ic(rows, lambda r: r["cats"]["growth"], 1)
    assert ic_m > 0.4 and abs(ic_g) < 0.15 and nd == 12
    cfg = {**CFG, "backtest": {**CFG["backtest"], "horizons_in": [1]}}
    txt = ba.report(rows, cfg)
    assert "momentum    IC +" in txt and "-> predicts" in txt


def test_walk_forward_trains_only_on_early_dates_and_gates_alerts():
    good = _rows(n_dates=28, signal="growth")   # 2019-2025, growth drives returns throughout
    for r in good:
        r["date"] = r["date"]
    ba.add_universe_excess(good, [1])
    wf = ba.walk_forward(good, CFG)
    assert max(wf["weights"], key=wf["weights"].get) == "growth"
    assert wf["test_alert"]["n"] > 0 and wf["passes"] is True
    noise = _rows(n_dates=28, signal="growth")
    for r in noise:  # returns unrelated to any score
        r["fwd"]["h1"]["ret"] = random.Random(r["symbol"] + r["date"]).gauss(0, 15)
    ba.add_universe_excess(noise, [1])
    assert ba.walk_forward(noise, CFG)["passes"] is False


def test_walk_forward_does_not_see_test_period():
    rows = _rows(n_dates=28, signal="growth")
    for r in rows:   # after 2022 the driver flips to valuation: training must not know
        if r["date"] > "2022-12-31":
            r["fwd"]["h1"]["ret"] = (r["cats"]["valuation"] - 50) * 0.6
    ba.add_universe_excess(rows, [1])
    wf = ba.walk_forward(rows, CFG)
    assert max(wf["weights"], key=wf["weights"].get) == "growth" and wf["passes"] is False


# -- refresh_in: live (stage-1 market-cap stop) vs point-in-time fill (no stop) ------------------------------------
class _FakeFetcher:
    def __init__(self, xml):
        self.xml, self.calls = xml, []

    def get(self, url, src, kind, as_json=False):
        self.calls.append(url)
        return [] if as_json else self.xml


def _index(n=3):
    ends = ["2026-09-30", "2026-06-30", "2026-03-31"][:n]
    return [{"end": e, "basis": "consolidated", "filed": e, "xbrl": f"https://x/{e}.xml", "id": f"I{e}",
             "revision": False} for e in ends]


def test_refresh_live_stops_out_of_range_but_pit_fill_does_not(monkeypatch):
    from datetime import date as _date
    from growth import pipeline
    from growth.sources import nse
    from test_growth_sources import INTEGRATED
    monkeypatch.setattr(nse, "results_index", lambda f, cfg, sym: _index())
    store.append_prices("IN", _date(2026, 12, 14), {"TINY": (1.0, 5e7)})   # 5 cr shares x Rs 1 = tiny m-cap
    comp = {"symbol": "TINY", "name": "Tiny Ltd", "isin": "INE0", "listed": None}
    budget = pipeline.Budget(600, 10000)
    f = _FakeFetcher(INTEGRATED)
    live = pipeline.refresh_in(f, CFG, comp, None, _date(2026, 12, 15), budget)
    assert live["status"] == "out_of_range" and len(live["parsed"]) == 1
    f2 = _FakeFetcher(INTEGRATED)
    filled = pipeline.refresh_in(f2, CFG, comp, None, _date(2026, 12, 15), budget, pit=True)
    assert filled["status"] == "full" and filled["pit_filled"] is True and len(filled["parsed"]) == 3
    assert isinstance(filled["checks"], list)   # data checks ran on the fetch
    assert sum(1 for u in f2.calls if u.endswith(".xml")) == 2   # the first filing was not fetched again


# -- a filing that 404s on 2 separate nights is unavailable: the fill counts the stock as done ----------------------
def test_filing_404_on_two_nights_counts_as_done(monkeypatch):
    from datetime import date as _date
    from growth import pipeline, pit_universe
    from growth.fetch import FetchError
    from growth.sources import nse
    from test_growth_sources import INTEGRATED
    monkeypatch.setattr(nse, "results_index", lambda f, cfg, sym: _index())

    class Gone(_FakeFetcher):
        def get(self, url, src, kind, as_json=False):
            if url.endswith("2026-03-31.xml"):
                self.calls.append(url)
                raise FetchError("nse: HTTP 404")
            return super().get(url, src, kind, as_json)

    comp = {"symbol": "HOLE", "name": "Hole Ltd", "isin": "INE1", "listed": None}

    def night(day):
        f = Gone(INTEGRATED)
        out = pipeline.refresh_in(f, CFG, comp, None, _date(2026, 12, day), pipeline.Budget(600, 10000), pit=True)
        return out, sum(1 for u in f.calls if u.endswith("2026-03-31.xml"))

    for _same_night in range(2):
        facts, asked = night(15)
        assert asked == 1 and facts["pit_filled"] is False and pit_universe.is_partial(facts)
    facts, asked = night(16)
    assert asked == 1 and facts["pit_filled"] is True and facts["unavailable"] == ["I2026-03-31"]
    assert pit_universe._done(facts) and pit_universe.is_partial(facts)
    assert night(17)[1] == 0                                     # not asked again
