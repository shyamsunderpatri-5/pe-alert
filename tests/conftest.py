"""Shared test setup: no test ever fetches live Khazana / GOLDBEES data."""

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "GE"))
sys.path.insert(0, str(ROOT))

import gold_alert as ga  # noqa: E402
import ipo.config  # noqa: E402


@pytest.fixture(autouse=True)
def _no_live_market_extras(monkeypatch):
    monkeypatch.setattr(ga, "fetch_market_extras", lambda: {})


@pytest.fixture(autouse=True)
def _ipo_data_dir(monkeypatch, tmp_path):
    """IPO state/cache never touch the real data dir in tests."""
    monkeypatch.setattr(ipo.config, "DATA_DIR", tmp_path / "ipo_data")


@pytest.fixture(autouse=True)
def _growth_data_dir(monkeypatch, tmp_path):
    """Growth scanner state/prices/cache never touch the real data dir in tests; no secrets needed."""
    import growth.config

    monkeypatch.setattr(growth.config, "DATA_DIR", tmp_path / "growth_data")
    monkeypatch.delenv("SEC_USER_AGENT", raising=False)
    monkeypatch.delenv("MASSIVE_API_KEY", raising=False)


@pytest.fixture(autouse=True)
def _no_real_shared_channel(monkeypatch, tmp_path):
    """No test ever posts to the real shared channel (the server's tests run with the real bot token in .env)."""
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "GE"))
    import share
    monkeypatch.setattr(share, "SHARE_FILE", tmp_path / "share.json")
    monkeypatch.setattr(share.requests, "post", lambda *a, **k: pytest.fail("network call to Telegram in a test"))
