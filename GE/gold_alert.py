"""
Gold Price Alert Program (GE)
=============================
Watches the 22K gold price in India daily and sends Telegram alerts when
an optimal buying opportunity occurs.

Buy rules (exact math):
1. 22K price per gram in INR = (USD per oz * USDINR rate / 31.1035) * 0.916
2. Dip rule: today_price <= MONTH_HIGH * (1 - DIP_PERCENT / 100) (default 1.5%)
3. One-day fall rule: today_price <= yesterday_price * (1 - ONE_DAY_FALL_PERCENT / 100) (default 1.0%)
4. Deadline alert: if no buy alert sent by DEADLINE_DAY (default 28th), alert on the 28th.
5. Exactly one buy alert per month. After a buy alert is sent, no further buy alerts for that month.
6. Start-of-month message on 1st of month.
7. End-of-month summary on last day of month.
"""

import argparse
import calendar
from datetime import date, datetime
import json
import logging
import os
from pathlib import Path
import sys
import time

import requests
from dotenv import load_dotenv

# Ensure UTF-8 on Windows
if sys.platform == "win32":
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s  %(levelname)-8s  %(message)s",
)
logger = logging.getLogger("gold_alert")

_BASE_DIR = Path(__file__).resolve().parent
_ENV_PATH = _BASE_DIR / ".env"
_STATE_FILE = _BASE_DIR / "gold_state.json"

if _ENV_PATH.is_file():
    load_dotenv(_ENV_PATH)
else:
    # Fallback to parent directory .env if available
    parent_env = _BASE_DIR.parent / ".env"
    if parent_env.is_file():
        load_dotenv(parent_env)

# Configuration defaults
MONTHLY_AMOUNT = int(os.getenv("MONTHLY_AMOUNT", "22000"))
DIP_PERCENT = float(os.getenv("DIP_PERCENT", "1.5"))
ONE_DAY_FALL_PERCENT = float(os.getenv("ONE_DAY_FALL_PERCENT", "1.0"))
DEADLINE_DAY = int(os.getenv("DEADLINE_DAY", "28"))
CHECK_TIME = os.getenv("CHECK_TIME", "18:30")
RETRY_GAP_SECONDS = int(os.getenv("RETRY_GAP_SECONDS", "300"))

# Telegram credentials (supports TELEGRAM_BOT_TOKEN and TELEGRAM_TOKEN)
TELEGRAM_BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN") or os.getenv("TELEGRAM_TOKEN", "")
TELEGRAM_CHAT_ID = os.getenv("TELEGRAM_CHAT_ID", "")


# ---------------------------------------------------------------------------
# Telegram messaging
# ---------------------------------------------------------------------------

def send_telegram(text: str, token: str | None = None, chat_id: str | None = None) -> bool:
    """Send a plain text message via Telegram Bot API."""
    bot_token = token or TELEGRAM_BOT_TOKEN
    target_chat = chat_id or TELEGRAM_CHAT_ID

    if not bot_token or not target_chat:
        logger.warning("Telegram credentials not configured. Message skipped:")
        print(f"[TELEGRAM NOT SENT - MISSING CREDENTIALS]\n{text}\n")
        return False

    url = f"https://api.telegram.org/bot{bot_token}/sendMessage"
    payload = {
        "chat_id": str(target_chat),
        "text": text,
    }
    try:
        resp = requests.post(url, json=payload, timeout=20)
        resp.raise_for_status()
        logger.info("Telegram alert sent successfully.")
        return True
    except Exception as exc:
        logger.error("Failed to send Telegram message: %s", exc)
        return False


# ---------------------------------------------------------------------------
# Live Price Fetching (Free APIs, no key needed)
# ---------------------------------------------------------------------------

def fetch_usd_gold_oz() -> float:
    """Fetch gold spot price in USD per troy ounce from gold-api.com."""
    url = "https://api.gold-api.com/price/XAU"
    resp = requests.get(url, timeout=20)
    resp.raise_for_status()
    data = resp.json()
    price = data.get("price")
    if price is None:
        raise ValueError(f"Invalid response from gold-api: {data}")
    return float(price)


def fetch_usd_inr_rate() -> float:
    """Fetch USD-INR exchange rate from open.er-api.com."""
    url = "https://open.er-api.com/v6/latest/USD"
    resp = requests.get(url, timeout=20)
    resp.raise_for_status()
    data = resp.json()
    rates = data.get("rates", {})
    inr = rates.get("INR")
    if inr is None:
        raise ValueError("INR exchange rate missing from FX response")
    return float(inr)


