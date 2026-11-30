"""
Alert state and monthly cooldown manager.

Tracks sent alerts in `state/alert_state.json` so you receive at most 1 alert per
calendar month, with an intelligent override if the market drops deeper into
the DEEP_VALUE tier (>= 15% discount).
"""

import json
import logging
import os
from datetime import date
from pathlib import Path

logger = logging.getLogger(__name__)

# Resolve state file relative to repository root
_REPO_ROOT = Path(__file__).resolve().parent.parent
_STATE_FILE = Path(os.getenv("PE_STATE_FILE", str(_REPO_ROOT / "state" / "alert_state.json")))


def load_state() -> dict:
    """Load existing alert state or return an empty dict."""
    if not _STATE_FILE.exists():
        return {}
    try:
        return json.loads(_STATE_FILE.read_text(encoding="utf-8"))
    except Exception as exc:
        logger.warning("Could not read %s: %s. Starting fresh.", _STATE_FILE, exc)
        return {}


def should_send_alert(
    as_of: date,
    current_tier: str,
    current_pe: float | None = None,
    monthly_cooldown: bool = False,
    cooldown_days: int = 0,
    upgrade_on_deep_value: bool = True,
    deeper_dip_pct: float = 1.5,
    repeat_only_if_lower: bool = False,
) -> tuple[bool, str]:
    """
    Determine if an alert should be dispatched based on cooldown policy.

    Parameters
    ----------
    as_of : Date of the current PE record
    current_tier : Valuation tier (e.g. "MILD_VALUE" or "DEEP_VALUE")
    current_pe : Current PE value (used to detect deeper dips)
    monthly_cooldown : If True, enforce 1 alert per calendar month
    cooldown_days : If > 0 and monthly_cooldown is False, enforce minimum days between alerts
    upgrade_on_deep_value : If True, allow a second alert if market drops into DEEP_VALUE
    deeper_dip_pct : Threshold drop (%) from previous alert PE to trigger a deeper-dip alert

    Returns
    -------
    (should_send, reason)
    """
    state = load_state()
    last_alert_tier = state.get("last_alert_tier")
    last_alert_date_str = state.get("last_alert_date")
    last_alert_pe = state.get("last_alert_pe")

    # 1. Deep Value upgrade override (always takes priority)
    if upgrade_on_deep_value and current_tier == "DEEP_VALUE" and last_alert_tier != "DEEP_VALUE":
        if last_alert_date_str:
            return True, "tier_upgrade_to_deep_value"

    # 2. Deeper dip override: If PE has dropped further below last alert PE
    try:
        last_alert_pe = float(last_alert_pe) if last_alert_pe is not None else None
    except (TypeError, ValueError):
        last_alert_pe = None
    if last_alert_pe and last_alert_pe > 0 and current_pe is not None and last_alert_date_str:
        pe_drop = round((last_alert_pe - current_pe) / last_alert_pe * 100.0, 6)
        if pe_drop >= deeper_dip_pct:
            return True, f"deeper_dip_detected (dropped {pe_drop:.1f}% below last alert PE {last_alert_pe})"

    # 2b. Buy only when cheaper: after a buy alert, re-alert ONLY for a deeper dip (above) or a new month
    if repeat_only_if_lower:
        if not last_alert_date_str:
            return True, "initial_alert"
        if as_of.strftime("%Y-%m") != state.get("last_alert_month", last_alert_date_str[:7]):
            return True, f"new_month_{as_of.strftime('%Y-%m')}"
        return False, f"not_lower_than_last_alert (PE {last_alert_pe} on {last_alert_date_str})"

    # 2. Monthly Cooldown Mode (Legacy)
    if monthly_cooldown:
        current_month = as_of.strftime("%Y-%m")
        last_alert_month = state.get("last_alert_month")

        if not last_alert_month:
            return True, "initial_alert"
        if current_month != last_alert_month:
            return True, f"new_month_{current_month}"
        return False, f"monthly_cooldown_active_until_next_month (last sent on {last_alert_date_str})"

    # 3. Dip-Based Day Cooldown Mode (Strategy 2)
    if cooldown_days > 0:
        if not last_alert_date_str:
            return True, "initial_alert"
        try:
            last_date = date.fromisoformat(last_alert_date_str)
            days_elapsed = (as_of - last_date).days
        except Exception:
            return True, "initial_alert"

        if days_elapsed >= cooldown_days:
            return True, f"cooldown_elapsed_{days_elapsed}_days"
        return False, f"dip_cooldown_active_{cooldown_days - days_elapsed}_days_remaining (last sent {last_date})"

    # 4. No cooldown active
    return True, "cooldown_disabled"


def record_alert_sent(as_of: date, current_pe: float, current_tier: str) -> None:
    """Persist the alert timestamp and tier into state/alert_state.json."""
    _STATE_FILE.parent.mkdir(parents=True, exist_ok=True)
    state = {
        "last_alert_month": as_of.strftime("%Y-%m"),
        "last_alert_date": str(as_of),
        "last_alert_pe": current_pe,
        "last_alert_tier": current_tier,
    }
    # Atomic write: a crash mid-write can never leave a truncated/corrupt state file
    tmp = _STATE_FILE.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(state, indent=2), encoding="utf-8")
    os.replace(tmp, _STATE_FILE)
    logger.info("Saved alert state to %s: %s", _STATE_FILE, state)
