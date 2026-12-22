"""Paper momentum portfolio: synthetic prices only, no network."""

from __future__ import annotations

from datetime import date, timedelta

import pytest

from growth import alt_costs, paper_momentum as pm, store
from growth.config import load_config

START = date(2026, 12, 21)


def _prices(series: dict[str, dict[date, float]]) -> None:
    for d in sorted({d for s in series.values() for d in s}):
        store.append_prices("IN", d, {sym: (s[d], 1e8) for sym, s in series.items() if d in s})


def _weekdays(a: date, b: date) -> list[date]:
    return [a + timedelta(k) for k in range((b - a).days + 1) if (a + timedelta(k)).weekday() < 5]


def _empty() -> dict:
    return {"cash": float(pm.CAPITAL), "gains": {}, "pos": {}, "marks": [], "outbox": []}


def test_rules_are_the_tested_ones():
    assert (pm.N, pm.CAPITAL, pm.SLIP) == (30, 1_000_000, 0.005)
    assert pm.BOTH({"liq": 5e7, "mcap": 2e10})
    assert not pm.BOTH({"liq": 4.9e7, "mcap": 2e10})
    assert not pm.BOTH({"liq": 5e7, "mcap": 1.9e10})


def test_rebalance_dates_match_backtest():
    cfg = load_config()
    assert pm.next_rebalance(cfg, date(2026, 12, 21)) == date(2027, 2, 28)
    assert pm.next_rebalance(cfg, date(2027, 2, 28)) == date(2027, 5, 31)
    assert pm.next_rebalance(cfg, date(2027, 8, 31)) == date(2027, 11, 30)


def test_trade_rule_costs_slippage_and_tax():
    later = date(2027, 2, 26)
    _prices({"A": {START: 100, later: 200}, "B": {START: 100, later: 100}, "C": {START: 50, later: 50}})
    st = _empty()
    assert pm.rebalance(st, ["A", "B"], START) == (["A", "B"], [])
    assert st["cash"] == 0
    assert pm.value(st, START) == pytest.approx(pm.CAPITAL * (1 - 0.007))
    new, out = pm.rebalance(st, ["B", "C"], later)
    assert (new, out) == (["C"], ["A"])
    assert st["pos"]["B"]["entry"] == START.isoformat()          # a name that stays is left alone
    proceeds = 500_000 * 0.993 * 2 * 0.993
    tax = alt_costs.STCG * (proceeds - 500_000)
    assert st["pos"]["C"]["basis"] == pytest.approx(proceeds - tax)


def test_split_does_not_change_value():
    later = date(2026, 12, 23)
    _prices({"A": {START: 100, later: 50}})
    st = _empty()
    pm.rebalance(st, ["A"], START)
    before = pm.value(st, START)
    store.save_json("prices/IN/_corp_actions.json", {"actions": {"A": [[later.isoformat(), 2.0]]}})
    assert pm.value(st, later) == pytest.approx(before)


@pytest.fixture
def market(monkeypatch):
    """A rises 1% a weekday, the indices are flat; the selection is stubbed."""
    days = _weekdays(date(2026, 12, 1), date(2027, 3, 5))
    _prices({"A": {d: 100 * 1.01 ** i for i, d in enumerate(days)}, "B": {d: 100.0 for d in days},
             "_INDEX": {d: 20000.0 for d in days}})
    picks = {"now": ["A"]}
    monkeypatch.setattr(pm, "select", lambda f, cfg, d, today, budget, skip=(): [s for s in picks["now"] if s not in skip])
    monkeypatch.setattr(pm, "_mom30_close", lambda f, cfg, d: 30000.0)
    monkeypatch.setattr(pm.pipeline, "lists_in", lambda f, cfg: {"companies": [{"symbol": "A", "series": "BE"},
                        {"symbol": "B", "series": "EQ"}], "sectors": {}, "surveillance": picks.get("surv", {"Z"})})
    return picks


def _advance(st, today):
    return pm.advance(st, None, load_config(), today, None)


