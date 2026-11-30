"""
Gold ETF Intraday Alert (GE) — runs every 15 min during NSE market hours on a server.
===================================================================================
Tracks a gold ETF (default GOLDBEES on NSE) and sends a Telegram alert the moment a
buy rule triggers, so you can buy at close to the alerted price before 3:30 PM IST.

All reference prices come from the exchange's own daily bars (via Yahoo Finance), so
WHEN the check runs never changes the maths:
  - month_high      = highest traded price this month (daily highs + live price)
  - prev_close      = previous trading day's official close
  - live price      = last traded price right now

Rules (one BUY alert per month):
  A. Dip:          live <= month_high * (1 - DIP_PERCENT/100)          (default 1.5%)
  B. One-day fall: live <= prev_close * (1 - ONE_DAY_FALL_PERCENT/100) (default 1.0%)
  C. Deadline:     no buy alert by DEADLINE_DAY (default 28th; capped at the last weekday
                   of the month) -> "BUY TODAY" at/after DEADLINE_TIME (default 14:00 IST).
                   If a buy alert was already sent -> one month-end reminder instead.
  D. Deeper dip (after the buy alert, max once a day): live <= prev_close * (1 - DIP_PERCENT/100).
Other messages: month start (first trading run of month), previous month's summary
(first run of the new month), one daily close update at/after STATUS_TIME (15:15 IST)
if nothing else was sent that day. Market holidays / weekends are detected from the
exchange's last trade time and skipped silently.
"""

from __future__ import annotations

import argparse
import calendar
import json
import logging
import math
import os
import sys
import time
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import requests
from dotenv import load_dotenv

logging.basicConfig(level=logging.INFO, format="%(asctime)s  %(levelname)-8s  %(message)s")
logger = logging.getLogger("etf_alert")

_BASE_DIR = Path(__file__).resolve().parent
load_dotenv(_BASE_DIR / ".env")
_STATE_FILE = Path(os.getenv("ETF_STATE_FILE", str(_BASE_DIR / "etf_state.json")))

IST = timezone(timedelta(hours=5, minutes=30))

ETF_SYMBOL = os.getenv("ETF_SYMBOL", "GOLDBEES")           # NSE symbol without .NS
MONTHLY_AMOUNT = int(os.getenv("MONTHLY_AMOUNT", "22000"))
DIP_PERCENT = float(os.getenv("DIP_PERCENT", "1.5"))
ONE_DAY_FALL_PERCENT = float(os.getenv("ONE_DAY_FALL_PERCENT", "1.0"))
DEADLINE_DAY = int(os.getenv("DEADLINE_DAY", "28"))
DEADLINE_TIME = os.getenv("DEADLINE_TIME", "14:00")
STATUS_TIME = os.getenv("STATUS_TIME", "15:15")
MARKET_OPEN, MARKET_CLOSE = "09:15", "15:30"
STALE_TRADE_MINUTES = 30        # last trade older than this during market hours = market closed
MAX_MOVE_PCT = 15.0             # live price this far from prev close = bad data, ignore
TELEGRAM_BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN", "")
TELEGRAM_CHAT_ID = os.getenv("TELEGRAM_CHAT_ID", "")
_EPS = 1e-9


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _hm(s: str) -> tuple[int, int]:
    h, m = s.split(":")
    return int(h), int(m)


def _at(now: datetime, hhmm: str) -> bool:
    """True if `now` (IST) is at or after hh:mm."""
    return (now.hour, now.minute) >= _hm(hhmm)


def _lte(a: float, b: float) -> bool:
    return a <= b + _EPS


def _ordinal(n: int) -> str:
    suf = "th" if 11 <= n % 100 <= 13 else {1: "st", 2: "nd", 3: "rd"}.get(n % 10, "th")
    return f"{n}{suf}"


def effective_deadline(d: date, deadline_day: int) -> int:
    """Deadline day capped at month end; a weekend deadline moves back to the Friday before."""
    dl = max(1, min(deadline_day, calendar.monthrange(d.year, d.month)[1]))
    while dl > 1 and date(d.year, d.month, dl).weekday() >= 5:
        dl -= 1
    return dl


def _fmt_time(hhmm: str) -> str:
    return datetime(2000, 1, 1, *_hm(hhmm)).strftime("%I:%M %p").lstrip("0")


