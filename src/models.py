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
    discount_pct: float  # for display: (baseline - current) / baseline * 100, cut (not rounded) to 2 dp
    valuation_tier: str  # DEEP_VALUE | MILD_VALUE | FAIR_VALUE | EXPENSIVE
    action_guidance: str
    days_stale: int
    history_5d: list[tuple[date, float]] = field(default_factory=list)
    discount_exact: float | None = None   # unrounded discount - every decision uses this
    baseline_exact: float | None = None   # unrounded median

    def exact_discount(self) -> float:
        return self.discount_pct if self.discount_exact is None else self.discount_exact

    def exact_baseline(self) -> float:
        return self.baseline_pe if self.baseline_exact is None else self.baseline_exact
