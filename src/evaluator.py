"""
Baseline computation, safety validation, and trigger evaluation.

The evaluator compares the most recent PE value in the DataFrame against a
statistical baseline (median or mean) over the configured historical window.
A trigger fires when:

    current_pe < baseline * (1 - margin_pct / 100)

Includes safety checks:
1. Staleness check: Prevents evaluating on outdated NSE data frozen by server issues.
2. Earnings method guard: Rejects windows extending prior to 2021-04-01 (when NSE
   switched from Standalone to Consolidated PE; mixing corrupts the median).
3. Actionable valuation tiers: Classifies discount into actionable investing bands.
"""

import math
from datetime import date, datetime, timedelta, timezone

import numpy as np
import pandas as pd

from models import EvalResult

# Date when NSE switched from Standalone to Consolidated earnings calculation
NSE_CONSOLIDATED_START_DATE = pd.Timestamp("2021-04-01")

# Tier thresholds (discount % below baseline)
MILD_VALUE_PCT = 7.0
DEEP_VALUE_PCT = 15.0

# IST is a fixed UTC+05:30 offset (no DST) - identical on Windows and Linux, no tzdata needed
IST = timezone(timedelta(hours=5, minutes=30))


def today_ist() -> date:
    """Current calendar date in India, independent of the host timezone."""
    return datetime.now(IST).date()


def trading_days_between(start: date, end: date) -> int:
    """Number of Mon-Fri days in (start, end]. 0 if end <= start."""
    if end <= start:
        return 0
    return int(np.busday_count(start + timedelta(days=1), end + timedelta(days=1)))


def evaluate(
    df: pd.DataFrame,
    index_name: str,
    window_years: int,
    method: str = "median",
    margin_pct: float = 5.0,
    max_stale_days: int | None = 3,
    enforce_consolidated_cutoff: bool = True,
    today: date | None = None,
) -> EvalResult:
    """
    Evaluate the latest PE against the historical baseline with financial safety checks.

    Parameters
    ----------
    df : DataFrame with columns [DATE, pe].
    index_name : Human-readable index label (e.g. "NIFTY 500").
    window_years : Historical window length in years (e.g. 5).
    method : "median" or "mean".
    margin_pct : Minimum discount (%) required to trigger (inclusive).
    max_stale_days : Max allowed TRADING days (Mon-Fri) between latest record and today (IST).
    enforce_consolidated_cutoff : Prevent historical windows crossing prior to 2021-04-01.
    today : Override for "today" (defaults to current IST date); used by tests.

    Returns
    -------
    EvalResult with trigger flag, tier, and guidance.
    """

    if df.empty:
        raise ValueError("Cannot evaluate an empty PE history DataFrame.")

    if method not in ("median", "mean"):
        raise ValueError(f"Unknown baseline method: {method!r}")

    if "DATE" not in df.columns or "pe" not in df.columns:
        raise KeyError(f"Expected 'DATE' and 'pe' columns, got: {list(df.columns)}")

    # 1. Clean: coerce types, drop NaN / non-positive PE, dedupe dates (keep last), sort
    df_clean = df[["DATE", "pe"]].copy()
    df_clean["DATE"] = pd.to_datetime(df_clean["DATE"]).dt.normalize()
    df_clean["pe"] = pd.to_numeric(df_clean["pe"], errors="coerce")
    df_clean = df_clean[np.isfinite(df_clean["pe"]) & (df_clean["pe"] > 0)]
    df_sorted = (
        df_clean.drop_duplicates(subset="DATE", keep="last")
        .sort_values("DATE")
        .reset_index(drop=True)
    )
    if df_sorted.empty:
        raise ValueError("PE history contains no valid (finite, positive) PE values.")

    # 2. Extract latest trading day
    latest_row = df_sorted.iloc[-1]
    current = float(latest_row["pe"])
    as_of = pd.Timestamp(latest_row["DATE"])
    as_of_date = as_of.date()

    # 3. Staleness Guard (trading days, IST): prevent investing on stale/frozen NSE tables
    today_date = today or today_ist()
    days_stale = (today_date - as_of_date).days
    trading_days_stale = trading_days_between(as_of_date, today_date)
    if max_stale_days is not None and trading_days_stale > max_stale_days:
        raise RuntimeError(
            f"Stale data alert! Latest NSE record is from {as_of_date} "
            f"({trading_days_stale} trading days / {days_stale} calendar days old). "
            f"Data has not updated in >{max_stale_days} trading days."
        )

    # 4. Consolidated Earnings Guard: Reject windows corrupting the baseline
    cutoff_date = as_of - pd.DateOffset(years=window_years)
    if enforce_consolidated_cutoff and cutoff_date < NSE_CONSOLIDATED_START_DATE:
        raise ValueError(
            f"Window cutoff ({cutoff_date.date()}) is before 2021-04-01. "
            "NSE used Standalone PE prior to April 1, 2021, which artificially "
            "spiked PEs up to 40+, permanently corrupting the median upward. "
            "Keep window_years <= 5."
        )

    # 5. Filter window to [max(as_of - window_years, 2021-04-01), as_of]
    #    The hard consolidated floor applies even if the guard above is disabled.
    effective_start = max(cutoff_date, NSE_CONSOLIDATED_START_DATE)
    window_df = df_sorted[df_sorted["DATE"] >= effective_start]
    if window_df.empty:
        raise ValueError(f"No records found in the {window_years}Y window since {effective_start.date()}.")

    # 6. Baseline computation
    if method == "median":
        base = float(window_df["pe"].median())
    else:
        base = float(window_df["pe"].mean())
    if not math.isfinite(base) or base <= 0:
        raise ValueError(f"Invalid baseline PE computed: {base}")

    # 7. Discount & Trigger calculation.
    #    Round to 6 dp before comparing so float noise (e.g. 6.9999999) never flips a tier.
    discount = round((base - current) / base * 100, 6)
    triggered = discount >= margin_pct and discount > 0

    # 8. Actionable Valuation Tiers (Strategy 2: Valuation Top-up & Tranche Rules)
    if discount >= DEEP_VALUE_PCT:
        valuation_tier = "DEEP_VALUE"
        action_guidance = "🟢 Deep Value Zone (≥15% discount) — Large Pool: Deploy remaining 50% reserve now! Peak bargain valuation."
    elif discount >= MILD_VALUE_PCT:
        valuation_tier = "MILD_VALUE"
        action_guidance = (
            "🟡 Mild Value Zone (7% to 15% discount) — "
            "Small Pool (₹10k-₹15k): Deploy 100%. "
            "Large Pool (₹30k-₹50k+): Deploy 50% now (Tranche 1), keep 50% reserve for Deep Value."
        )
    elif discount >= 0.0:
        valuation_tier = "FAIR_VALUE"
        action_guidance = "⚪ Fairly Valued (0% to 7% discount) — No dip. Forward cash pool to next month."
    else:
        valuation_tier = "EXPENSIVE"
        action_guidance = "🔴 Expensive (Above median) — No dip. Forward cash pool to next month."

    # 9. Extract last 5 trading days history for daily reporting
    history_5d = [
        (pd.Timestamp(row["DATE"]).date(), round(float(row["pe"]), 2))
        for _, row in df_sorted.tail(5).iterrows()
    ]

    return EvalResult(
        as_of=as_of_date,
        index_name=index_name,
        current_pe=round(current, 2),
        baseline_pe=round(base, 2),
        window_years=window_years,
        triggered=triggered,
        discount_pct=round(discount, 1),
        valuation_tier=valuation_tier,
        action_guidance=action_guidance,
        days_stale=days_stale,
        history_5d=history_5d,
    )
