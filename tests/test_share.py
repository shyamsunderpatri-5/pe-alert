"""Shared channel: market-only copies of the alerts. Nothing personal may ever be posted."""

import sys
from datetime import date
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "GE"))
sys.path.insert(0, str(ROOT / "src"))

import bot_commands as bot  # noqa: E402
import gold_alert as ga  # noqa: E402
import share  # noqa: E402
from models import EvalResult  # noqa: E402

OWNER = "111"
PERSONAL = ["11,000", "11000", "Buy 1", "Buy 2", "bought", "Shop", "shop", "grams", " g ", "Parag",
            "Flexi", "ladder", "INVEST", "invest", "₹10,000", "pending", "11,474", "11,475"]


@pytest.fixture
def chan(monkeypatch, tmp_path):
    monkeypatch.setattr(share, "SHARE_FILE", tmp_path / "share.json")
    posted, owner = [], []
    monkeypatch.setattr(share, "post", lambda text: posted.append(text) or True)
    monkeypatch.setattr(ga, "send_telegram", lambda text, **k: owner.append(text) or True)
    return posted, owner


def _no_personal(text):
    text = text.replace(share.FOOTER, "")
    for w in PERSONAL:
        assert w not in text, f"personal detail {w!r} in shared message:\n{text}"


class TestMessages:
    def test_gold_message_market_only(self):
        m = share.gold_message(date(2026, 12, 3), 12602.5, 11543.9, (date(2026, 12, 2), 11358.0),
                               12107.01, 30, 20, 3.0)
        assert "22K ₹11,543.90/g | 24K ₹12,602.50/g" in m
        assert "▲1.63% vs 02 Dec (₹11,358.00)" in m
        assert "₹12,107.01 — today 4.65% below" in m
        assert "Dip level (3% below average): 22K ≤ ₹11,743.79 — ✅ reached" in m   # 4.65% below avg
        _no_personal(m)

    def test_gold_dip_not_reached(self):
        m = share.gold_message(date(2026, 12, 3), 12602.5, 11800.0, None, 12107.01, 30, 20, 3.0)
        assert "not reached (₹56.21 above)" in m

    def test_pe_message_market_only(self):
        r = EvalResult(date(2026, 12, 2), "NIFTY 500", 22.47, 23.51, 5, False, 4.42, "FAIR_VALUE", "x", 0,
                       [(date(2026, 12, 1), 22.66), (date(2026, 12, 2), 22.47)])
        m = share.pe_message(r, 21.86, 7.0)
        assert "PE 22.47 | 5-year median 23.51" in m and "4.42% below median" in m
        assert "Buy zone (7%+ below median): PE ≤ 21.86" in m and "in zone" not in m
        _no_personal(m)


class TestRegistry:
    def test_owner_adding_bot_connects_and_welcomes(self, chan):
        posted, owner = chan
        upd = {"chat": {"id": -1001, "type": "channel", "title": "Market updates"},
               "from": {"id": 111}, "new_chat_member": {"status": "administrator"}}
        assert bot._handle_channel_membership(upd, OWNER) == 1
        assert share.channel() == {"chat_id": "-1001", "title": "Market updates"}
        assert posted == [share.WELCOME] and "Shared channel connected" in owner[0]

    def test_someone_else_cannot_connect(self, chan):
        upd = {"chat": {"id": -1002, "type": "channel", "title": "x"}, "from": {"id": 999},
               "new_chat_member": {"status": "administrator"}}
        bot._handle_channel_membership(upd, OWNER)
        assert share.channel() is None

    def test_groups_ignored_and_removal_disconnects(self, chan):
        posted, owner = chan
        grp = {"chat": {"id": -5, "type": "group"}, "from": {"id": 111}, "new_chat_member": {"status": "administrator"}}
        assert bot._handle_channel_membership(grp, OWNER) == 0 and share.channel() is None
        share.connect(-1001, "Market updates")
        rm = {"chat": {"id": -1001, "type": "channel", "title": "Market updates"}, "from": {"id": 111},
              "new_chat_member": {"status": "left"}}
        bot._handle_channel_membership(rm, OWNER)
        assert share.channel() is None and "disconnected" in owner[-1]

    def test_no_channel_posts_nothing(self, monkeypatch, tmp_path):
        monkeypatch.setattr(share, "SHARE_FILE", tmp_path / "none.json")
        assert share.post_once("gold", date(2026, 12, 3), "x") is False


class TestGoldRunPosts:
    def _run(self, monkeypatch, rates, state):
        saved = {}
        monkeypatch.setattr(ga, "load_state", lambda: dict(state))
        monkeypatch.setattr(ga, "save_state", lambda s: saved.update(s))
        monkeypatch.setattr(ga, "fetch_ibja_rates", lambda **k: rates)
        return saved

    def test_posts_once_per_day_without_personal_data(self, monkeypatch, chan):
        posted, owner = chan
        share.connect(-1001, "Market updates")
        pdf = ga.parse_ibja_pdf_text((Path(__file__).parent / "fixtures_ibja_30days.txt").read_text(encoding="utf-8"))
        rates = {"am": pdf["am"], "pm": pdf["pm"], "holidays": pdf["holidays"]}
        st = {"month": "2026-12", "buys": [{"date": "2026-12-01", "price": 11474.8, "reason": "x"}],
              "alerts_sent": ["start_of_month"], "month_high": 11358.9, "month_low": 11358.9,
              "last_price": 11358.0, "last_check_date": "2026-12-02"}
        saved = self._run(monkeypatch, rates, st)
        assert ga.run_daily_check(current_date=date(2026, 12, 3))
        assert len(posted) == 1 and "22K ₹11,543.90/g" in posted[0]
        _no_personal(posted[0])
        assert any("Buy 2" in o for o in owner)                       # owner still gets the full alert
        monkeypatch.setattr(ga, "load_state", lambda: dict(saved))
        ga.run_daily_check(current_date=date(2026, 12, 3))
        assert len(posted) == 1                                        # not twice on the same day

    def test_holiday_not_shared(self, monkeypatch, chan):
        posted, _ = chan
        share.connect(-1001, "Market updates")
        self._run(monkeypatch, {"am": {}, "pm": {}, "holidays": {date(2026, 11, 24)}}, {})
        ga.run_daily_check(current_date=date(2026, 11, 24))
        assert posted == []                     # buy-zone events only; no holiday / daily posts
