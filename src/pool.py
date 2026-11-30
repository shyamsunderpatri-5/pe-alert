"""
PE investment pool with monthly carry-forward.

Every calendar month adds `monthly_amount` (default ₹10,000) to the pool. Money is only
"spent" when an actionable PE BUY alert is delivered:
  - MILD_VALUE -> invest 50% of the pool now, keep 50% in reserve for a deeper dip
  - DEEP_VALUE -> invest 100% of the pool
If no buy alert comes in a month, the whole amount carries forward to next month.
The program tracks alerts sent, not your actual orders.
"""

from __future__ import annotations

import json
import logging
import os
from datetime import date
from pathlib import Path

logger = logging.getLogger(__name__)

_REPO_ROOT = Path(__file__).resolve().parent.parent
_POOL_FILE = Path(os.getenv("PE_POOL_FILE", str(_REPO_ROOT / "state" / "pe_pool.json")))

DEPLOY_SHARE = {"MILD_VALUE": 0.5, "DEEP_VALUE": 1.0}


def _ym(d: date) -> str:
    return f"{d.year:04d}-{d.month:02d}"


def _months_between(a: str, b: str) -> int:
    ay, am = map(int, a.split("-"))
    by, bm = map(int, b.split("-"))
    return (by - ay) * 12 + (bm - am)


def load_pool(path: Path | None = None) -> dict:
    p = path or _POOL_FILE
    if not p.exists():
        return {}
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception as exc:
        logger.warning("Could not read %s: %s. Starting a fresh pool.", p, exc)
        return {}


def save_pool(pool: dict, path: Path | None = None) -> None:
    p = path or _POOL_FILE
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(pool, indent=2), encoding="utf-8")
    os.replace(tmp, p)


def accrue(pool: dict, today: date, monthly_amount: int) -> dict:
    """Add the monthly amount once for every new month since the pool was last updated."""
    p = dict(pool)
    cur = _ym(today)
    if not p.get("month"):
        p.update(month=cur, balance=int(monthly_amount))
        return p
    n = _months_between(p["month"], cur)
    if n > 0:
        p["balance"] = int(p.get("balance", 0)) + n * int(monthly_amount)
        p["month"] = cur
    return p


def plan(balance: int, tier: str) -> tuple[int, int]:
    """(invest_now, keep_in_reserve) for a buy alert in `tier`, rounded down to ₹100."""
    share = DEPLOY_SHARE.get(tier, 0.0)
    invest = int(balance * share) // 100 * 100
    if share >= 1.0:
        invest = balance
    return invest, balance - invest


def spend(pool: dict, amount: int, on: date) -> dict:
    p = dict(pool)
    p["balance"] = max(0, int(p.get("balance", 0)) - int(amount))
    p["last_invest"] = {"date": on.isoformat(), "amount": int(amount)}
    return p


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
