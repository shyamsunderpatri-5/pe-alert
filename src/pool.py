"""
PE buy sizing: how much of the PE money you still have to invest on a buy alert.

The program does NOT track your actual orders or balance. Each buy alert tells you a
PERCENTAGE of whatever PE money you still have (unused money carries forward each month,
plus your monthly amount). The deeper PE is below its 5-year median, the bigger the share:

    7%  - <9%   below median -> 25%
    9%  - <11%               -> 40%
    11% - <13%               -> 60%
    13% - <15%               -> 80%
    15%+  (Deep Value)       -> 100%
"""

from __future__ import annotations

# (minimum discount % below median, percent of remaining money to invest)
LADDER: list[tuple[float, int]] = [(15.0, 100), (13.0, 80), (11.0, 60), (9.0, 40), (7.0, 25)]


def invest_percent(discount_pct: float) -> int:
    """Percent of remaining PE money to invest for a given discount below median (0 if not a buy)."""
    for floor, pct in LADDER:
        if discount_pct >= floor - 1e-9:
            return pct
    return 0


def max_pe_at_or_below(ref_pe: float, pct_below: float) -> float:
    """
    Highest PE (NSE publishes 2 decimals) that is at least `pct_below` % under `ref_pe`.
    Rounded DOWN, never to nearest: if the exact limit is 21.867, a PE of 21.87 does NOT qualify,
    so the message must say 21.86.
    """
    import math
    return math.floor(ref_pe * (1 - pct_below / 100) * 100 + 1e-9) / 100


def ladder_text() -> str:
    bands = []
    floors = [f for f, _ in sorted(LADDER)]
    for i, (floor, pct) in enumerate(sorted(LADDER)):
        upper = floors[i + 1] if i + 1 < len(floors) else None
        band = f"{floor:g}–{upper:g}%" if upper else f"{floor:g}%+"
        bands.append(f"{band} → {pct}%")
    return ", ".join(bands)


def inr(x: int) -> str:
    """Indian digit grouping: 150000 -> 1,50,000."""
    s = str(int(x))
    if len(s) <= 3:
        return s
    head, tail = s[:-3], s[-3:]
    parts = []
    while len(head) > 2:
        parts.insert(0, head[-2:])
        head = head[:-2]
    if head:
        parts.insert(0, head)
    return ",".join(parts + [tail])
