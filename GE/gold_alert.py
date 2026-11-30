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
from datetime import date, datetime, timedelta, timezone
import json
import logging
import math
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
_STATE_FILE = Path(os.getenv("GOLD_STATE_FILE", str(_BASE_DIR / "gold_state.json")))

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
CHECK_TIME = os.getenv("CHECK_TIME", "12:35")
# Gold shop savings accounts (₹ each) — message shows grams of 22K each amount reserves today
SHOP_ACCOUNTS = [int(x) for x in os.getenv("SHOP_ACCOUNTS", "11000,11000").split(",") if x.strip()]
IBJA_URL = "https://ibjarates.com/"
RETRY_GAP_SECONDS = int(os.getenv("RETRY_GAP_SECONDS", "300"))

# IST is a fixed UTC+05:30 offset (no DST): identical on Windows and UTC Linux, no tzdata needed
IST = timezone(timedelta(hours=5, minutes=30))

# Sanity bounds — reject null/0/absurd API values BEFORE they can mutate state or fake a dip
USD_OZ_MIN, USD_OZ_MAX = 500.0, 20000.0       # gold spot, USD per troy oz
USD_INR_MIN, USD_INR_MAX = 50.0, 200.0        # FX rate
INR_22K_MIN, INR_22K_MAX = 1000.0, 100000.0   # 22K INR per gram
MAX_DAILY_MOVE_PCT = float(os.getenv("MAX_DAILY_MOVE_PCT", "15"))  # bigger 1-day jump = bad data
TROY_OZ_GRAMS = 31.1035
PURITY_22K = 0.916
_EPS = 1e-6


def today_ist() -> date:
    """Current calendar date in India, independent of the host timezone."""
    return datetime.now(IST).date()


def _lte(a: float, b: float) -> bool:
    """Float-safe a <= b (tolerates representation noise like 12805.000000000002)."""
    return a <= b + _EPS


def _is_finite_number(x) -> bool:
    return isinstance(x, (int, float)) and not isinstance(x, bool) and math.isfinite(x)


def is_valid_22k_price(p) -> bool:
    try:
        p = float(p)
    except (TypeError, ValueError):
        return False
    return math.isfinite(p) and INR_22K_MIN <= p <= INR_22K_MAX


def _ordinal(n: int) -> str:
    suffix = "th" if 10 <= n % 100 <= 20 else {1: "st", 2: "nd", 3: "rd"}.get(n % 10, "th")
    return f"{n}{suffix}"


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
    """Fetch gold spot price in USD per troy ounce from gold-api.com (validated)."""
    url = "https://api.gold-api.com/price/XAU"
    resp = requests.get(url, timeout=20)
    resp.raise_for_status()
    data = resp.json()
    price = data.get("price") if isinstance(data, dict) else None
    try:
        price = float(price)
    except (TypeError, ValueError):
        raise ValueError(f"Invalid response from gold-api: {data}")
    if not (math.isfinite(price) and USD_OZ_MIN <= price <= USD_OZ_MAX):
        raise ValueError(f"gold-api returned implausible XAU price: {price}")
    return price


def fetch_usd_inr_rate() -> float:
    """Fetch USD-INR exchange rate from open.er-api.com (validated)."""
    url = "https://open.er-api.com/v6/latest/USD"
    resp = requests.get(url, timeout=20)
    resp.raise_for_status()
    data = resp.json()
    if not isinstance(data, dict) or data.get("result", "success") != "success":
        raise ValueError(f"FX API error response: {data}")
    rates = data.get("rates") or {}
    inr = rates.get("INR")
    try:
        inr = float(inr)
    except (TypeError, ValueError):
        raise ValueError("INR exchange rate missing from FX response")
    if not (math.isfinite(inr) and USD_INR_MIN <= inr <= USD_INR_MAX):
        raise ValueError(f"FX API returned implausible USDINR rate: {inr}")
    return inr


