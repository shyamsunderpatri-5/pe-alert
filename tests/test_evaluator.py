"""Unit tests for evaluator.evaluate()."""

import sys
from datetime import datetime, timedelta
from pathlib import Path

import pandas as pd
import pytest

# Allow importing from src/
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from evaluator import evaluate  # noqa: E402


def _make_df(pe_values: list[float], end_date: datetime | None = None) -> pd.DataFrame:
    """Build a minimal DataFrame suitable for evaluate()."""
    end = end_date or datetime.today()
    dates = pd.date_range(end=end, periods=len(pe_values), freq="D")
    return pd.DataFrame({"DATE": dates, "pe": pe_values})


class TestEvaluate:
    """Core trigger-logic tests."""

    def test_triggered_below_median(self):
        # Median of [20, 22, 24, 26, 28, 18] -> sorted [18, 20, 22, 24, 26, 28] -> median = 23.0
        # Current = 18. Discount = (23 - 18) / 23 * 100 = 21.7% (>= 15% -> DEEP_VALUE)
        df = _make_df([20, 22, 24, 26, 28, 18])
        r = evaluate(df, "TEST", window_years=5, margin_pct=5.0)
        assert r.triggered is True
        assert r.current_pe == 18
        assert r.discount_pct >= 15.0
        assert r.valuation_tier == "DEEP_VALUE"

    def test_not_triggered_above_median(self):
        df = _make_df([20, 22, 24, 26, 28, 30])
        r = evaluate(df, "TEST", window_years=5, margin_pct=5.0)
        assert r.triggered is False
        assert r.discount_pct < 0
        assert r.valuation_tier == "EXPENSIVE"

    def test_not_triggered_equal_to_median(self):
        df = _make_df([20, 22, 24, 26, 28, 24])
        r = evaluate(df, "TEST", window_years=5, margin_pct=0.0)
        assert r.triggered is False
        assert r.valuation_tier == "FAIR_VALUE"

    def test_margin_prevents_whipsaw(self):
        # Median ≈ 24, current = 23.90 (discount = 0.4%)
        # With margin_pct = 5.0%, it should NOT trigger
        df = _make_df([20, 22, 24, 26, 28, 23.90])
        r = evaluate(df, "TEST", window_years=5, margin_pct=5.0)
        assert r.triggered is False
        assert r.valuation_tier == "FAIR_VALUE"

    def test_valuation_tiers(self):
        # Test mild value (e.g. 9% discount)
        # Median = 23.64, Current = 21.50 -> discount ~9.1%
        df = _make_df([22.0, 23.0, 23.64, 24.0, 25.0, 21.50])
        r = evaluate(df, "TEST", window_years=5, margin_pct=7.0)
        assert r.triggered is True
        assert r.valuation_tier == "MILD_VALUE"
        assert "Tranche 1" in r.action_guidance

    def test_shallow_dip_not_triggered_at_7pct(self):
        # Median ≈ 23.0, Current = 21.90 -> discount ~4.8% (below 7% threshold)
        df = _make_df([22.0, 23.0, 23.0, 24.0, 24.0, 21.90])
        r = evaluate(df, "TEST", window_years=5, margin_pct=7.0)
        assert r.triggered is False
        assert r.valuation_tier == "FAIR_VALUE"

    def test_staleness_guard_raises(self):
        # Data is 10 days old
        stale_date = datetime.today() - timedelta(days=10)
        df = _make_df([20, 22, 24], end_date=stale_date)
        with pytest.raises(RuntimeError, match="Stale data alert"):
            evaluate(df, "TEST", window_years=5, max_stale_days=5)

    def test_pre_2021_consolidated_guard_raises(self):
        # If window cutoff extends earlier than April 1, 2021
        old_date = datetime(2023, 1, 1)  # 5 years back is 2018 (pre-consolidated)
        df = _make_df([20, 22, 24], end_date=old_date)
        with pytest.raises(ValueError, match="Window cutoff.*is before 2021-04-01"):
            evaluate(df, "TEST", window_years=5, max_stale_days=None, enforce_consolidated_cutoff=True)

    def test_empty_dataframe_raises(self):
        df = pd.DataFrame(columns=["DATE", "pe"])
        with pytest.raises(ValueError, match="empty"):
            evaluate(df, "TEST", window_years=5)

    def test_unknown_method_raises(self):
        df = _make_df([20, 22, 24])
        with pytest.raises(ValueError, match="Unknown"):
            evaluate(df, "TEST", window_years=5, method="mode")

    def test_history_5d_extracted(self):
        # Provide 7 days of readings, verify exactly the last 5 are attached to history_5d
        df = _make_df([25.0, 24.5, 24.0, 23.5, 23.0, 22.5, 22.0])
        r = evaluate(df, "TEST", window_years=5, margin_pct=5.0)
        assert len(r.history_5d) == 5
        pe_vals = [pe for _, pe in r.history_5d]
        assert pe_vals == [24.0, 23.5, 23.0, 22.5, 22.0]
        assert r.current_pe == 22.0