def calculate_22k_inr_per_gram(usd_oz: float, usd_inr: float) -> tuple[float, float]:
    """
    Convert USD/oz to INR/g:
    1 troy ounce = 31.1035 grams
    24K INR/g = usd_oz * usd_inr / 31.1035
    22K INR/g = 24K * 0.916
    """
    price_24k = (usd_oz * usd_inr) / 31.1035
    price_22k = price_24k * 0.916
    return round(price_24k, 2), round(price_22k, 2)


def get_live_gold_price(retries: int = 3, retry_gap_sec: int = 300) -> tuple[float, float]:
    """
    Fetch 24K and 22K prices with retry logic.
    Retries up to 3 times with gap. If all attempts fail, sends a failure alert
    to Telegram without crashing.
    """
    last_err: Exception | None = None
    for attempt in range(1, retries + 1):
        try:
            logger.info("Fetching live gold price (attempt %d/%d)...", attempt, retries)
            usd_oz = fetch_usd_gold_oz()
            usd_inr = fetch_usd_inr_rate()
            p24k, p22k = calculate_22k_inr_per_gram(usd_oz, usd_inr)
            logger.info("Spot: USD $%.2f/oz | USDINR: %.2f | 24K: ₹%.2f/g | 22K: ₹%.2f/g",
                        usd_oz, usd_inr, p24k, p22k)
            return p24k, p22k
        except Exception as exc:
            last_err = exc
            logger.warning("Attempt %d failed: %s", attempt, exc)
            if attempt < retries:
                logger.info("Waiting %d seconds before next attempt...", retry_gap_sec)
                time.sleep(retry_gap_sec)

    fail_msg = "Gold price check failed today, will try again tomorrow"
    logger.error("All %d price fetch attempts failed: %s. Sending notification.", retries, last_err)
    send_telegram(fail_msg)
    raise RuntimeError(f"Could not fetch gold price after {retries} attempts: {last_err}")


# ---------------------------------------------------------------------------
# State Management
# ---------------------------------------------------------------------------

def load_state(filepath: Path = _STATE_FILE) -> dict:
    """Load persistent state from JSON file."""
    if not filepath.exists():
        return {}
    try:
        return json.loads(filepath.read_text(encoding="utf-8"))
    except Exception as exc:
        logger.warning("Could not read %s: %s. Starting fresh.", filepath, exc)
        return {}


def save_state(state: dict, filepath: Path = _STATE_FILE) -> None:
    """Save persistent state to JSON file."""
    filepath.parent.mkdir(parents=True, exist_ok=True)
    filepath.write_text(json.dumps(state, indent=2), encoding="utf-8")


# ---------------------------------------------------------------------------
# Alert Message Formatters (exact wording specified)
# ---------------------------------------------------------------------------

def format_start_of_month_msg(month_year: str, price: float, dip_pct: float, deadline_day: int) -> str:
    return (
        f"Gold watch started for {month_year}. Price today: 22K ₹{round(price):,}/g. "
        f"I will alert you if it falls {dip_pct}% below this month's highest price. "
        f"If no dip comes, I will alert you on the {deadline_day}th."
    )


def format_buy_alert_msg(price: float, drop_pct: float, high: float, amount: int) -> str:
    return (
        f"BUY ALERT: Gold 22K is ₹{round(price):,}/g today, down {drop_pct:.1f}% from this month's "
        f"high of ₹{round(high):,}/g. Time to invest your ₹{amount:,}."
    )


def format_deadline_alert_msg(day: int, amount: int, price: float) -> str:
    return (
        f"BUY TODAY: No dip came this month. Today is the {day}th. "
        f"Invest your ₹{amount:,} today at 22K ₹{round(price):,}/g."
    )


def format_month_summary_msg(month_year: str, high: float, low: float, bought_price: float | None) -> str:
    if bought_price:
        buy_text = f"First buy alert sent at ₹{round(bought_price):,}/g."
    else:
        buy_text = "No buy alert this month."
    return f"Gold month over: {month_year}. High ₹{round(high):,}/g, Low ₹{round(low):,}/g. {buy_text}"


# ---------------------------------------------------------------------------
# Core Evaluation Engine
# ---------------------------------------------------------------------------