def calculate_22k_inr_per_gram(usd_oz: float, usd_inr: float) -> tuple[float, float]:
    """
    Convert USD/oz to INR/g:
    1 troy ounce = 31.1035 grams
    24K INR/g = usd_oz * usd_inr / 31.1035
    22K INR/g = 24K * 0.916   (computed from the UNROUNDED 24K value)
    """
    price_24k = (usd_oz * usd_inr) / TROY_OZ_GRAMS
    price_22k = price_24k * PURITY_22K
    return round(price_24k, 2), round(price_22k, 2)


def parse_ibja_html(page: str) -> dict[str, dict[date, tuple[float, float]]]:
    """
    Parse IBJA's AM and PM rate tables (₹ per 10 g) into
    {"am": {date: (24K_per_g, 22K_per_g)}, "pm": {...}}  (999 = 24K, 916 = 22K).
    """
    import html as _html
    import re as _re
    out: dict[str, dict[date, tuple[float, float]]] = {"am": {}, "pm": {}}
    for sess in ("am", "pm"):
        i = page.find(f'id="tab-{sess}"')
        if i < 0:
            continue
        j = page.find("</table>", i)
        seg = page[i:j if j > 0 else i + 20000]
        header: list[str] | None = None
        for row in _re.findall(r"<tr[^>]*>(.*?)</tr>", seg, flags=_re.S):
            cells = [_html.unescape(_re.sub(r"<[^>]+>", "", c)).strip()
                     for c in _re.findall(r"<t[hd][^>]*>(.*?)</t[hd]>", row, flags=_re.S)]
            if not cells:
                continue
            if header is None and "999" in cells and "916" in cells:
                header = cells
                continue
            if header is None or not _re.fullmatch(r"\d{2}/\d{2}/\d{4}", cells[0]):
                continue
            try:
                d = datetime.strptime(cells[0], "%d/%m/%Y").date()
                p999 = float(cells[header.index("999")].replace(",", "")) / 10.0
                p916 = float(cells[header.index("916")].replace(",", "")) / 10.0
            except (ValueError, IndexError):
                continue
            if is_valid_22k_price(p916) and p999 > p916:
                out[sess][d] = (round(p999, 2), round(p916, 2))
    return out


def fetch_ibja_rates(retries: int = 3, retry_gap_sec: int = 20) -> dict[str, dict[date, tuple[float, float]]]:
    """Download and parse IBJA benchmark rates (the rates Indian jewellers use)."""
    last_err: Exception | None = None
    for attempt in range(1, retries + 1):
        try:
            resp = requests.get(IBJA_URL, timeout=30, headers={
                "User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 Chrome/120 Safari/537.36"})
            resp.raise_for_status()
            rates = parse_ibja_html(resp.text)
            if not rates["am"] and not rates["pm"]:
                raise ValueError("IBJA page had no rate tables (layout changed?)")
            return rates
        except Exception as exc:
            last_err = exc
            logger.warning("IBJA fetch attempt %d/%d failed: %s", attempt, retries, exc)
            if attempt < retries:
                time.sleep(retry_gap_sec)
    raise RuntimeError(f"Could not fetch IBJA gold rates: {last_err}")


def ibja_today(rates: dict, today: date) -> tuple[float, float, tuple[date, float] | None] | None:
    """Today's AM (24K, 22K, (prev_date, prev_22K)) or None if today's AM rate isn't published yet."""
    am = rates.get("am", {})
    if today not in am:
        return None
    p24, p22 = am[today]
    prev_days = sorted(d for d in am if d < today)
    prev = (prev_days[-1], am[prev_days[-1]][1]) if prev_days else None
    return p24, p22, prev


def format_price_block(p22: float, p24: float | None, rate_date: date | None,
                       shop_accounts: list[int] | None = None) -> str:
    """Indian price lines + grams of 22K each shop account amount reserves at today's rate."""
    accounts = SHOP_ACCOUNTS if shop_accounts is None else shop_accounts
    when = f" (IBJA AM, {rate_date.strftime('%d %b %Y')})" if rate_date else ""
    line24 = f" | 24K ₹{round(p24):,}/g" if p24 else ""
    lines = [f"💰 India rate{when}: 22K ₹{round(p22):,}/g{line24}"]
    if accounts and p22 > 0:
        each = " · ".join(f"₹{a:,} → {a / p22:.3f} g" for a in accounts)
        total = sum(accounts)
        lines.append(f"🏪 Shop (22K): {each}" + (f" · total ₹{total:,} → {total / p22:.3f} g" if len(accounts) > 1 else ""))
    lines.append("📈 Gold ETF: buy before 3:30 PM today. Shop rate may be slightly above IBJA; GST extra.")
    return "\n".join(lines)


