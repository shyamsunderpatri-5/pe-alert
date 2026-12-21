"""APPLY (QIB-only): when no valid GMP exists. And records marked invalid_data."""

import json
from datetime import date, datetime

import pytest
from ipo_factory import BRLM_STATS, GOOD_CTX, cfg, healthy

from ipo import commands, ipo_alert, messages, scoring, state as st
from ipo.config import IST, data_path

C = cfg()
TODAY = date(2026, 12, 14)
NOW = datetime(2026, 12, 14, 16, 15, tzinfo=IST)


@pytest.fixture(autouse=True)
def _data_dir(tmp_path, monkeypatch):
    monkeypatch.setattr("ipo.config.DATA_DIR", tmp_path)


def analysis(qib=120.0, gmp=None, **kw):
    ipo = healthy(gmp=gmp or {}, subscription={"qib": qib, "nii": 60.0, "bnii": 70.0, "snii": 45.0,
                                               "retail": 15.0, "total": 70.0}, **kw)
    return ipo, scoring.analyze(ipo, GOOD_CTX, C, BRLM_STATS, TODAY, final=True)


@pytest.mark.parametrize("qib,expected", [(11.0, False), (49.9, False), (50.0, True), (120.0, True)])
def test_threshold(qib, expected):
    assert (analysis(qib)[1]["verdict"] == scoring.QIB_ONLY) is expected


def test_avoid_wins_and_valid_gmp_uses_normal_rules():
    assert analysis(pledged=True)[1]["verdict"] == "AVOID"
    _, a = analysis(gmp={"investorgain": {"value": 70, "pct": 35.0, "updated": "14-Dec 13:00", "history": []}})
    assert a["verdict"] == "STRONG APPLY"


def test_message_is_labelled_and_has_no_gmp_numbers():
    text = messages.final_verdict(analysis()[1])
    assert "🟢 APPLY (QIB-only)" in text
    assert "No GMP available (SEBI advisory) — based on QIB demand only." in text
    assert "n=139" in text and "no AVOID filter applied in backtest" in text
    assert "GMP used" not in text and "Expected listing" not in text and "Expected profit" not in text


@pytest.mark.parametrize("kind,broker", [("final_verdict", False), ("last_call", True)])
def test_sent_to_private_and_shared(monkeypatch, kind, broker):
    sent = []
    monkeypatch.setattr(ipo_alert, "emit", lambda aid, text, dry, shared=False: sent.append((aid, text, shared)))
    ipo, a = analysis()
    ipo_alert.handle_due(ipo, a, kind, kind, NOW, False, C)
    (aid, text, shared), = sent
    assert aid.endswith(":apply_qib") and shared
    assert (ipo_alert.BROKER_NOTE in text) is broker


def test_not_repeated_at_last_call(monkeypatch):
    sent = []
    monkeypatch.setattr(ipo_alert, "emit", lambda *a, **k: sent.append(a))
    ipo, a = analysis()
    st.mark_sent(f"{ipo.key}:apply_qib")
    ipo_alert.handle_due(ipo, a, "last_call", "last_call", NOW, False, C)
    assert sent == []


def test_qib_only_is_tracked_without_a_price():
    ipo, a = analysis()
    ipo_alert.store_prediction(a)
    st.record_actual(ipo.key, {"date": "2026-12-17", "open": 250.0})
    acc = st.accuracy()
    assert acc["n"] == 1 and acc["direction_hit_pct"] == 100 and acc["in_range_pct"] is None
    assert "no price" in commands.handle("/ipo accuracy", TODAY)[0]
    assert "direction right 100%" in messages.weekly_summary(acc, acc, [])


def test_invalid_records_are_excluded():
    rec = {"name": "Bad Co", "symbol": "BAD", "issue_price": 100.0, "low": 150, "base": 180, "high": 200,
           "verdict": "APPLY", "actual": {"date": "2026-12-17", "open": 101.0}, "invalid_data": True}
    data_path("predictions.json").write_text(json.dumps({"bad-co": rec}), encoding="utf-8")
    st.log_verdict_gmp({"name": "Bad Co", "symbol": "BAD", "pct": 100.0, "invalid_data": True})
    assert st.accuracy() == {"n": 0}
    assert "Bad Co" not in commands.handle("/ipo accuracy", TODAY)[0]
    assert st.verdict_gmp_log() == {}