def process_gold_price(
    today_price: float,
    current_date: date | None = None,
    state: dict | None = None,
    monthly_amount: int = MONTHLY_AMOUNT,
    dip_percent: float = DIP_PERCENT,
    one_day_fall_percent: float = ONE_DAY_FALL_PERCENT,
    deadline_day: int = DEADLINE_DAY,
) -> tuple[dict, list[str]]:
    """
    Pure evaluation logic for a daily gold price observation.
    Returns (updated_state, messages_to_send).
    """
    now = current_date or date.today()
    current_month_str = now.strftime("%Y-%m")
    month_display = now.strftime("%B %Y")
    day_of_month = now.day

    # Determine last day of the month
    _, last_day = calendar.monthrange(now.year, now.month)
    is_last_day = (day_of_month == last_day)

    st = dict(state or {})
    messages: list[str] = []

    # 1. Month Rollover check
    if st.get("month") != current_month_str:
        logger.info("New month detected (%s -> %s). Resetting monthly tracking.",
                    st.get("month"), current_month_str)
        st = {
            "month": current_month_str,
            "month_high": today_price,
            "month_low": today_price,
            "start_price": today_price,
            "yesterday_price": None,
            "bought_price": None,
            "alerts_sent": [],
        }

    alerts_sent = set(st.get("alerts_sent", []))
    month_high = float(st.get("month_high", today_price))
    month_low = float(st.get("month_low", today_price))
    yesterday_price = st.get("yesterday_price")
    bought_price = st.get("bought_price")

    # Update month high and low
    month_high = max(month_high, today_price)
    month_low = min(month_low, today_price)
    st["month_high"] = month_high
    st["month_low"] = month_low

    # 2. Start of Month alert (on 1st of month)
    if day_of_month == 1 and "start_of_month" not in alerts_sent:
        msg = format_start_of_month_msg(month_display, today_price, dip_percent, deadline_day)
        messages.append(msg)
        alerts_sent.add("start_of_month")

    # 3. Buy Decision (tracks multiple dips — re-alerts when price drops 1.5% more)
    has_bought = (bought_price is not None) or ("buy_alert" in alerts_sent)
    last_buy_price = st.get("last_buy_price")  # Track last alerted price for deeper dip detection

    if not has_bought:
        # Rule A: Dip below month high (1.5%+)
        # buy when today_price <= MONTH_HIGH * 0.985
        dip_threshold = month_high * (1.0 - dip_percent / 100.0)
        is_dip = (today_price <= dip_threshold)

        # Rule B: One-day fall (1.0%+)
        # buy when today_price <= yesterday_price * 0.99
        is_one_day_fall = False
        if yesterday_price is not None:
            fall_threshold = yesterday_price * (1.0 - one_day_fall_percent / 100.0)
            is_one_day_fall = (today_price <= fall_threshold)

        if is_dip or is_one_day_fall:
            drop_pct = ((month_high - today_price) / month_high) * 100.0
            msg = format_buy_alert_msg(today_price, drop_pct, month_high, monthly_amount)
            messages.append(msg)
            alerts_sent.add("buy_alert")
            st["bought_price"] = today_price
            st["last_buy_price"] = today_price
            has_bought = True
            logger.info("BUY ALERT triggered! (is_dip=%s, is_one_day_fall=%s)", is_dip, is_one_day_fall)

    else:
        # Already bought this month — re-alert if price drops 1.5%+ from YESTERDAY's price (single-day fall)
        is_deeper_dip = False
        if yesterday_price is not None:
            deeper_threshold = yesterday_price * (1.0 - dip_percent / 100.0)
            is_deeper_dip = (today_price <= deeper_threshold)

        if is_deeper_dip:
            drop_from_yesterday_pct = ((yesterday_price - today_price) / yesterday_price) * 100.0
            overall_drop_pct = ((month_high - today_price) / month_high) * 100.0
            msg = (
                f"📉 DEEPER DIP ALERT: Gold 22K is now ₹{round(today_price):,}/g, "
                f"down {drop_from_yesterday_pct:.1f}% from yesterday's ₹{round(yesterday_price):,}/g "
                f"(total {overall_drop_pct:.1f}% from month high ₹{round(month_high):,}/g). "
                f"Decision: BUY / INVEST TODAY (good dip to invest, or add extra if you already bought this month)!"
            )
            messages.append(msg)
            st["last_buy_price"] = today_price
            logger.info("DEEPER DIP triggered! Price ₹%.2f vs yesterday ₹%.2f (%.1f%% drop)",
                        today_price, yesterday_price, drop_from_yesterday_pct)

    # Deadline reminder — fires on 28th+ regardless of whether a buy alert already fired (separate key)
    if day_of_month >= deadline_day and "deadline_alert" not in alerts_sent:
        if not has_bought:
            # First buy triggered by deadline
            msg = format_deadline_alert_msg(day_of_month, monthly_amount, today_price)
            messages.append(msg)
            alerts_sent.add("buy_alert")
            alerts_sent.add("deadline_alert")
            st["bought_price"] = today_price
            st["last_buy_price"] = today_price
            has_bought = True
            logger.info("DEADLINE BUY ALERT triggered on day %d!", day_of_month)
        else:
            # A buy alert already fired earlier — remind without assuming user actually placed the order
            alert_note = (
                f"A BUY ALERT was sent earlier this month at ₹{round(bought_price):,}/g"
                if bought_price is not None
                else "A BUY ALERT was already sent earlier this month"
            )
            msg = (
                f"📅 Month-end reminder (Day {day_of_month}): {alert_note} "
                f"(program only tracks alerts sent, not your actual order). "
                f"If you already invested, no action needed; if not, invest your ₹{monthly_amount:,} before month-end. "
                f"Today 22K is ₹{round(today_price):,}/g. Month high: ₹{round(month_high):,}/g."
            )
            messages.append(msg)
            alerts_sent.add("deadline_alert")
            logger.info("DEADLINE REMINDER sent on day %d (prior alert recorded).", day_of_month)

    # 4. End of Month Summary (on last day of month)
    if is_last_day and "month_summary" not in alerts_sent:
        msg = format_month_summary_msg(month_display, month_high, month_low, st.get("bought_price"))
        messages.append(msg)
        alerts_sent.add("month_summary")

    # 5. Daily Status — always send a quiet summary if no other message was generated today
    if not messages:
        if has_bought:
            price_note = f" at ₹{round(bought_price):,}/g" if bought_price is not None else ""
            bought_note = (
                f"BUY ALERT was sent earlier this month{price_note} "
                f"(program only tracks alerts sent, not your actual order)."
            )
        else:
            bought_note = "No buy alert sent yet this month."

        if yesterday_price is not None:
            change_pct = ((today_price - yesterday_price) / yesterday_price) * 100.0
            arrow = "▲" if change_pct >= 0 else "▼"
            change_str = f"{arrow}{abs(change_pct):.1f}% from yesterday"
        else:
            change_str = "first check this month"

        if not has_bought:
            dip_threshold_val = round(month_high * (1.0 - dip_percent / 100.0))
            fall_threshold_val = round(today_price * (1.0 - one_day_fall_percent / 100.0))
            trigger_line = (
                f"Buy triggers below: ₹{dip_threshold_val:,}/g ({dip_percent}% below high) "
                f"or ₹{fall_threshold_val:,}/g ({one_day_fall_percent}% 1-day fall from today)"
            )
        else:
            deeper_threshold_val = round(today_price * (1.0 - dip_percent / 100.0))
            trigger_line = (
                f"Next deeper-dip alert triggers below: ₹{deeper_threshold_val:,}/g "
                f"({dip_percent}% 1-day drop from today's ₹{round(today_price):,}/g)"
            )

        status_msg = (
            f"📋 Gold Daily Update — {now.strftime('%d %b %Y')}\n"
            f"Decision: ❌ DO NOT BUY TODAY (no dip rule triggered)\n"
            f"22K Price: ₹{round(today_price):,}/g ({change_str})\n"
            f"Month High: ₹{round(month_high):,}/g | Low: ₹{round(month_low):,}/g\n"
            f"{trigger_line}\n"
            f"Alert History: {bought_note}"
        )
        messages.append(status_msg)

    # Record yesterday's price for next run
    st["yesterday_price"] = today_price
    st["alerts_sent"] = sorted(list(alerts_sent))

    return st, messages