def get_live_gold_price(
    retries: int = 3,
    retry_gap_sec: int = RETRY_GAP_SECONDS,
    reference_price: float | None = None,
) -> tuple[float, float]:
    """
    Fetch 24K and 22K prices with retry logic and sanity checks.
    Retries up to 3 times with gap. Prices outside sane bounds, or a 1-day move larger
    than MAX_DAILY_MOVE_PCT vs reference_price, are rejected as bad data (never a fake dip).
    If all attempts fail, sends a failure alert to Telegram and raises RuntimeError.
    """
    last_err: Exception | None = None
    for attempt in range(1, retries + 1):
        try:
            logger.info("Fetching live gold price (attempt %d/%d)...", attempt, retries)
            usd_oz = fetch_usd_gold_oz()
            usd_inr = fetch_usd_inr_rate()
            p24k, p22k = calculate_22k_inr_per_gram(usd_oz, usd_inr)
            if not is_valid_22k_price(p22k):
                raise ValueError(f"Computed 22K price out of sane range: {p22k}")
            if reference_price is not None and is_valid_22k_price(reference_price):
                move_pct = abs(p22k - reference_price) / reference_price * 100.0
                if move_pct > MAX_DAILY_MOVE_PCT:
                    raise ValueError(
                        f"Suspicious 1-day move of {move_pct:.1f}% (₹{reference_price:.2f} -> ₹{p22k:.2f}); "
                        f"exceeds {MAX_DAILY_MOVE_PCT}% sanity limit"
                    )
            logger.info("Spot: USD $%.2f/oz | USDINR: %.2f | 24K: ₹%.2f/g | 22K: ₹%.2f/g",
                        usd_oz, usd_inr, p24k, p22k)
            return p24k, p22k
        except Exception as exc:
            last_err = exc
            logger.warning("Attempt %d failed: %s", attempt, exc)
            if attempt < retries:
                logger.info("Waiting %d seconds before next attempt...", retry_gap_sec)
                time.sleep(retry_gap_sec)

    fail_msg = f"Gold price check failed today, will try again tomorrow. (Reason: {last_err})"
    logger.error("All %d price fetch attempts failed: %s. Sending notification.", retries, last_err)
    send_telegram(fail_msg)
    raise RuntimeError(f"Could not fetch gold price after {retries} attempts: {last_err}")


# ---------------------------------------------------------------------------
# State Management
# ---------------------------------------------------------------------------

def load_state(filepath: Path = _STATE_FILE) -> dict:
    """Load persistent state from JSON file. A corrupt file is backed up, not silently lost."""
    if not filepath.exists():
        return {}
    try:
        data = json.loads(filepath.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            raise ValueError("state root is not a JSON object")
        return data
    except Exception as exc:
        backup = filepath.with_suffix(".corrupt.json")
        try:
            filepath.replace(backup)
        except OSError:
            pass
        logger.error("Could not read %s: %s. Backed up to %s and starting fresh.", filepath, exc, backup)
        send_telegram(f"⚠️ Gold alert state file was corrupt ({exc}); starting fresh this month.")
        return {}


def save_state(state: dict, filepath: Path = _STATE_FILE) -> None:
    """Atomically save persistent state to JSON (no truncated file on crash)."""
    filepath.parent.mkdir(parents=True, exist_ok=True)
    tmp = filepath.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(state, indent=2), encoding="utf-8")
    os.replace(tmp, filepath)


# ---------------------------------------------------------------------------
# Alert Message Formatters (exact wording specified)
# ---------------------------------------------------------------------------