def _alert_note(st: dict) -> str:
    bp, bd = st.get("buy_alert_price"), st.get("buy_alert_date")
    where = f" at ₹{bp:,.2f}" if bp is not None else ""
    when = f" on {bd}" if bd else " earlier this month"
    return f"a BUY ALERT was sent{when}{where}"


def units_for(amount: int, price: float) -> int:
    return int(amount // price) if price > 0 else 0


# ---------------------------------------------------------------------------
# Telegram
# ---------------------------------------------------------------------------

def send_telegram(text: str) -> bool:
    if not TELEGRAM_BOT_TOKEN or not TELEGRAM_CHAT_ID:
        print(f"[TELEGRAM NOT CONFIGURED]\n{text}\n")
        return False
    try:
        r = requests.post(f"https://api.telegram.org/bot{TELEGRAM_BOT_TOKEN}/sendMessage",
                          json={"chat_id": str(TELEGRAM_CHAT_ID), "text": text}, timeout=20)
        r.raise_for_status()
        return True
    except Exception as exc:
        logger.error("Telegram send failed: %s", exc)
        return False


# ---------------------------------------------------------------------------
# Market data (Yahoo Finance chart API — free, no key)
# ---------------------------------------------------------------------------

def fetch_quote(symbol: str = ETF_SYMBOL, retries: int = 3) -> dict:
    """
    Returns {"price", "trade_time" (aware IST datetime), "bars": [(date, high, low, close), ...]}
    bars are daily, oldest first, in IST dates, covering ~2 months (today's bar may be partial).
    """
    url = f"https://query1.finance.yahoo.com/v8/finance/chart/{symbol}.NS"
    params = {"interval": "1d", "range": "3mo"}
    last_err: Exception | None = None
    for attempt in range(1, retries + 1):
        try:
            r = requests.get(url, params=params, timeout=20,
                             headers={"User-Agent": "Mozilla/5.0 (X11; Linux x86_64)"})
            r.raise_for_status()
            res = r.json()["chart"]["result"][0]
            meta = res["meta"]
            price = float(meta["regularMarketPrice"])
            trade_time = datetime.fromtimestamp(int(meta["regularMarketTime"]), IST)
            q = res["indicators"]["quote"][0]
            bars = []
            for ts, h, l, c in zip(res.get("timestamp", []), q["high"], q["low"], q["close"]):
                if None in (h, l, c):
                    continue
                bars.append((datetime.fromtimestamp(ts, IST).date(), float(h), float(l), float(c)))
            if not (math.isfinite(price) and price > 0) or not bars:
                raise ValueError(f"implausible quote: price={price}, bars={len(bars)}")
            return {"price": round(price, 2), "trade_time": trade_time, "bars": bars}
        except Exception as exc:
            last_err = exc
            logger.warning("Quote fetch attempt %d/%d failed: %s", attempt, retries, exc)
            if attempt < retries:
                time.sleep(10)
    raise RuntimeError(f"Could not fetch {symbol} quote: {last_err}")


def market_is_live(now: datetime, trade_time: datetime) -> bool:
    """Weekday, inside 09:15-15:30 IST, and a trade printed recently (catches NSE holidays)."""
    if now.weekday() >= 5:
        return False
    if not (_at(now, MARKET_OPEN) and not _at(now, MARKET_CLOSE)):
        return False
    return trade_time.date() == now.date() and (now - trade_time) <= timedelta(minutes=STALE_TRADE_MINUTES)


# ---------------------------------------------------------------------------
# Core evaluation (pure — no network, no clock)
# ---------------------------------------------------------------------------

def evaluate(quote: dict, now: datetime, state: dict | None = None, *, symbol: str = ETF_SYMBOL,
             monthly_amount: int = MONTHLY_AMOUNT, dip_percent: float = DIP_PERCENT,
             one_day_fall_percent: float = ONE_DAY_FALL_PERCENT, deadline_day: int = DEADLINE_DAY,
             deadline_time: str = DEADLINE_TIME, status_time: str = STATUS_TIME) -> tuple[dict, list[str]]:
    st = dict(state or {})
    msgs: list[str] = []
    today = now.date()
    today_s = today.isoformat()
    month_s = today.strftime("%Y-%m")
    price = float(quote["price"])
    bars = quote["bars"]
    clock = now.strftime("%I:%M %p").lstrip("0")

    prior = [b for b in bars if b[0] < today]
    if not prior:
        raise ValueError("No previous trading-day close available")
    prev_close = prior[-1][3]
    if abs(price - prev_close) / prev_close * 100 > MAX_MOVE_PCT:
        raise ValueError(f"Suspicious move: ₹{prev_close} -> ₹{price}")

    month_bars = [b for b in bars if b[0].strftime("%Y-%m") == month_s]
    month_high = max([b[1] for b in month_bars] + [price])
    month_low = min([b[2] for b in month_bars] + [price])

    # --- Month rollover: previous month summary + new month start -------------
    if st.get("month") != month_s:
        if st.get("month") and st.get("month_high") is not None and not st.get("summary_sent"):
            prev_disp = datetime.strptime(st["month"], "%Y-%m").strftime("%B %Y")
            bp = st.get("buy_alert_price")
            buy_txt = (f"First buy alert sent at ₹{bp:,.2f}." if bp is not None else "No buy alert was sent.")
            msgs.append(f"📊 {symbol} month summary — {prev_disp}: High ₹{st['month_high']:,.2f}, "
                        f"Low ₹{st['month_low']:,.2f}. {buy_txt}")
        st = {"month": month_s, "alerts_sent": []}
        dl = effective_deadline(today, deadline_day)
        msgs.append(
            f"🟡 {symbol} watch started for {today.strftime('%B %Y')}. Price now ₹{price:,.2f}.\n"
            f"I check every 15 min during market hours and alert you the moment it falls "
            f"{dip_percent}% below this month's high or {one_day_fall_percent}% below the previous close.\n"
            f"If no dip comes, I'll tell you to buy on the {_ordinal(dl)} at {_fmt_time(deadline_time)}."
        )

    sent = set(st.get("alerts_sent", []))
    st["month_high"], st["month_low"] = round(month_high, 2), round(month_low, 2)
    units = units_for(monthly_amount, price)
    bought = "buy_alert" in sent

    # --- A/B: first buy alert of the month -----------------------------------
    dip_level = month_high * (1 - dip_percent / 100)
    fall_level = prev_close * (1 - one_day_fall_percent / 100)
    if not bought and (_lte(price, dip_level) or _lte(price, fall_level)):
        from_high = (month_high - price) / month_high * 100
        from_close = (prev_close - price) / prev_close * 100
        reason = (f"{from_high:.1f}% below this month's high ₹{month_high:,.2f}"
                  if _lte(price, dip_level) else
                  f"{from_close:.1f}% below yesterday's close ₹{prev_close:,.2f}")
        msgs.append(
            f"🟢 BUY ALERT ({clock}): {symbol} is ₹{price:,.2f} — {reason}.\n"
            f"Decision: BUY NOW. Invest your ₹{monthly_amount:,} ≈ {units} units "
            f"(use a limit order near ₹{price:,.2f}). Market closes 3:30 PM."
        )
        sent.add("buy_alert")
        st.update(buy_alert_price=price, buy_alert_date=today_s)
        bought = True

    # --- D: deeper dip after buy alert (max once a day, not on buy day) ------
    elif bought and st.get("buy_alert_date") != today_s and st.get("deeper_dip_date") != today_s:
        deeper_level = prev_close * (1 - dip_percent / 100)
        if _lte(price, deeper_level):
            drop = (prev_close - price) / prev_close * 100
            msgs.append(
                f"📉 DEEPER DIP ({clock}): {symbol} is ₹{price:,.2f}, down {drop:.1f}% from yesterday's "
                f"close ₹{prev_close:,.2f} ({(month_high - price) / month_high * 100:.1f}% below month high).\n"
                f"Decision: good price — buy now if you haven't invested yet, or add extra if you want."
            )
            st["deeper_dip_date"] = today_s

    # --- C: deadline ----------------------------------------------------------
    dl = effective_deadline(today, deadline_day)
    if today.day >= dl and _at(now, deadline_time) and "deadline_alert" not in sent:
        if not bought:
            msgs.append(
                f"⏰ BUY TODAY ({clock}): No dip came this month. Invest your ₹{monthly_amount:,} now "
                f"≈ {units} units of {symbol} at ₹{price:,.2f}. Market closes 3:30 PM."
            )
            sent.add("buy_alert")
            st.update(buy_alert_price=price, buy_alert_date=today_s)
            bought = True
        elif st.get("buy_alert_date") != today_s:      # no reminder on the same day as the buy alert
            msgs.append(
                f"📅 Month-end reminder: {_alert_note(st)} (I only track alerts, not your actual order).\n"
                f"If you already invested, nothing to do. If not, buy {symbol} TODAY — now ₹{price:,.2f} "
                f"≈ {units} units for ₹{monthly_amount:,}. Market closes 3:30 PM."
            )
        sent.add("deadline_alert")

    # --- Daily close update ---------------------------------------------------
    if not msgs and _at(now, status_time) and st.get("status_date") != today_s \
            and st.get("last_msg_date") != today_s:
        chg = (price - prev_close) / prev_close * 100
        arrow = "▲" if chg >= 0 else "▼"
        if bought:
            trig = (f"Already done this month: {_alert_note(st)}. "
                    f"Deeper-dip alert below ₹{price * (1 - dip_percent / 100):,.2f} tomorrow.")
        else:
            trig = (f"Buy triggers below ₹{dip_level:,.2f} ({dip_percent}% under month high) "
                    f"or ₹{price * (1 - one_day_fall_percent / 100):,.2f} ({one_day_fall_percent}% fall from today's close).")
        msgs.append(
            f"📋 {symbol} daily update — {now.strftime('%d %b %Y')}\n"
            f"Decision: ❌ NO BUY TODAY (no dip rule triggered)\n"
            f"Price: ₹{price:,.2f} ({arrow}{abs(chg):.1f}% vs yesterday's close)\n"
            f"Month high ₹{month_high:,.2f} | low ₹{month_low:,.2f}\n{trig}"
        )
        st["status_date"] = today_s

    if msgs:
        st["last_msg_date"] = today_s
    st["alerts_sent"] = sorted(sent)
    st["last_price"], st["last_check"] = price, now.isoformat(timespec="minutes")
    return st, msgs


# ---------------------------------------------------------------------------
# State + run
# ---------------------------------------------------------------------------

def load_state(path: Path = _STATE_FILE) -> dict:
    if not path.exists():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception as exc:
        path.replace(path.with_suffix(".corrupt.json"))
        send_telegram(f"⚠️ {ETF_SYMBOL} alert state file was corrupt ({exc}); starting fresh.")
        return {}


def save_state(st: dict, path: Path = _STATE_FILE) -> None:
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(st, indent=2), encoding="utf-8")
    os.replace(tmp, path)


