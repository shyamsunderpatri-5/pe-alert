"""Shared test setup: no test ever fetches live Khazana / GOLDBEES data."""

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "GE"))

import gold_alert as ga  # noqa: E402


@pytest.fixture(autouse=True)
def _no_live_market_extras(monkeypatch):
    monkeypatch.setattr(ga, "fetch_market_extras", lambda: {})