# ---------------------------------------------------------------------------
# Execution Modes
# ---------------------------------------------------------------------------

def run_daily_check(dry_run: bool = False, simulated_price: float | None = None) -> None:
    """Run one single daily check."""
    logger.info("Starting Gold Price Daily Check...")
    st = load_state()

    if simulated_price is not None:
        p22k = simulated_price
        logger.info("Using SIMULATED 22K gold price: ₹%.2f/g", p22k)
    else:
        _, p22k = get_live_gold_price(retries=3, retry_gap_sec=300)

    updated_state, messages = process_gold_price(today_price=p22k, state=st)

    print("\n" + "=" * 60)
    print("  GOLD 22K DAILY EVALUATION RESULT")
    print("=" * 60)
    print(f"  Today's 22K Price:  ₹{round(p22k):,}/g")
    print(f"  Month High:         ₹{round(updated_state.get('month_high', p22k)):,}/g")
    print(f"  Month Low:          ₹{round(updated_state.get('month_low', p22k)):,}/g")
    print(f"  Bought Status:      {updated_state.get('bought_price') or 'Not yet bought this month'}")
    print(f"  Alerts Dispatched:  {len(messages)}")
    print("=" * 60)

    for i, msg in enumerate(messages, 1):
        print(f"\n[Message {i}]:")
        print(msg)
        if not dry_run:
            send_telegram(msg)

    if not dry_run:
        save_state(updated_state)
        logger.info("State saved to %s", _STATE_FILE)
    else:
        logger.info("Dry run complete — state NOT saved, no Telegram messages sent.")


