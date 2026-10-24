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

from datetime import date
import pandas as pd

from models import EvalResult

# Date when NSE switched from Standalone to Consolidated earnings calculation
NSE_CONSOLIDATED_START_DATE = pd.Timestamp("2021-04-01")


def evaluate(
    df: pd.DataFrame,
    index_name: str,
    window_years: int,
    method: str = "median",
    margin_pct: float = 5.0,
    max_stale_days: int | None = 5,
    enforce_consolidated_cutoff: bool = True,
) -> EvalResult:
    """
    Evaluate the latest PE against the historical baseline with financial safety checks.

    Parameters
    ----------
    df : DataFrame with columns [DATE, pe].
    index_name : Human-readable index label (e.g. "NIFTY 500").
    window_years : Historical window length in years (e.g. 5).
    method : "median" or "mean".
    margin_pct : Extra cushion before triggering (default 5.0% to prevent whipsaw).
    max_stale_days : Max allowed calendar days between latest record and today.
    enforce_consolidated_cutoff : Prevent historical windows crossing prior to 2021-04-01.

    Returns
    -------
    EvalResult with trigger flag, tier, and guidance.
    """

    if df.empty:
        raise ValueError("Cannot evaluate an empty PE history DataFrame.")

    if method not in ("median", "mean"):
        raise ValueError(f"Unknown baseline method: {method!r}")

    # 1. Guarantee strict chronological ordering
    df_sorted = df.sort_values("DATE").reset_index(drop=True)

    # 2. Extract latest trading day
    latest_row = df_sorted.iloc[-1]
    current = float(latest_row["pe"])
    as_of = pd.to_datetime(latest_row["DATE"])
    as_of_date = as_of.date()

    # 3. Staleness Guard: Prevent investing on stale/frozen NSE tables
    days_stale = (date.today() - as_of_date).days
    if max_stale_days is not None and days_stale > max_stale_days:
        raise RuntimeError(
            f"Stale data alert! Latest NSE record is from {as_of_date} "
            f"({days_stale} days old). Data has not updated in >{max_stale_days} days."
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

    # 5. Filter window strictly to [as_of - window_years, as_of]
    window_df = df_sorted[df_sorted["DATE"] >= cutoff_date]
    if window_df.empty:
        raise ValueError(f"No records found in the {window_years}Y window since {cutoff_date.date()}.")

    # 6. Baseline computation
    if method == "median":
        base = float(window_df["pe"].median())
    else:
        base = float(window_df["pe"].mean())

    # 7. Discount & Trigger calculation
    discount = (base - current) / base * 100
    triggered = current < base * (1 - margin_pct / 100)

    # 8. Actionable Valuation Tiers (Strategy 2: Valuation Top-up & Tranche Rules)
    if discount >= 15.0:
        valuation_tier = "DEEP_VALUE"
        action_guidance = "🟢 Deep Value Zone (≥15% discount) — Large Pool: Deploy remaining 50% reserve now! Peak bargain valuation."
    elif discount >= 5.0:
        valuation_tier = "MILD_VALUE"
        action_guidance = (
            "🟡 Mild Value Zone (5% to 15% discount) — "
            "Small Pool (₹10k-₹15k): Deploy 100%. "
            "Large Pool (₹30k-₹50k+): Deploy 50% now (Tranche 1), keep 50% reserve for Deep Value."
        )
    elif discount >= 0.0:
        valuation_tier = "FAIR_VALUE"
        action_guidance = "⚪ Fairly Valued (0% to 5% discount) — No dip. Forward cash pool to next month."
    else:
        valuation_tier = "EXPENSIVE"
        action_guidance = "🔴 Expensive (Above median) — No dip. Forward cash pool to next month."

    # 9. Extract last 5 trading days history for daily reporting
    history_5d = [
        (pd.to_datetime(row["DATE"]).date(), round(float(row["pe"]), 2))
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
