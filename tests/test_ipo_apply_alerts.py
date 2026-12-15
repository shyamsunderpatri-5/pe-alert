"""🟢 APPLY alert, STRONG/APPLY backtest with 95% CI, and buy alerts copied to the shared channel."""

import json
from datetime import date, datetime

import pytest
from ipo_factory import GOOD_CTX, cfg, healthy

import share
from ipo import backtest, collect, ipo_alert, messages, scoring
from ipo import state as st
from ipo.config import IST, data_path


def _at(y, m, d, hh, mm):
    return datetime(y, m, d, hh, mm, tzinfo=IST)


@pytest.fixture
def no_holidays(monkeypatch):
    monkeypatch.setattr(collect, "is_trading_day", lambda f, c, d: d.weekday() < 5)


class _F:
    failures = []
    deadline = None
    stale_ok: set = set()

    def time_left(self):
        return None


@pytest.fixture
def channel(monkeypatch):
    """A connected shared channel that records posts (HTML)."""
    share.connect(-1001, "Gold & PE Daily")
    posts = []
    monkeypatch.setattr(share, "post", lambda text, parse_mode=None: posts.append((text, parse_mode)) or True)
    return posts


def _run(monkeypatch, now, verdict):
    sent = []
    monkeypatch.setattr(ipo_alert, "Fetcher", lambda *a, **k: _F())
    monkeypatch.setattr(collect, "market_context", lambda *a: dict(GOOD_CTX, tracker_rows=[]))
    monkeypatch.setattr(collect, "discover", lambda *a: [healthy()])
    monkeypatch.setattr(collect, "enrich", lambda i, *a, **k: i)
    monkeypatch.setattr(ipo_alert, "_indexes", lambda *a: ({}, {}, {}))
    monkeypatch.setattr(ipo_alert, "send", lambda text, aid, dry: sent.append((aid, text)) or True)
    real = scoring.analyze
    monkeypatch.setattr(scoring, "analyze", lambda *a, **k: {**real(*a, **k), "verdict": verdict})
    ipo_alert.run(cfg(), now, dry_run=False)
    return sent


# -- alert flow -----------------------------------------------------------------------------------------------
def test_apply_at_2_30_goes_to_private_and_shared(monkeypatch, no_holidays, channel):
    sent = _run(monkeypatch, _at(2026, 12, 14, 14, 31), "APPLY")
    assert [a for a, _ in sent] == ["good-industries:apply"]
    assert "🟢 APPLY" in sent[0][1] and "Lower expected gain than STRONG APPLY" in sent[0][1]
    assert len(channel) == 1 and channel[0] == (sent[0][1], "HTML")       # same text, same format
    assert "Not investment advice" in channel[0][0]


def test_apply_then_strong_at_last_call_sends_upgrade_never_downgrade(monkeypatch, no_holidays, channel):
    assert [a for a, _ in _run(monkeypatch, _at(2026, 12, 14, 14, 31), "APPLY")] == ["good-industries:apply"]
    up = _run(monkeypatch, _at(2026, 12, 14, 16, 16), "STRONG APPLY")
    assert [a for a, _ in up] == ["good-industries:strong_apply"] and "Upgraded to STRONG APPLY" in up[0][1]
    assert len(channel) == 2


def test_strong_then_apply_at_last_call_is_silent(monkeypatch, no_holidays, channel):
    assert [a for a, _ in _run(monkeypatch, _at(2026, 12, 14, 14, 31), "STRONG APPLY")] == ["good-industries:strong_apply"]
    assert _run(monkeypatch, _at(2026, 12, 14, 16, 16), "APPLY") == []
    assert len(channel) == 1


def test_apply_first_seen_at_last_call(monkeypatch, no_holidays, channel):
    assert _run(monkeypatch, _at(2026, 12, 14, 14, 31), "APPLY SMALL") == []
    sent = _run(monkeypatch, _at(2026, 12, 14, 16, 16), "APPLY")
    assert [a for a, _ in sent] == ["good-industries:apply"] and "Became APPLY at the last call" in sent[0][1]


@pytest.mark.parametrize("verdict", ["APPLY SMALL", "NEUTRAL", "AVOID"])
def test_other_verdicts_send_nothing_anywhere(monkeypatch, no_holidays, channel, verdict):
    assert _run(monkeypatch, _at(2026, 12, 14, 14, 31), verdict) == [] and channel == []


def test_failed_alert_stays_private(monkeypatch, channel):
    sent = []
    monkeypatch.setattr(ipo_alert, "send", lambda text, aid, dry: sent.append(text) or True)

    def boom():
        raise RuntimeError("down")
    with pytest.raises(RuntimeError):
        ipo_alert.guarded(boom, "IPO job", _at(2026, 12, 15, 10, 0), dry_run=False)
    assert len(sent) == 1 and channel == []


def test_no_shared_channel_connected_still_sends_privately(monkeypatch, no_holidays):
    assert [a for a, _ in _run(monkeypatch, _at(2026, 12, 14, 14, 31), "APPLY")] == ["good-industries:apply"]


def test_dry_run_shows_shared_copy_and_sends_nothing(monkeypatch, capsys, channel):
    ipo_alert.emit("z:apply", "<b>🟢 APPLY — Z</b>", dry_run=True, shared=True)
    out = capsys.readouterr().out
    assert "[DRY RUN] z:apply" in out and "[DRY RUN -> shared channel, connected]" in out and channel == []