def format_start_of_month_msg(month_year: str, price: float, dip_pct: float, deadline_day: int) -> str:
    return (
        f"Gold watch started for {month_year}. Price today: 22K ₹{round(price):,}/g. "
        f"I will alert you if it falls {dip_pct}% below this month's highest price. "
        f"If no dip comes, I will alert you on the {_ordinal(deadline_day)}."
    )


def format_buy_alert_msg(price: float, drop_pct: float, high: float, amount: int) -> str:
    return (
        f"BUY ALERT: Gold 22K is ₹{round(price):,}/g today, down {drop_pct:.1f}% from this month's "
        f"high of ₹{round(high):,}/g. Time to invest your ₹{amount:,}."
    )


def format_deadline_alert_msg(day: int, amount: int, price: float) -> str:
    return (
        f"BUY TODAY: No dip came this month. Today is the {_ordinal(day)}. "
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
    price_24k: float | None = None,
    rate_date: date | None = None,
    shop_accounts: list[int] | None = None,
) -> tuple[dict, list[str]]:
    """
    Pure evaluation logic for a daily gold price observation.
    Returns (updated_state, messages_to_send).

    Idempotent per calendar day: running twice on the same IST date never
    overwrites the previous-day reference price and never re-sends alerts.
    """
    if not is_valid_22k_price(today_price):
        raise ValueError(f"Refusing to evaluate invalid 22K price: {today_price!r}")
    today_price = round(float(today_price), 2)

    now = current_date or today_ist()
    today_str = now.isoformat()
    current_month_str = now.strftime("%Y-%m")
    month_display = now.strftime("%B %Y")
    day_of_month = now.day

    # Determine last day of the month; deadline never falls beyond it (e.g. DEADLINE_DAY=30 in Feb)
    _, last_day = calendar.monthrange(now.year, now.month)
    is_last_day = (day_of_month == last_day)
    effective_deadline = max(1, min(int(deadline_day), last_day))

    st = dict(state or {})
    messages: list[str] = []

    # --- Previous-day reference price (same-day re-run safe) ---------------
    last_check_date = st.get("last_check_date")
    if last_check_date == today_str:
        # Re-run on the same day: keep the reference computed on the first run today
        reference_price = st.get("yesterday_price")
    elif last_check_date is None:
        # Legacy state (pre-fix): yesterday_price held the last checked price
        reference_price = st.get("last_price", st.get("yesterday_price"))
    else:
        reference_price = st.get("last_price")
    if reference_price is not None and not is_valid_22k_price(reference_price):
        reference_price = None
    yesterday_price = float(reference_price) if reference_price is not None else None

    # 1. Month Rollover check
    rolled_over = st.get("month") != current_month_str
    if rolled_over:
        logger.info("New month detected (%s -> %s). Resetting monthly tracking.",
                    st.get("month"), current_month_str)
        # Month-end summary for the previous month is sent here, on the first run of the new month.
        prev_month = st.get("month")
        if prev_month and "month_summary" not in set(st.get("alerts_sent", [])) \
                and st.get("month_high") is not None and st.get("month_low") is not None:
            try:
                prev_display = datetime.strptime(prev_month, "%Y-%m").strftime("%B %Y")
            except ValueError:
                prev_display = prev_month
            messages.append(format_month_summary_msg(
                prev_display, float(st["month_high"]), float(st["month_low"]), st.get("bought_price")))
        st = {
            "month": current_month_str,
            "month_high": today_price,
            "month_low": today_price,
            "start_price": today_price,
            "bought_price": None,
            "last_buy_price": None,
            "alerts_sent": [],
        }

    alerts_sent = set(st.get("alerts_sent", []))
    month_high = float(st.get("month_high", today_price))
    month_low = float(st.get("month_low", today_price))
    bought_price = st.get("bought_price")

    # Update month high and low
    month_high = max(month_high, today_price)
    month_low = min(month_low, today_price)
    st["month_high"] = month_high
    st["month_low"] = month_low

    # 2. Start of Month alert (1st of month, or first check of a new month if the 1st was missed)
    if "start_of_month" not in alerts_sent and (day_of_month == 1 or rolled_over):
        msg = format_start_of_month_msg(month_display, today_price, dip_percent, effective_deadline)
        messages.append(msg)
        alerts_sent.add("start_of_month")

    # 3. Buy Decision — strictly ONE buy alert per month
    has_bought = (bought_price is not None) or ("buy_alert" in alerts_sent)

    if not has_bought:
        # Rule A: Dip below month high (1.5%+): today <= MONTH_HIGH * 0.985
        dip_threshold = month_high * (1.0 - dip_percent / 100.0)
        is_dip = _lte(today_price, dip_threshold)

        # Rule B: One-day fall (1.0%+): today <= yesterday * 0.99
        is_one_day_fall = False
        fall_pct = 0.0
        if yesterday_price is not None:
            fall_threshold = yesterday_price * (1.0 - one_day_fall_percent / 100.0)
            is_one_day_fall = _lte(today_price, fall_threshold)
            fall_pct = (yesterday_price - today_price) / yesterday_price * 100.0

        if is_dip or is_one_day_fall:
            drop_pct = ((month_high - today_price) / month_high) * 100.0
            msg = format_buy_alert_msg(today_price, drop_pct, month_high, monthly_amount)
            if is_one_day_fall and not is_dip:
                msg += f" (Trigger: 1-day fall of {fall_pct:.1f}% from yesterday's ₹{round(yesterday_price):,}/g.)"
            messages.append(msg)
            alerts_sent.add("buy_alert")
            st["bought_price"] = today_price
            st["last_buy_price"] = today_price
            st["buy_alert_date"] = today_str
            has_bought = True
            logger.info("BUY ALERT triggered! (is_dip=%s, is_one_day_fall=%s)", is_dip, is_one_day_fall)

    elif st.get("deeper_dip_date") != today_str and st.get("buy_alert_date") != today_str:
        # Already alerted this month — re-alert (max once per day) if price drops 1.5%+ from YESTERDAY
        is_deeper_dip = False
        if yesterday_price is not None:
            deeper_threshold = yesterday_price * (1.0 - dip_percent / 100.0)
            is_deeper_dip = _lte(today_price, deeper_threshold)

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
            st["deeper_dip_date"] = today_str
            logger.info("DEEPER DIP triggered! Price ₹%.2f vs yesterday ₹%.2f (%.1f%% drop)",
                        today_price, yesterday_price, drop_from_yesterday_pct)

    # Deadline (day >= deadline, capped at month end) — fires once, separate key
    if day_of_month >= effective_deadline and "deadline_alert" not in alerts_sent:
        if not has_bought:
            msg = format_deadline_alert_msg(day_of_month, monthly_amount, today_price)
            messages.append(msg)
            alerts_sent.add("buy_alert")
            alerts_sent.add("deadline_alert")
            st["bought_price"] = today_price
            st["last_buy_price"] = today_price
            st["buy_alert_date"] = today_str
            has_bought = True
            logger.info("DEADLINE BUY ALERT triggered on day %d!", day_of_month)
        else:
            bp = st.get("bought_price")
            alert_note = (
                f"A BUY ALERT was sent earlier this month at ₹{round(bp):,}/g"
                if bp is not None
                else "A BUY ALERT was already sent earlier this month"
            )
            msg = (
                f"📅 Month-end reminder (Day {day_of_month}): {alert_note} "
                f"(program only tracks alerts sent, not your actual order). "
                f"If you already invested, no action needed; if not, invest your ₹{monthly_amount:,} "
                f"{'TODAY (last day of the month)' if is_last_day else 'before month-end'}. "
                f"Today 22K is ₹{round(today_price):,}/g. Month high: ₹{round(month_high):,}/g."
            )
            messages.append(msg)
            alerts_sent.add("deadline_alert")
            logger.info("DEADLINE REMINDER sent on day %d (prior alert recorded).", day_of_month)

    # 4. End of Month Summary is sent on the FIRST run of the next month (see rollover above),
    #    so it never says "month over" while the last day is still in progress.

    # 5. Daily Status — once per day, only if no other message was generated today
    if not messages and st.get("status_sent_date") != today_str and last_check_date != today_str:
        bp = st.get("bought_price")
        if has_bought:
            price_note = f" at ₹{round(bp):,}/g" if bp is not None else ""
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
        st["status_sent_date"] = today_str

    # Persist day-keyed prices: yesterday_price = reference for TODAY (stable across re-runs)
    st["yesterday_price"] = yesterday_price
    st["last_price"] = today_price
    st["last_check_date"] = today_str
    st["alerts_sent"] = sorted(alerts_sent)

    # Every message except the month summary carries today's India price + shop grams
    block = format_price_block(today_price, price_24k, rate_date, shop_accounts)
    messages = [m if m.startswith("Gold month over") else f"{m}\n\n{block}" for m in messages]
    return st, messages


