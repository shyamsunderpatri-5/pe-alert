"""
Market-only alerts for a shared Telegram channel (people other than the owner).

What is shared: official IBJA gold rates, the 30-day average and dip level, and NIFTY 500 PE,
median, tier and buy-zone level. NEVER shared: the owner's buys, prices paid, ₹ amounts, shop
accounts, grams, PE money examples, fund name or the investing ladder.

Connecting: the owner adds the bot to a Telegram channel as an admin. The bot listener sees that
(my_chat_member update from the owner's account) and saves the channel here. Removing the bot from
the channel disconnects it. Nothing is ever sent to a channel the owner did not add the bot to.
"""

from __future__ import annotations

from datetime import date
import json
import logging
import math
import os
from pathlib import Path

import requests

logger = logging.getLogger("share")
SHARE_FILE = Path(os.getenv("SHARE_FILE", str(Path(__file__).resolve().parent / "share.json")))
FOOTER = "Market data only — not investment advice."
TIER_LABEL = {
    "DEEP_VALUE": "Deep value (15%+ below median)",
    "MILD_VALUE": "Value zone (7–15% below median)",
    "FAIR_VALUE": "Fair value (0–7% below median)",
    "EXPENSIVE": "Above median",
}


# ---------------------------------------------------------------- channel registry
def _load() -> dict:
    try:
        return json.loads(SHARE_FILE.read_text(encoding="utf-8"))
    except Exception:
        return {}


def _save(data: dict) -> None:
    SHARE_FILE.parent.mkdir(parents=True, exist_ok=True)
    tmp = SHARE_FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, indent=2), encoding="utf-8")
    os.replace(tmp, SHARE_FILE)


def channel() -> dict | None:
    d = _load()
    return d if d.get("chat_id") else None


def connect(chat_id: int | str, title: str) -> None:
    _save({"chat_id": str(chat_id), "title": title})


def disconnect() -> None:
    _save({})


def already_posted(kind: str, day: date) -> bool:
    return _load().get(f"{kind}_posted") == day.isoformat()


def mark_posted(kind: str, day: date) -> None:
    d = _load()
    if d.get("chat_id"):
        d[f"{kind}_posted"] = day.isoformat()
        _save(d)


def post(text: str) -> bool:
    """Send to the shared channel. False (and nothing sent) when no channel is connected."""
    ch = channel()
    token = os.getenv("TELEGRAM_BOT_TOKEN") or os.getenv("TELEGRAM_TOKEN", "")
    if not ch or not token:
        return False
    try:
        r = requests.post(f"https://api.telegram.org/bot{token}/sendMessage",
                          json={"chat_id": ch["chat_id"], "text": text}, timeout=20)
        r.raise_for_status()
        return True
    except Exception as exc:     # never log the URL: it holds the token
        logger.warning("Shared channel post failed (%s).", type(exc).__name__)
        return False


def post_once(kind: str, day: date, text: str) -> bool:
    """Post one `kind` message per day (gold / pe / gold_none). Retried by later runs if it fails."""
    if not channel() or already_posted(kind, day):
        return False
    if post(text):
        mark_posted(kind, day)
        return True
    return False


# ---------------------------------------------------------------- messages (pure)
def _pct(a: float, b: float) -> float:
    """% change from b to a, cut (not rounded) to 2 dp."""
    return math.trunc((a - b) / b * 10000) / 100


def gold_message(day: date, p24: float, p22: float, prev: tuple[date, float] | None,
                 avg: float | None, avg_days: int, n_days: int, dip_pct: float) -> str:
    lines = [f"🪙 Gold — {day:%d %b %Y} (IBJA AM, official)",
             f"22K ₹{p22:,.2f}/g | 24K ₹{p24:,.2f}/g"]
    if prev:
        ch = _pct(p22, prev[1])
        lines.append(f"{'▲' if ch >= 0 else '▼'}{abs(ch):.2f}% vs {prev[0]:%d %b} (₹{prev[1]:,.2f})")
    if avg:
        rel = (f"today {abs(_pct(p22, avg)):.2f}% below" if p22 <= avg else f"today {_pct(p22, avg):.2f}% above")
        lines.append(f"{avg_days}-day average (official AM, {n_days} trading days): ₹{avg:,.2f} — {rel}")
        level = math.floor(avg * (1 - dip_pct / 100) * 100) / 100
        hit = p22 <= level + 1e-9
        lines.append(f"Dip level ({dip_pct:g}% below average): 22K ≤ ₹{level:,.2f} — "
                     + ("✅ reached" if hit else f"not reached (₹{p22 - level:,.2f} above)"))
    lines += ["", FOOTER]
    return "\n".join(lines)


def gold_zone_headline(kind: str, zone: str | None = None) -> str:
    return {"enter": "🟢🟢 Gold entered the STRONG buy zone" if zone == "strong" else "🟢 Gold entered the buy zone",
            "stronger": "🟢🟢 Gold moved to the strong buy zone",
            "reminder": "⏰ Gold still in the buy zone",
            "exit": "⚪ Gold buy zone ended"}[kind]


def pe_zone_headline(kind: str, pct: int | None = None) -> str:
    return {"enter": "🟢 NIFTY 500 PE entered the buy zone",
            "stronger": "🟢🟢 NIFTY 500 PE moved to a deeper buy level",
            "new_month": "🗓 NIFTY 500 PE still in the buy zone (new month)",
            "reminder": "⏰ NIFTY 500 PE still in the buy zone",
            "exit": "⚪ NIFTY 500 PE buy zone ended"}.get(kind, "📊 NIFTY 500 PE")


def gold_no_rate_message(day: date, holiday: bool) -> str:
    why = "IBJA market holiday" if holiday else "IBJA has not published today's rate"
    return f"🪙 Gold — {day:%d %b %Y}\nNo official IBJA rate today ({why}).\n\n{FOOTER}"


def pe_message(r, buy_zone_pe: float, margin_pct: float) -> str:
    """r = evaluator.EvalResult. Market data only — no ladder, fund or amounts."""
    d = r.discount_pct
    rel = f"{abs(d):.2f}% {'below' if d >= 0 else 'above'} median"
    lines = [f"📊 NIFTY 500 PE — {r.as_of:%d %b %Y} (NSE close)",
             f"PE {r.current_pe:.2f} | {r.window_years}-year median {r.baseline_pe:.2f}",
             f"{rel} — {TIER_LABEL.get(r.valuation_tier, r.valuation_tier)}",
             f"Buy zone ({margin_pct:g}%+ below median): PE ≤ {buy_zone_pe:.2f}"
             + (" — ✅ in zone" if r.triggered else "")]
    if getattr(r, "history_5d", None):
        lines.append("Last 5 days: " + " · ".join(f"{dd:%d %b} {pe:.2f}" for dd, pe in r.history_5d))
    lines += ["", FOOTER]
    return "\n".join(lines)


WELCOME = ("👋 This channel gets market buy-zone updates only (no daily posts):\n"
           "• Gold: when the official IBJA 22K rate enters the buy zone (3%+ below its 30-day average) or the strong "
           "zone (5%+), a reminder every 7 days while it stays there, and when it leaves\n"
           "• NIFTY 500 PE: when PE enters the buy zone (7%+ below its 5-year median), each deeper step "
           "(9/11/13/15%), a reminder every 7 days / new month while it stays there, and when it leaves\n\n" + FOOTER)