# -- shared channel sender ------------------------------------------------------------------------------------
def test_post_alert_once_per_id_and_plain_fallback(monkeypatch):
    share.connect(-1001, "Gold & PE Daily")
    calls = []

    def post(text, parse_mode=None):
        calls.append(parse_mode)
        return parse_mode is None          # Telegram rejects the HTML: plain text is delivered instead
    monkeypatch.setattr(share, "post", post)
    assert share.post_alert("a:apply", "<b>x</b> &amp; y") is True
    assert calls == ["HTML", None]
    assert share.post_alert("a:apply", "<b>x</b>") is False and calls == ["HTML", None]   # never twice


def test_post_alert_splits_long_messages(monkeypatch):
    share.connect(-1001, "c")
    parts = []
    monkeypatch.setattr(share, "post", lambda text, parse_mode=None: parts.append(text) or True)
    share.post_alert("long:apply", "\n".join(f"line {i} " + "x" * 90 for i in range(100)))
    assert len(parts) > 1 and all(len(p) <= 4096 for p in parts)


def test_post_alert_without_channel_sends_nothing(monkeypatch):
    monkeypatch.setattr(share, "post", lambda *a, **k: pytest.fail("no channel connected"))
    assert share.post_alert("a:apply", "x") is False


# -- backtest buckets + CI --------------------------------------------------------------------------------------
def _row(name, qib, gmp_eve, gain, year="2025"):
    return {"name": name, "symbol": name.upper(), "qib": qib, "gmp_eve_pct": gmp_eve, "gmp_close_pct": None,
            "listing_gain_pct": gain, "listing_date": f"{year}-06-01"}


def test_wilson_interval():
    lo, hi = backtest._wilson(99, 100)
    assert 94 < lo < 96 and hi > 99.5
    lo, hi = backtest._wilson(5, 5)
    assert lo < 60 and hi == 100.0                       # 5 of 5 is NOT "certain"


def test_verdict_stats_buckets_and_ci():
    rows = ([_row(f"s{i}", 80, 40, 30.0) for i in range(20)]       # STRONG: QIB >= 50, 40% x 0.75 = 30% >= 15
            + [_row(f"a{i}", 20, 12, 6.0 if i else -2.0, "2026") for i in range(10)]   # APPLY: 12 x 0.75 = 9%
            + [_row("x", 5, 12, 50.0), _row("y", 20, 4, 50.0)])         # neither bucket
    vs = backtest.verdict_stats(rows, cfg(), date(2026, 12, 15))
    s, a = vs["STRONG APPLY"], vs["APPLY"]
    assert s["n"] == 20 and s["above_pct"] == 100 and s["ci_low"] < 90 and s["ci_high"] == 100
    assert a["n"] == 10 and a["above_pct"] == 90 and a["worst"] == -2.0 and a["years"] == "2026"
    assert s["late_share"] == 1.0                         # evening-before-listing GMP: flagged as later than 2:30 PM
    assert json.loads(data_path("calibration", "verdict_stats.json").read_text())["APPLY"]["n"] == 10


def test_verdict_stats_prefer_logged_2_30_pm_qib_and_gmp():
    st.log_verdict_gmp({"name": "Late Co", "symbol": "LATECO", "pct": 10, "subscription": {"qib": 15}})
    rows = [_row("lateco", 80, 40, 12.0)]                 # final QIB 80x / eve GMP 40% would say STRONG
    rows[0].update(name="Late Co", symbol="LATECO")
    vs = backtest.verdict_stats(rows, cfg(), date(2026, 12, 15))
    assert vs["STRONG APPLY"]["n"] == 0 and vs["APPLY"]["n"] == 1     # 2:30 PM numbers: 15x, 10% x 0.75 = 7.5%
    assert vs["APPLY"]["late_share"] == 0.0


# -- message ----------------------------------------------------------------------------------------------------
def _analysis(verdict, bt):
    a = scoring.analyze(healthy(), GOOD_CTX, cfg(), {}, date(2026, 12, 14), final=True)
    return {**a, "verdict": verdict, "verdict_backtest": bt}


def test_messages_show_ci_note_and_disclaimer():
    bt = {"n": 77, "above_pct": 81.8, "ci_low": 71.7, "ci_high": 88.9, "avg": 9.76, "median": 9.97, "worst": -3.42,
          "years": "2024–26", "late_share": 0.9}
    m = messages.final_verdict(_analysis("APPLY", bt), "FINAL DAY")
    assert "🟢 APPLY" in m and "Lower expected gain than STRONG APPLY" in m
    assert "95% CI 72–89%" in m and "n=77" in m and "likely optimistic" in m and "Not investment advice" in m
    m = messages.final_verdict(_analysis("STRONG APPLY", {**bt, "n": 12, "late_share": 0.0}), "FINAL DAY")
    assert "small sample" in m and "likely optimistic" not in m and "Lower expected gain" not in m
    assert "not available yet" in messages.final_verdict(_analysis("STRONG APPLY", None))
    assert len(messages.final_verdict(_analysis("APPLY", bt))) < 4096