# ---------------------------------------------------------------------------
# Execution Modes
# ---------------------------------------------------------------------------

def run_daily_check(dry_run: bool = False, simulated_price: float | None = None,
                    current_date: date | None = None) -> bool:
    """
    Run one single daily check. Returns True on success.

    State is saved ONLY if every message was delivered, so a Telegram outage never
    marks a buy alert as "sent" when it wasn't (the next run retries instead).
    """
    logger.info("Starting Gold Price Daily Check...")
    st = load_state()
    ref = st.get("last_price", st.get("yesterday_price"))

    p24k: float | None = None
    rate_date: date | None = None
    if simulated_price is not None:
        p22k = simulated_price
        logger.info("Using SIMULATED 22K gold price: ₹%.2f/g", p22k)
    else:
        today = current_date or today_ist()
        try:
            rates = fetch_ibja_rates()
        except Exception as exc:
            if st.get("fail_notified") != today.isoformat() and send_telegram(
                    f"⚠️ Gold rate check failed ({exc}). Will retry in 30 min."):
                st["fail_notified"] = today.isoformat()
                save_state(st)
            raise
        found = ibja_today(rates, today)
        if found is None:
            logger.info("IBJA AM rate for %s not published yet (holiday or too early) — nothing to do.", today)
            return True
        p24k, p22k, prev = found
        rate_date = today
        if prev and st.get("last_check_date") != today.isoformat():
            # "Yesterday" = previous IBJA publishing day's official rate (not our sampling time)
            st["last_price"], st["last_check_date"] = prev[1], prev[0].isoformat()
        logger.info("IBJA %s AM: 24K ₹%.2f/g | 22K ₹%.2f/g | prev %s", today, p24k, p22k, prev)

    updated_state, messages = process_gold_price(today_price=p22k, state=st, current_date=current_date,
                                                  price_24k=p24k, rate_date=rate_date)

    print("\n" + "=" * 60)
    print("  GOLD 22K DAILY EVALUATION RESULT")
    print("=" * 60)
    print(f"  Today's 22K Price:  ₹{round(p22k):,}/g")
    print(f"  Month High:         ₹{round(updated_state.get('month_high', p22k)):,}/g")
    print(f"  Month Low:          ₹{round(updated_state.get('month_low', p22k)):,}/g")
    print(f"  Bought Status:      {updated_state.get('bought_price') or 'Not yet bought this month'}")
    print(f"  Alerts Dispatched:  {len(messages)}")
    print("=" * 60)

    all_sent = True
    for i, msg in enumerate(messages, 1):
        print(f"\n[Message {i}]:")
        print(msg)
        if not dry_run and not send_telegram(msg):
            all_sent = False

    if dry_run:
        logger.info("Dry run complete — state NOT saved, no Telegram messages sent.")
        return True
    if not all_sent:
        logger.error("One or more Telegram messages failed — state NOT saved so the next run retries.")
        return False
    save_state(updated_state)
    logger.info("State saved to %s", _STATE_FILE)
    return True


