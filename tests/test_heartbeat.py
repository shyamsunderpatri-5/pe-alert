"""Sunday 'bot running' note: skipped when a buy alert went out that week; sent once per week."""

import json
import sys
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "GE"))

import heartbeat as hb  # noqa: E402

SUN = date(2026, 12, 20)
GOLD = {"last_price": 11557.9, "last_check_date": "2026-12-18"}
PE = {"last_pe": 22.41, "last_pe_as_of": "2026-12-18"}


def test_note_text():
    assert hb.build(GOLD, PE, SUN) == ("✅ Gold/PE bot running — no buy signal this week. Nifty 500 PE: 22.41 (18 Dec)"
                                       " | Gold: ₹11,558/g 22K (18 Dec)")


def test_skipped_if_buy_alert_this_week():
    assert hb.build(dict(GOLD, last_buy_alert_date="2026-12-14"), PE, SUN) is None      # Monday of this week
    assert hb.build(GOLD, dict(PE, last_buy_alert_date="2026-12-19"), SUN) is None
    assert hb.build(dict(GOLD, last_buy_alert_date="2026-12-13"), PE, SUN) is not None  # last week


def test_shows_zone_still_open_and_missing_data():
    t = hb.build({"zone": "buy", "zone_since": "2026-12-09", "last_price": 11600.0, "last_check_date": "2026-12-18"},
                 {}, SUN)
    assert "Nifty 500 PE: N/A" in t and "in buy zone since 09 Dec" in t


def test_sent_once_per_week(monkeypatch, tmp_path):
    g, p = tmp_path / "g.json", tmp_path / "p.json"
    g.write_text(json.dumps(GOLD)), p.write_text(json.dumps(PE))
    monkeypatch.setenv("GOLD_STATE_FILE", str(g))
    monkeypatch.setenv("PE_STATE_FILE", str(p))
    monkeypatch.setattr(hb, "HEARTBEAT_FILE", tmp_path / "hb.json")
    sent = []
    monkeypatch.setattr(hb.ga, "send_telegram", lambda text, *a, **k: sent.append(text) or True)
    hb.run(SUN)
    hb.run(SUN)
    assert len(sent) == 1