def run_check(now: datetime | None = None, dry_run: bool = False) -> int:
    now = now or datetime.now(IST)
    st = load_state()
    if now.weekday() >= 5 or not _at(now, MARKET_OPEN) or _at(now, MARKET_CLOSE):
        logger.info("Outside market hours (%s) — nothing to do.", now.strftime("%a %H:%M"))
        return 0
    try:
        quote = fetch_quote()
    except Exception as exc:
        logger.error("%s", exc)
        if st.get("fail_notified") != now.date().isoformat():   # max one failure message a day
            if send_telegram(f"⚠️ {ETF_SYMBOL} price check failed at {now:%I:%M %p}; will retry in 15 min. ({exc})"):
                st["fail_notified"] = now.date().isoformat()
                save_state(st)
        return 1
    if not market_is_live(now, quote["trade_time"]):
        logger.info("No live trading (holiday?) — last trade %s. Skipping.", quote["trade_time"])
        return 0

    new_st, msgs = evaluate(quote, now, st)
    logger.info("%s ₹%.2f | month high ₹%.2f | %d message(s)", ETF_SYMBOL, quote["price"],
                new_st["month_high"], len(msgs))
    for m in msgs:
        print("-" * 60 + "\n" + m)
    if dry_run:
        return 0
    if all(send_telegram(m) for m in msgs):
        save_state(new_st)          # save only after every message is delivered (retry next run otherwise)
        return 0
    logger.error("A Telegram message failed; state not saved so the next run retries.")
    return 1


def main() -> int:
    p = argparse.ArgumentParser(description="Gold ETF intraday alert")
    p.add_argument("--dry-run", action="store_true", help="evaluate and print, send nothing, save nothing")
    p.add_argument("--test-telegram", action="store_true", help="send a test message and exit")
    a = p.parse_args()
    if a.test_telegram:
        q = fetch_quote()
        ok = send_telegram(f"✅ Gold ETF alert is set up on your Oracle server. {ETF_SYMBOL} last price "
                           f"₹{q['price']:,.2f} ({q['trade_time']:%d %b %I:%M %p} IST).")
        return 0 if ok else 1
    return run_check(dry_run=a.dry_run)


if __name__ == "__main__":
    sys.exit(main())