def test_start_then_monthly_line_then_rebalance_once(market):
    st = _advance(None, date(2026, 12, 22))
    assert st["start"] == "2026-12-21" and st["next_rebalance"] == "2027-02-28"
    assert [i for i, _t in st["outbox"]] == ["paper_rebalance_2026-12-21"]
    st["outbox"] = []

    st = _advance(st, date(2027, 1, 2))
    assert [i for i, _t in st["outbox"]] == ["paper_month_2026-12"]
    st["outbox"] = []
    assert _advance(st, date(2027, 1, 2))["outbox"] == []       # nothing is sent twice

    market["now"] = ["B"]                                        # 28 Feb 2027 is a Sunday
    st = _advance(st, date(2027, 3, 2))
    ids = [i for i, _t in st["outbox"]]
    assert ids == ["paper_month_2027-02", "paper_rebalance_2027-02-28"] or \
        ids == ["paper_rebalance_2027-02-28", "paper_month_2027-02"]
    assert list(st["pos"]) == ["B"] and st["next_rebalance"] == "2027-05-31"
    text = dict(st["outbox"])["paper_rebalance_2027-02-28"]
    assert "In (1): B" in text and "Out (1): A" in text


def test_every_message_is_labelled_and_status_shows_drawdown(market):
    st = _advance(None, date(2026, 12, 22))
    st = _advance(st, date(2027, 3, 2))
    assert all(t.startswith(pm.LABEL) for _i, t in st["outbox"])
    reply = pm.status(st)
    assert reply.startswith(pm.LABEL) and "Worst drawdown so far: original -0.7% | clean" in reply
    assert "Nifty 500 +0.0%" in reply and "Nifty200 Momentum 30 +0.0%" in reply
    assert pm.status(None).startswith(pm.LABEL)


def test_holdings_are_tagged_in_messages_and_status(market):
    market["surv"] = {"A"}
    store.save_facts("IN", "A", {"checks": [{"check": "period", "severity": "block", "detail": "x"}]})
    st = _advance(None, date(2026, 12, 22))
    tagged = "A ⚠️T2T ⚠️ASM/GSM ⚠️data"
    assert tagged in st["outbox"][0][1] and tagged in pm.status(st)
    assert list(st["pos"]) == ["A"]                              # tags never change what is held
    market["surv"] = None
    st = _advance(st, date(2026, 12, 23))
    assert "Not checked (NSE list unavailable): ASM/GSM" in pm.status(st)


def test_clean_skips_t2t_and_surveillance_side_by_side(market):
    market["now"] = ["A", "B"]                                   # A is BE (trade-to-trade)
    st = _advance(None, date(2026, 12, 22))
    assert list(st["pos"]) == ["A", "B"] and list(st["clean"]["pos"]) == ["B"]
    text = st["outbox"][0][1]
    assert "ORIGINAL — top 2" in text and "CLEAN — top 1" in text
    st["outbox"] = []
    st = _advance(st, date(2027, 1, 2))
    month = st["outbox"][0][1]
    assert month.startswith(pm.LABEL) and "2026-12: original +" in month and "| clean -0.7% | Nifty 500" in month
    reply = pm.status(st)
    assert "ORIGINAL (2)" in reply and "CLEAN (no ASM/GSM or T2T at rebalance) (1)" in reply


def test_clean_needs_the_surveillance_list(market):
    market["surv"] = None
    with pytest.raises(RuntimeError, match="ASM/GSM list unavailable"):
        _advance(None, date(2026, 12, 22))
    market["surv"] = {"B"}
    assert pm.not_clean(None, load_config()) == {"A", "B"}


def test_stale_prices_stop_the_run(market):
    with pytest.raises(RuntimeError, match="stale"):
        _advance(None, date(2027, 4, 1))


def test_dry_run_writes_no_state_and_sends_nothing(market, monkeypatch):
    monkeypatch.setattr(pm.pipeline, "update_prices_in", lambda *a, **k: {})
    monkeypatch.setattr(pm.pipeline, "update_corp_actions", lambda *a, **k: {})
    monkeypatch.setattr(pm, "now_ist", lambda: __import__("datetime").datetime(2027, 3, 8, 8, 20))
    import gold_alert as ga
    monkeypatch.setattr(ga, "send_telegram", lambda *a, **k: pytest.fail("sent in a dry run"))
    assert pm.main(["--dry-run"]) == 0
    assert not pm.state_file().exists()


def test_momentum_command(monkeypatch):
    import bot_commands
    sent = []
    monkeypatch.setattr(bot_commands.ga, "send_telegram", lambda t, **k: sent.append(t) or True)
    assert bot_commands._handle_message({"text": "/momentum"}) == 1
    assert sent[0].startswith(pm.LABEL) and "Not started" in sent[0]