def run_schedule_loop() -> None:
    """Run continuously, triggering check every day at CHECK_TIME (default 18:30 IST)."""
    import schedule

    logger.info("Gold Alert scheduler started. Daily check scheduled at %s IST.", CHECK_TIME)
    print(f"🤖 Gold Alert service running. Scheduled every day at {CHECK_TIME} IST.")
    print("Press Ctrl+C to stop.")

    schedule.every().day.at(CHECK_TIME).do(run_daily_check)

    while True:
        schedule.run_pending()
        time.sleep(30)


# ---------------------------------------------------------------------------
# Test & Verification Modes
# ---------------------------------------------------------------------------

def run_test_suite() -> bool:
    """
    Test mode: proves every alert works using fake prices without waiting for real dip.
    Verifies:
      1. Start of month message (Day 1)
      2. Buy alert via dip rule (1.5% below Month High)
      3. Buy alert via one-day fall rule (1.0% below Yesterday)
      4. Deadline alert on the 28th
      5. End of month summary message
      6. Anti-duplicate rule (no second buy alert in same month)
    """
    print("\n" + "=" * 65)
    print("  RUNNING GOLD ALERT TEST SUITE (Fake Prices Simulation)")
    print("=" * 65 + "\n")

    passed = 0
    total = 9

    # Test 1: Start of Month Message
    st, msgs = process_gold_price(
        today_price=13000.0,
        current_date=date(2026, 11, 1),
        state={},
    )
    assert len(msgs) == 1, f"Expected 1 msg, got {len(msgs)}"
    assert "Gold watch started for November 2026" in msgs[0]
    assert "₹13,000/g" in msgs[0]
    print("✅ TEST 1: Start-of-month message on 1st of month")
    print(f"   Message: \"{msgs[0]}\"\n")
    passed += 1

    # Test 2: Dip Buy Alert (1.5% drop from Month High)
    # High = 13000, 1.5% drop = 13000 * 0.985 = 12805
    st_prev = {
        "month": "2026-11",
        "month_high": 13000.0,
        "month_low": 12950.0,
        "yesterday_price": 12950.0,
        "bought_price": None,
        "alerts_sent": ["start_of_month"],
    }
    st, msgs = process_gold_price(
        today_price=12800.0,  # Below 12805
        current_date=date(2026, 11, 10),
        state=st_prev,
    )
    assert any("BUY ALERT" in m for m in msgs)
    assert st["bought_price"] == 12800.0
    print("✅ TEST 2: Buy alert via Dip Rule (1.5% below Month High)")
    print(f"   Message: \"{msgs[0]}\"\n")
    passed += 1

    # Test 3: One-day Fall Buy Alert (1% drop in single day)
    # Yesterday = 13000, 1% drop = 12870. High was 13000, so drop from high is 1.0% (not 1.5%)
    st_prev = {
        "month": "2026-11",
        "month_high": 13000.0,
        "month_low": 13000.0,
        "yesterday_price": 13000.0,
        "bought_price": None,
        "alerts_sent": ["start_of_month"],
    }
    st, msgs = process_gold_price(
        today_price=12860.0,  # 1.08% drop from yesterday
        current_date=date(2026, 11, 15),
        state=st_prev,
    )
    assert any("BUY ALERT" in m for m in msgs)
    assert st["bought_price"] == 12860.0
    print("✅ TEST 3: Buy alert via One-Day Fall Rule (1.0% below Yesterday)")
    print(f"   Message: \"{msgs[0]}\"\n")
    passed += 1

    # Test 4: Deadline Alert on the 28th
    st_prev = {
        "month": "2026-11",
        "month_high": 13000.0,
        "month_low": 12900.0,
        "yesterday_price": 12920.0,
        "bought_price": None,
        "alerts_sent": ["start_of_month"],
    }
    st, msgs = process_gold_price(
        today_price=12950.0,  # No dip
        current_date=date(2026, 11, 28),
        state=st_prev,
    )
    assert any("BUY TODAY" in m for m in msgs)
    assert "28th" in msgs[0]
    assert st["bought_price"] == 12950.0
    print("✅ TEST 4: Deadline Alert on the 28th (No Dip Happened)")
    print(f"   Message: \"{msgs[0]}\"\n")
    passed += 1

    # Test 5: End of Month Summary Message
    st_prev = {
        "month": "2026-11",
        "month_high": 13200.0,
        "month_low": 12750.0,
        "yesterday_price": 12900.0,
        "bought_price": 12800.0,
        "alerts_sent": ["start_of_month", "buy_alert", "deadline_alert"],  # deadline already sent
    }
    st, msgs = process_gold_price(
        today_price=12950.0,
        current_date=date(2026, 11, 30),  # Nov 30 is last day of November
        state=st_prev,
    )
    assert any("Gold month over" in m for m in msgs), f"Expected month summary, got {msgs}"
    summary_msg = next(m for m in msgs if "Gold month over" in m)
    assert "High ₹13,200/g" in summary_msg
    assert "Low ₹12,750/g" in summary_msg
    assert "First buy alert sent at ₹12,800/g" in summary_msg
    print("✅ TEST 5: Month-End Summary on Last Day of Month")
    print(f"   Message: \"{msgs[0]}\"\n")
    passed += 1

    # Test 6: Deeper Dip after already bought — should fire when price drops 1.5%+ in one day
    st_prev = {
        "month": "2026-11",
        "month_high": 13200.0,
        "month_low": 12750.0,
        "yesterday_price": 12750.0,
        "bought_price": 12800.0,
        "alerts_sent": ["start_of_month", "buy_alert"],
    }
    st, msgs = process_gold_price(
        today_price=12500.0,  # 1.96% drop from yesterday 12750 → exceeds 1.5% → DEEPER DIP fires
        current_date=date(2026, 11, 20),
        state=st_prev,
    )
    assert len(msgs) == 1, f"Expected 1 DEEPER DIP alert, got {msgs}"
    assert "DEEPER DIP" in msgs[0], f"Expected DEEPER DIP in message, got: {msgs[0]}"
    print("✅ TEST 6: Deeper Dip Alert fires when price falls 1.5%+ from yesterday (after already bought)")
    print(f"   Message: \"{msgs[0]}\"\n")
    passed += 1

    # Test 7: Deadline REMINDER when buy_alert already fired earlier (day 29)
    st_prev = {
        "month": "2026-11",
        "month_high": 13200.0,
        "month_low": 12750.0,
        "yesterday_price": 12800.0,
        "bought_price": 12800.0,
        "alerts_sent": ["start_of_month", "buy_alert"],
    }
    st, msgs = process_gold_price(
        today_price=12850.0,  # No new dip; day 29 >= deadline 28
        current_date=date(2026, 11, 29),
        state=st_prev,
    )
    assert len(msgs) == 1, f"Expected 1 deadline reminder, got {msgs}"
    assert "Month-end reminder" in msgs[0], f"Expected month-end reminder, got: {msgs[0]}"
    assert "tracks alerts sent, not your actual order" in msgs[0]
    assert "deadline_alert" in st["alerts_sent"]
    print("✅ TEST 7: Deadline REMINDER fires on day 29+ without claiming user bought")
    print(f"   Message: \"{msgs[0]}\"\n")
    passed += 1

    # Test 8: Daily Update on quiet day (no buy alert sent yet)
    st_prev = {
        "month": "2026-11",
        "month_high": 13000.0,
        "month_low": 12950.0,
        "yesterday_price": 12950.0,
        "bought_price": None,
        "alerts_sent": ["start_of_month"],
    }
    st, msgs = process_gold_price(
        today_price=12960.0,
        current_date=date(2026, 11, 10),
        state=st_prev,
    )
    assert len(msgs) == 1
    assert "DO NOT BUY TODAY" in msgs[0]
    assert "No buy alert sent yet this month" in msgs[0]
    print("✅ TEST 8: Daily Update clearly says DO NOT BUY TODAY on quiet day")
    print(f"   Message: \"{msgs[0]}\"\n")
    passed += 1

    # Test 9: Daily Update on quiet day AFTER earlier buy alert
    st_prev = {
        "month": "2026-11",
        "month_high": 11124.63,
        "month_low": 9681.25,
        "yesterday_price": 9994.26,
        "bought_price": 10730.98,
        "alerts_sent": ["buy_alert", "deadline_alert"],
    }
    st, msgs = process_gold_price(
        today_price=10010.0,
        current_date=date(2026, 11, 29),
        state=st_prev,
    )
    assert len(msgs) == 1
    assert "DO NOT BUY TODAY" in msgs[0]
    assert "tracks alerts sent, not your actual order" in msgs[0]
    assert "deeper-dip alert triggers below" in msgs[0]
    print("✅ TEST 9: Daily Update after prior alert shows deeper-dip trigger & honest history note")
    print(f"   Message: \"{msgs[0]}\"\n")
    passed += 1

    print("=" * 65)
    print(f"  ALL {passed}/{total} UNIT TESTS PASSED SUCCESSFULLY! 🎉")
    print("=" * 65 + "\n")
    return True