def run_schedule_loop() -> None:
    """Run continuously, triggering a check once per day at CHECK_TIME **IST**
    (independent of the host machine's timezone)."""
    hh, mm = (int(x) for x in CHECK_TIME.split(":"))
    logger.info("Gold Alert scheduler started. Daily check scheduled at %s IST.", CHECK_TIME)
    print(f"🤖 Gold Alert service running. Scheduled every day at {CHECK_TIME} IST.")
    print("Press Ctrl+C to stop.")

    last_run_day: date | None = None
    while True:
        now = datetime.now(IST)
        if (now.hour, now.minute) >= (hh, mm) and last_run_day != now.date():
            last_run_day = now.date()
            try:
                run_daily_check()
            except Exception:
                logger.exception("Daily check failed")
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
    total = 12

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
    assert not any("Gold month over" in m for m in msgs), f"Summary must wait for next month: {msgs}"
    st, msgs = process_gold_price(today_price=12950.0, current_date=date(2026, 12, 1), state=st)
    assert any("Gold month over: November 2026" in m for m in msgs), f"Expected month summary, got {msgs}"
    summary_msg = next(m for m in msgs if "Gold month over" in m)
    assert "High ₹13,200/g" in summary_msg
    assert "Low ₹12,750/g" in summary_msg
    assert "First buy alert sent at ₹12,800/g" in summary_msg
    print("✅ TEST 5: Month-End Summary on First Run of Next Month")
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

    # Test 10: Same-day re-run is idempotent (no duplicates, yesterday_price preserved)
    st_prev = {
        "month": "2026-11", "month_high": 13000.0, "month_low": 12950.0,
        "bought_price": None, "alerts_sent": ["start_of_month"],
        "last_price": 12990.0, "last_check_date": "2026-11-09",
    }
    st1, msgs1 = process_gold_price(today_price=12700.0, current_date=date(2026, 11, 10), state=st_prev)
    st2, msgs2 = process_gold_price(today_price=12700.0, current_date=date(2026, 11, 10), state=st1)
    assert sum(m.startswith("BUY ALERT") for m in msgs1) == 1
    assert msgs2 == [], f"Re-run must not re-send: {msgs2}"
    assert st2["yesterday_price"] == 12990.0
    print("✅ TEST 10: Same-day --check-now re-run sends nothing and keeps yesterday_price")
    passed += 1

    # Test 11: Feb 28 (non-leap) = deadline AND last day -> one BUY TODAY + summary
    st_prev = {
        "month": "2027-02", "month_high": 13000.0, "month_low": 12950.0,
        "bought_price": None, "alerts_sent": ["start_of_month"],
        "last_price": 12990.0, "last_check_date": "2027-02-27",
    }
    st, msgs = process_gold_price(today_price=12990.0, current_date=date(2027, 2, 28), state=st_prev,
                                  deadline_day=28)
    assert sum(m.startswith("BUY TODAY") for m in msgs) == 1
    assert not any("Gold month over" in m for m in msgs)
    _, msgs = process_gold_price(today_price=13000.0, current_date=date(2027, 3, 1), state=st)
    assert any("Gold month over: February 2027" in m and "₹12,990" in m for m in msgs)
    print("✅ TEST 11: Feb 28 deadline; month-end summary on Mar 1")
    passed += 1

    # Test 12: Invalid API price is rejected before touching state
    try:
        process_gold_price(today_price=0.0, current_date=date(2026, 11, 10), state=st_prev)
        raise AssertionError("price 0 should be rejected")
    except ValueError:
        pass
    print("✅ TEST 12: Invalid price (0) rejected before any state mutation")
    passed += 1

    print("=" * 65)
    print(f"  ALL {passed}/{total} UNIT TESTS PASSED SUCCESSFULLY! 🎉")
    print("=" * 65 + "\n")
    return True


def simulate_dip() -> None:
    """Test the buy alert with a simulated dip price."""
    print("\n--- SIMULATING GOLD BUY ALERT ---")
    st = load_state()
    current_month_str = today_ist().strftime("%Y-%m")
    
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
    elif args.check_now or args.dry_run:
        try:
            ok = run_daily_check(dry_run=args.dry_run)
        except Exception as exc:
            logger.error("Gold check failed: %s", exc)
            ok = False
        sys.exit(0 if ok else 1)
    else:
        # Default mode: run scheduled daemon at CHECK_TIME
        run_schedule_loop()


if __name__ == "__main__":
    main()
