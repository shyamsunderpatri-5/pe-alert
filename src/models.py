"""Data models for the PE alert pipeline."""

from dataclasses import dataclass, field
from datetime import date


@dataclass
class EvalResult:
    """Result of evaluating current PE against the historical baseline."""

    as_of: date
    index_name: str
    current_pe: float
    baseline_pe: float
    window_years: int
    triggered: bool
    discount_pct: float  # (baseline - current) / baseline * 100
    valuation_tier: str  # DEEP_VALUE | MILD_VALUE | FAIR_VALUE | EXPENSIVE
    action_guidance: str
    days_stale: int
    history_5d: list[tuple[date, float]] = field(default_factory=list)