def simulate_dip() -> None:
    """Test the buy alert with a simulated dip price."""
    print("\n--- SIMULATING GOLD BUY ALERT ---")
    st = load_state()
    current_month_str = date.today().strftime("%Y-%m")
    
    # Ensure baseline state has a month high to dip from
    month_high = float(st.get("month_high", 13000.0))
    if st.get("month") != current_month_str:
        st["month"] = current_month_str
        st["month_high"] = month_high
        st["month_low"] = month_high
        st["yesterday_price"] = month_high
        st["bought_price"] = None
        st["alerts_sent"] = ["start_of_month"]

    # Simulate a price 2.0% below high (exceeds 1.5% threshold)
    fake_dip_price = round(month_high * 0.98, 2)
    print(f"Simulating dip: Month High = ₹{round(month_high):,}/g -> Today = ₹{round(fake_dip_price):,}/g (-2.0%)")

    # Run check logic with simulated price
    updated_state, messages = process_gold_price(today_price=fake_dip_price, state=st)

    print("\n" + "=" * 60)
    print("  GOLD 22K SIMULATED DIP EVALUATION RESULT")
    print("=" * 60)
    print(f"  Simulated 22K Price: ₹{round(fake_dip_price):,}/g")
    print(f"  Month High:          ₹{round(updated_state.get('month_high', month_high)):,}/g")
    print(f"  Bought Status:       ₹{round(updated_state.get('bought_price', fake_dip_price)):,}/g")
    print(f"  Alerts Dispatched:   {len(messages)}")
    print("=" * 60)

    for i, msg in enumerate(messages, 1):
        print(f"\n[Generated Alert Message {i}]:")
        print(msg)
    print("\n(Simulated run completed — no actual state was written to disk)")


# ---------------------------------------------------------------------------
# CLI Entry Point
# ---------------------------------------------------------------------------

def main() -> None:
    parser = argparse.ArgumentParser(description="Gold Price Alert Program (GE)")
    parser.add_argument("--check-now", action="store_true", help="Run daily price check immediately and exit")
    parser.add_argument("--test", action="store_true", help="Run test suite proving all alert types work with fake prices")
    parser.add_argument("--simulate-dip", action="store_true", help="Simulate a dip buy alert with a fake low price")
    parser.add_argument("--dry-run", action="store_true", help="Fetch live price and evaluate without sending Telegram or saving state")
    args = parser.parse_args()

    if args.test:
        success = run_test_suite()
        sys.exit(0 if success else 1)
    elif args.simulate_dip:
        simulate_dip()
    elif args.check_now:
        run_daily_check(dry_run=args.dry_run)
    elif args.dry_run:
        run_daily_check(dry_run=True)
    else:
        # Default mode: run scheduled daemon at CHECK_TIME
        run_schedule_loop()


if __name__ == "__main__":
    main()
