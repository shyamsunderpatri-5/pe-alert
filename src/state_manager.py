"""
PE alert state (`state/alert_state.json`, or PE_STATE_FILE): buy-zone tracking (see zones.py),
the last PE seen and the date of the last buy alert (used by the weekly "bot running" note).
"""

import json
import logging
import os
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


def save_state(state: dict) -> None:
    """Atomic write: a crash mid-write can never leave a truncated/corrupt state file."""
    _STATE_FILE.parent.mkdir(parents=True, exist_ok=True)
    tmp = _STATE_FILE.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(state, indent=2), encoding="utf-8")
    os.replace(tmp, _STATE_FILE)
    logger.info("Saved PE state to %s", _STATE_FILE)
