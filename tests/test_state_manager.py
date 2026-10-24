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

