"""Unit tests for state_manager (monthly cooldown & deep value upgrade)."""

import json
import sys
from datetime import date
from pathlib import Path

# Allow importing from src/
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

import state_manager


class TestStateManager:
    def test_cooldown_disabled_always_sends(self, monkeypatch, tmp_path):
        monkeypatch.setattr(state_manager, "_STATE_FILE", tmp_path / "alert_state.json")
        send_ok, reason = state_manager.should_send_alert(
            as_of=date(2026, 10, 19),
            current_tier="MILD_VALUE",
            monthly_cooldown=False,
        )
        assert send_ok is True
        assert reason == "cooldown_disabled"

    def test_initial_alert_allowed_and_recorded(self, monkeypatch, tmp_path):
        state_file = tmp_path / "alert_state.json"
        monkeypatch.setattr(state_manager, "_STATE_FILE", state_file)

        # 1. No state file -> initial alert allowed
        send_ok, reason = state_manager.should_send_alert(
            as_of=date(2026, 10, 19),
            current_tier="MILD_VALUE",
            monthly_cooldown=True,
        )
        assert send_ok is True
        assert reason == "initial_alert"

        # 2. Record alert
        state_manager.record_alert_sent(date(2026, 10, 19), 21.50, "MILD_VALUE")
        assert state_file.exists()

        # 3. Same month, same tier -> cooldown active (suppressed)
        send_ok, reason = state_manager.should_send_alert(
            as_of=date(2026, 10, 20),
            current_tier="MILD_VALUE",
            monthly_cooldown=True,
        )
        assert send_ok is False
        assert "monthly_cooldown_active" in reason

    def test_deep_value_upgrade_breaks_cooldown(self, monkeypatch, tmp_path):
        state_file = tmp_path / "alert_state.json"
        monkeypatch.setattr(state_manager, "_STATE_FILE", state_file)

        # Previously alerted in Oct for MILD_VALUE
        state = {
            "last_alert_month": "2026-10",
            "last_alert_date": "2026-10-19",
            "last_alert_pe": 21.50,
            "last_alert_tier": "MILD_VALUE",
        }
        state_file.write_text(json.dumps(state), encoding="utf-8")

        # Market drops to DEEP_VALUE later in Oct -> alert allowed!
        send_ok, reason = state_manager.should_send_alert(
            as_of=date(2026, 10, 24),
            current_tier="DEEP_VALUE",
            monthly_cooldown=True,
            upgrade_on_deep_value=True,
        )
        assert send_ok is True
        assert reason == "tier_upgrade_to_deep_value"

    def test_new_month_resets_cooldown(self, monkeypatch, tmp_path):
        state_file = tmp_path / "alert_state.json"
        monkeypatch.setattr(state_manager, "_STATE_FILE", state_file)

        # Alerted in Oct
        state = {
            "last_alert_month": "2026-10",
            "last_alert_date": "2026-10-19",
            "last_alert_pe": 21.50,
            "last_alert_tier": "MILD_VALUE",
        }
        state_file.write_text(json.dumps(state), encoding="utf-8")

        # Nov arrives -> allowed again
        send_ok, reason = state_manager.should_send_alert(
            as_of=date(2026, 11, 2),
            current_tier="MILD_VALUE",
            monthly_cooldown=True,
        )
        assert send_ok is True
        assert "new_month" in reason

    def test_dip_cooldown_suppresses_consecutive_days_and_resets(self, monkeypatch, tmp_path):
        state_file = tmp_path / "alert_state.json"
        monkeypatch.setattr(state_manager, "_STATE_FILE", state_file)

        # 1. Alert sent on Oct 19
        state_manager.record_alert_sent(date(2026, 10, 19), 21.50, "MILD_VALUE")

        # 2. Next day (Oct 20) with cooldown_days=7 -> suppressed!
        send_ok, reason = state_manager.should_send_alert(
            as_of=date(2026, 10, 20),
            current_tier="MILD_VALUE",
            monthly_cooldown=False,
            cooldown_days=7,
        )
        assert send_ok is False
        assert "dip_cooldown_active_6_days_remaining" in reason

        # 3. Oct 27 (8 days later) -> allowed without monthly lock!
        send_ok, reason = state_manager.should_send_alert(
            as_of=date(2026, 10, 27),
            current_tier="MILD_VALUE",
            monthly_cooldown=False,
            cooldown_days=7,
        )
        assert send_ok is True
        assert "cooldown_elapsed_8_days" in reason

    def test_dip_cooldown_deep_value_override_immediately(self, monkeypatch, tmp_path):
        state_file = tmp_path / "alert_state.json"
        monkeypatch.setattr(state_manager, "_STATE_FILE", state_file)

        # Alert sent yesterday for MILD_VALUE
        state_manager.record_alert_sent(date(2026, 10, 19), 21.50, "MILD_VALUE")

        # Today drops to DEEP_VALUE -> overrides 7-day cooldown immediately!
        send_ok, reason = state_manager.should_send_alert(
            as_of=date(2026, 10, 20),
            current_tier="DEEP_VALUE",
            monthly_cooldown=False,
            cooldown_days=7,
            upgrade_on_deep_value=True,
        )
        assert send_ok is True
        assert reason == "tier_upgrade_to_deep_value"



class TestRepeatOnlyIfLower:
    def _setup(self, monkeypatch, tmp_path, **st):
        import json
        f = tmp_path / "alert_state.json"
        f.write_text(json.dumps(st))
        monkeypatch.setattr(state_manager, "_STATE_FILE", f)

    def test_first_alert(self, monkeypatch, tmp_path):
        self._setup(monkeypatch, tmp_path)
        ok, why = state_manager.should_send_alert(date(2026, 12, 5), "MILD_VALUE", 20.6, repeat_only_if_lower=True)
        assert ok and why == "initial_alert"

    def test_same_month_not_lower_is_blocked(self, monkeypatch, tmp_path):
        self._setup(monkeypatch, tmp_path, last_alert_date="2026-12-05", last_alert_month="2026-12",
                    last_alert_pe=20.6, last_alert_tier="MILD_VALUE")
        ok, why = state_manager.should_send_alert(date(2026, 12, 20), "MILD_VALUE", 20.5,
                                                  cooldown_days=3, repeat_only_if_lower=True)
        assert not ok and why.startswith("not_lower_than_last_alert")

    def test_lower_by_1_5_pct_alerts(self, monkeypatch, tmp_path):
        self._setup(monkeypatch, tmp_path, last_alert_date="2026-12-05", last_alert_month="2026-12",
                    last_alert_pe=20.6, last_alert_tier="MILD_VALUE")
        ok, why = state_manager.should_send_alert(date(2026, 12, 10), "MILD_VALUE", 20.29, repeat_only_if_lower=True)
        assert ok and why.startswith("deeper_dip_detected")

    def test_new_month_alerts_again(self, monkeypatch, tmp_path):
        self._setup(monkeypatch, tmp_path, last_alert_date="2026-12-05", last_alert_month="2026-12",
                    last_alert_pe=20.6, last_alert_tier="MILD_VALUE")
        ok, why = state_manager.should_send_alert(date(2027, 1, 4), "MILD_VALUE", 20.8, repeat_only_if_lower=True)
        assert ok and why == "new_month_2027-01"
