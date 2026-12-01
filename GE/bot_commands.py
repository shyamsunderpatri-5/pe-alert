"""
Telegram commands for the gold plan, so you can correct what the program thinks you bought.

    /bought 11475   record a buy today at ₹11,475/g (or fix today's alert price to what you paid)
    /bought         same, at today's IBJA rate
    /skip           you did NOT buy on the last alert: remove that buy, the program keeps watching
    /status         buys this month and what happens next
    /help           this list

Polled every 2 minutes by cron (deploy/run.sh bot). Only messages from TELEGRAM_CHAT_ID are obeyed.
Runs under the same lock as the gold check, so the two never edit the state file at once.
"""

from datetime import date, datetime
import json
import logging
import os
from pathlib import Path
import re

import requests

import gold_alert as ga

logger = logging.getLogger("gold_bot")
OFFSET_FILE = Path(os.getenv("BOT_OFFSET_FILE", str(ga._STATE_FILE.parent / "bot_offset.json")))

HELP = ("Gold plan commands:\n"
        "/bought 11475 — I bought today at ₹11,475/g (also fixes today's alert price)\n"
        "/bought — I bought today at today's IBJA rate\n"
        "/skip — I did NOT buy on the last alert; keep watching\n"
        "/status — buys this month and what happens next")


def _parse_price(arg: str) -> float | None:
    s = re.sub(r"[₹,\s/g]", "", arg.lower()).replace("rs", "")
    try:
        p = float(s)
    except ValueError:
        return None
    if not ga.is_valid_22k_price(p) and ga.is_valid_22k_price(p / 10):   # typed the per-10 g rate
        p = p / 10
    return round(p, 2) if ga.is_valid_22k_price(p) else None


def _fmt_buys(buys: list[dict]) -> str:
    if not buys:
        return "No buys recorded this month."
    return "\n".join(f"Buy {i + 1}: ₹{round(b['price']):,}/g on {b['date'][8:10]}/{b['date'][5:7]} ({b['reason']})"
                     for i, b in enumerate(buys))


def handle(text: str, st: dict, today: date, n_buys: int = 2) -> tuple[dict, str]:
    """Pure: apply one command to the gold state. Returns (new_state, reply)."""
    st = json.loads(json.dumps(st or {}))
    parts = (text or "").strip().split()
    cmd = parts[0].lower().split("@")[0] if parts else ""
    today_s, month = today.isoformat(), today.strftime("%Y-%m")
    this_month = st.get("month") == month
    buys = st.setdefault("buys", []) if this_month else st.setdefault("pending_buys", [])
    if not this_month:
        buys[:] = [b for b in buys if b["date"][:7] == month]

    if cmd == "/bought":
        if len(parts) > 1:
            price = _parse_price("".join(parts[1:]))
            if price is None:
                return st, "❓ Couldn't read that price. Send the 22K rate per gram, e.g. /bought 11475"
        elif this_month and st.get("last_check_date") == today_s and st.get("last_price"):
            price = float(st["last_price"])
        else:
            return st, "Today's IBJA rate isn't known yet. Send the price per gram, e.g. /bought 11475"
        ref = st.get("last_price")
        if ref and abs(price - float(ref)) / float(ref) > 0.25:
            return st, (f"❓ ₹{round(price):,}/g is far from the latest IBJA 22K rate ₹{round(float(ref)):,}/g. "
                        f"Send the 22K price per gram, e.g. /bought {round(float(ref))}")
        if buys and buys[-1]["date"] == today_s:
            old = buys[-1]["price"]
            buys[-1]["price"] = price
            buys[-1]["reason"] = f"{buys[-1]['reason']}, you paid ₹{round(price):,}"
            return st, (f"✅ Buy {len(buys)} price updated: ₹{round(old):,} → ₹{round(price):,}/g.\n\n"
                        + _fmt_buys(buys))
        if len(buys) >= n_buys:
            return st, "Both buys are already recorded this month ✅\n\n" + _fmt_buys(buys) + \
                "\n\nIf one is wrong, send /skip first."
        buys.append({"date": today_s, "price": price, "reason": "you confirmed in Telegram"})
        if this_month:
            st["last_buy_date"] = today_s
        nxt = ("Buy 2 is now being watched every day." if len(buys) < n_buys
               else "Both buys done this month ✅")
        return st, f"✅ Recorded Buy {len(buys)} of {n_buys}: ₹{round(price):,}/g today. {nxt}\n\n" + _fmt_buys(buys)

    if cmd == "/skip":
        if not buys:
            return st, "Nothing to skip — no buys recorded this month."
        b = buys.pop()
        return st, (f"↩️ Removed Buy {len(buys) + 1} (₹{round(b['price']):,}/g on {b['date'][8:10]}/{b['date'][5:7]}). "
                    f"The program will alert you again for it.\n\n" + _fmt_buys(buys))

    if cmd == "/status":
        nxt = (f"Next: Buy {len(buys) + 1} of {n_buys} — the daily 12:05 PM update shows the trigger price."
               if len(buys) < n_buys else "Both buys done this month ✅")
        return st, f"Gold {today.strftime('%B %Y')}:\n{_fmt_buys(buys)}\n{nxt}"

    return st, HELP


def _load_offset() -> int:
    try:
        return int(json.loads(OFFSET_FILE.read_text())["offset"])
    except Exception:
        return 0


def _save_offset(offset: int) -> None:
    OFFSET_FILE.parent.mkdir(parents=True, exist_ok=True)
    tmp = OFFSET_FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps({"offset": offset}))
    os.replace(tmp, OFFSET_FILE)


def poll() -> int:
    """Read new Telegram messages once, apply commands, reply. Returns number handled."""
    token, chat = ga.TELEGRAM_BOT_TOKEN, str(ga.TELEGRAM_CHAT_ID)
    if not token or not chat:
        logger.error("Telegram credentials missing.")
        return 0
    offset = _load_offset()
    resp = requests.get(f"https://api.telegram.org/bot{token}/getUpdates",
                        params={"offset": offset, "timeout": 0, "allowed_updates": '["message"]'}, timeout=30)
    resp.raise_for_status()
    handled = 0
    for upd in resp.json().get("result", []):
        _save_offset(int(upd["update_id"]) + 1)        # never process the same message twice
        msg = upd.get("message") or {}
        if str((msg.get("chat") or {}).get("id")) != chat:
            logger.warning("Ignored message from another chat.")
            continue
        text = msg.get("text", "")
        today = datetime.fromtimestamp(int(msg.get("date", 0)), ga.IST).date() if msg.get("date") else ga.today_ist()
        st, reply = handle(text, ga.load_state(), today, len(ga.BUY_AMOUNTS))
        ga.save_state(st)
        ga.send_telegram(reply)
        logger.info("Command %r handled.", text[:40])
        handled += 1
    return handled


if __name__ == "__main__":
    poll()
