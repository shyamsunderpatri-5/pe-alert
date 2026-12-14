"""
Gold Price Alert Program (GE)
=============================
Watches the 22K gold price in India daily and sends Telegram alerts when
an optimal buying opportunity occurs.

Price: IBJA AM rate, 916 (22K) and 999 (24K), ₹ per gram.
Two buys per month (₹11,000 + ₹11,000):
1. Buy 1 (1st-15th): 22K <= 30-day average * (1 - BELOW_AVG_PCT/100) (default 3%); else on the 15th.
2. Buy 2 (any day after Buy 1, by the 28th): 22K <= Buy 1 * (1 - BUY2_BELOW_BUY1_PCT/100),
   or the 30-day-average rule while 22K <= Buy 1; else on the 28th.
The 30-day average comes from IBJA's daily history, so it carries across months.

Messages are sent only for a buy situation: a buy instruction (dip or deadline), gold entering the buy zone
(>= 3% below the 30-day average) or the strong-buy zone (>= 5%), a reminder every 7 days while it stays there,
and one "buy zone ended" note. No daily status, start-of-month or month-end messages.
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

import share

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
# Buy signal: 22K at least BELOW_AVG_PCT % below its average over the last AVG_DAYS calendar days
# (spans month boundaries — replaced the old month-high dip / one-day-fall rules on 2026-12-01)
BELOW_AVG_PCT = float(os.getenv("BELOW_AVG_PCT", "3.0"))
# Buy zones (messages only when gold ENTERS a zone, moves to a stronger one, every ZONE_REMIND_DAYS while in it,
# and once when it leaves): buy = 22K >= BELOW_AVG_PCT % below the 30-day average, strong = STRONG_BELOW_AVG_PCT %
STRONG_BELOW_AVG_PCT = float(os.getenv("STRONG_BELOW_AVG_PCT", "5.0"))
ZONE_REMIND_DAYS = int(os.getenv("ZONE_REMIND_DAYS", "7"))
AVG_DAYS = int(os.getenv("AVG_DAYS", "30"))
DEADLINE_DAY = int(os.getenv("DEADLINE_DAY", "28"))
CHECK_TIME = os.getenv("CHECK_TIME", "12:35")
# Gold shop savings accounts (₹ each) — message shows grams of 22K each amount reserves today
SHOP_ACCOUNTS = [int(x) for x in os.getenv("SHOP_ACCOUNTS", "11000,11000").split(",") if x.strip()]
# Two-buy monthly plan: fixed amounts, Buy 1 deadline (1st..15th), Buy 2 deadline (16th..28th)
BUY_AMOUNTS = [int(x) for x in os.getenv("BUY_AMOUNTS", "11000,11000").split(",") if x.strip()]
BUY1_DEADLINE = int(os.getenv("BUY1_DEADLINE", "15"))
BUY2_DEADLINE = int(os.getenv("BUY2_DEADLINE", os.getenv("DEADLINE_DAY", "28")))
BUY2_BELOW_BUY1_PCT = float(os.getenv("BUY2_BELOW_BUY1_PCT", "1.0"))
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

def send_telegram(text: str, token: str | None = None, chat_id: str | None = None,
                  parse_mode: str | None = None) -> bool:
    """Send a message via Telegram Bot API (plain text unless parse_mode, e.g. "HTML", is given)."""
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
    if parse_mode:
        payload["parse_mode"] = parse_mode
        payload["disable_web_page_preview"] = True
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


def parse_ibja_html(page: str, today: date | None = None) -> dict[str, dict[date, tuple[float, float]]]:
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
    _add_today_box(page, out, today)
    return out


def _add_today_box(page: str, out: dict[str, dict[date, tuple[float, float]]],
                   today: date | None = None) -> None:
    """
    IBJA's AM/PM history tables sometimes lag a day behind (seen 2026-12-01) while the
    "today" box (lblGold999_AM etc.) already has the new rate. The box carries no date, so
    take it from the gold chart's last label, and only trust it when the chart's last 999
    value matches the box's AM or PM figure.
    """
    import html as _html
    import json as _json
    import re as _re

    def span(name: str) -> float | None:
        m = _re.search(rf'id="{name}"[^>]*>\s*([\d,]+)', page)
        return float(m.group(1).replace(",", "")) if m else None

    m = _re.search(r'id="HdnGold"\s+value="([^"]*)"', page)
    if not m:
        return
    try:
        chart = _json.loads(_html.unescape(m.group(1)))
        d = datetime.strptime(chart["labels"][-1], "%d/%m/%Y").date()
        chart_999 = float(chart["purity999"][-1])
    except (ValueError, KeyError, IndexError, TypeError):
        return
    box = {s: (span(f"lblGold999_{s.upper()}"), span(f"lblGold916_{s.upper()}")) for s in ("am", "pm")}
    matches_chart = chart_999 in (box["am"][0], box["pm"][0])
    if today is not None and d < today and box["am"][0] and not matches_chart:
        # Chart gets today's point only in the evening (after PM), but our cron runs at noon-3:05 PM
        # (missed alerts on 1 and 2 Dec). IBJA resets the box each morning ("Rates will be uploaded
        # soon"), so a filled box that differs from the chart's last day is today's rate.
        d = today
    elif not matches_chart:
        return
    for sess, (p999, p916) in box.items():
        if d in out[sess] or not p999 or not p916:
            continue
        p999, p916 = p999 / 10.0, p916 / 10.0
        if is_valid_22k_price(p916) and p999 > p916:
            out[sess][d] = (round(p999, 2), round(p916, 2))


def _ibja_pdf_url(page: str) -> str | None:
    """Link to IBJA's official 30-day PDF ("Daily Opening and Closing Market Rate") on the home page."""
    import re as _re
    from urllib.parse import urljoin
    m = _re.search(r'href="([^"]*30DaysPdf/[^"]+\.pdf)"', page)
    return requests.utils.requote_uri(urljoin(IBJA_URL, m.group(1))) if m else None


def parse_ibja_pdf_text(text: str) -> dict:
    """
    Text of IBJA's official 30-day PDF -> {"am": {date: (24K, 22K)}, "pm": {...}, "holidays": {date}}
    in ₹/g (the PDF is per 10 g). A full row is date + 12 numbers: 999, 995, 916, 750, 585, silver,
    each as AM then PM ("-" = not published). A row with 6 numbers has the AM rates only (PM not out yet).
    """
    import re as _re
    out: dict = {"am": {}, "pm": {}, "holidays": set()}
    for line in text.splitlines():
        m = _re.match(r"\s*(\d{2}-[A-Za-z]{3}-\d{2})\s+(.*)$", line)
        if not m:
            continue
        try:
            d = datetime.strptime(m.group(1), "%d-%b-%y").date()
        except ValueError:
            continue
        rest = m.group(2).strip()
        if "holiday" in rest.lower():
            out["holidays"].add(d)
            continue
        toks = rest.split()
        if not toks or not all(_re.fullmatch(r"[\d,]+|-", t) for t in toks):
            continue                                  # SAT / SUN rows
        v = [None if t == "-" else float(t.replace(",", "")) / 10.0 for t in toks]
        if len(v) == 12:
            sessions = {"am": (v[0], v[4]), "pm": (v[1], v[5])}
        elif len(v) == 6:
            sessions = {"am": (v[0], v[2])}
        else:
            logger.warning("IBJA PDF row for %s has %d values — skipped.", d, len(v))
            continue
        for sess, (p999, p916) in sessions.items():
            if p999 and p916 and is_valid_22k_price(p916) and p999 > p916:
                out[sess][d] = (round(p999, 2), round(p916, 2))
    return out


def fetch_ibja_pdf(page: str) -> dict:
    url = _ibja_pdf_url(page)
    if not url:
        raise ValueError("no 30-day PDF link on the IBJA page")
    import io
    from pypdf import PdfReader
    resp = requests.get(url, timeout=60, headers={
        "User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 Chrome/120 Safari/537.36"})
    resp.raise_for_status()
    text = "\n".join(p.extract_text() or "" for p in PdfReader(io.BytesIO(resp.content)).pages)
    parsed = parse_ibja_pdf_text(text)
    if not parsed["am"]:
        raise ValueError("IBJA PDF had no rates (layout changed?)")
    return parsed


def fetch_ibja_rates(retries: int = 3, retry_gap_sec: int = 20,
                     today: date | None = None) -> dict:
    """
    Official IBJA benchmark rates: {"am": {...}, "pm": {...}, "holidays": set, "pdf_ok": bool}.
    The home page gives today's rate (box) and a few days of history; the 30-day PDF gives every
    AM/PM rate for the 30-day average. PDF values win where both have a day (same official data).
    """
    last_err: Exception | None = None
    for attempt in range(1, retries + 1):
        try:
            resp = requests.get(IBJA_URL, timeout=30, headers={
                "User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 Chrome/120 Safari/537.36"})
            resp.raise_for_status()
            rates = parse_ibja_html(resp.text, today)
            rates["holidays"], rates["pdf_ok"] = set(), False
            try:
                pdf = fetch_ibja_pdf(resp.text)
                for sess in ("am", "pm"):
                    rates[sess].update(pdf[sess])
                rates["holidays"], rates["pdf_ok"] = pdf["holidays"], True
            except Exception as exc:
                logger.warning("IBJA 30-day PDF unavailable (%s) — using page + saved AM history.", exc)
            if not rates["am"] and not rates["pm"]:
                raise ValueError("IBJA page had no rate tables (layout changed?)")
            return rates
        except Exception as exc:
            last_err = exc
            logger.warning("IBJA fetch attempt %d/%d failed: %s", attempt, retries, exc)
            if attempt < retries:
                time.sleep(retry_gap_sec)
    raise RuntimeError(f"Could not fetch IBJA gold rates: {last_err}")


def merge_am_history(st: dict, rates: dict, today: date, keep_days: int = 70) -> dict[date, float]:
    """
    Official IBJA AM 22K rates seen so far, saved in state (am_history) so the 30-day average stays
    exact even on a day the PDF can't be downloaded. Returns {date: 22K ₹/g}.
    """
    hist: dict[date, float] = {}
    for k, v in (st.get("am_history") or {}).items():
        try:
            hist[date.fromisoformat(k)] = float(v)
        except (ValueError, TypeError):
            continue
    hist.update({d: v[1] for d, v in (rates or {}).get("am", {}).items()})
    cutoff = today - timedelta(days=keep_days)
    hist = {d: v for d, v in hist.items() if d >= cutoff and is_valid_22k_price(v)}
    st["am_history"] = {d.isoformat(): round(v, 2) for d, v in sorted(hist.items())}
    return hist


def avg_22k_30d(am_22k: dict[date, float], today: date, days: int = AVG_DAYS,
                min_points: int = 15) -> float | None:
    """
    Average of the official IBJA **AM** 22K rates over the `days` calendar days before today
    (today excluded) — the same session as the daily price it is compared with. None if fewer
    than `min_points` trading days are known (30 calendar days ≈ 20-22 trading days).
    """
    if am_22k and isinstance(next(iter(am_22k.values())), tuple):     # accept rates["am"] too
        am_22k = {d: v[1] for d, v in am_22k.items()}
    start = today - timedelta(days=days)
    vals = [v for d, v in am_22k.items() if start <= d < today]
    if len(vals) < min_points:
        return None
    return round(sum(vals) / len(vals), 2)


def next_buy_trigger(buys: list[dict], avg: float | None, below_avg_pct: float = BELOW_AVG_PCT,
                     below_pct: float = BUY2_BELOW_BUY1_PCT) -> tuple[float | None, str]:
    """
    The 22K price at or below which the NEXT buy triggers, and why. Used by the daily alert and
    by /gold, so both always show the same number.
      Buy 1: 22K <= avg x (1 - 3%)
      Buy 2: 22K <= Buy1 x (1 - 1%), or 22K <= avg x (1 - 3%) while not above Buy 1
    """
    avg_level = avg * (1.0 - below_avg_pct / 100.0) if avg else None
    if not buys:
        return avg_level, (f"{below_avg_pct:g}% below {AVG_DAYS}-day avg ₹{round(avg):,}" if avg else "")
    b1 = float(buys[0]["price"])
    lvl, why = b1 * (1 - below_pct / 100), f"{below_pct:g}% below Buy 1"
    if avg_level and min(avg_level, b1) > lvl:
        lvl, why = min(avg_level, b1), f"{below_avg_pct:g}% below {AVG_DAYS}-day avg ₹{round(avg):,}, not above Buy 1"
    return lvl, why


def ibja_today(rates: dict, today: date) -> tuple[float, float, tuple[date, float] | None] | None:
    """Today's AM (24K, 22K, (prev_date, prev_22K)) or None if today's AM rate isn't published yet."""
    am = rates.get("am", {})
    if today not in am:
        return None
    p24, p22 = am[today]
    prev_days = sorted(d for d in am if d < today)
    prev = (prev_days[-1], am[prev_days[-1]][1]) if prev_days else None
    return p24, p22, prev


# After this IST time (the last cron run), a day with no official IBJA AM rate gets a "no rate" notice.
NO_RATE_NOTICE_AFTER = os.getenv("NO_RATE_NOTICE_AFTER", "15:00")


def _past_no_rate_time() -> bool:
    hh, mm = (int(x) for x in NO_RATE_NOTICE_AFTER.split(":"))
    now = datetime.now(IST)
    return (now.hour, now.minute) >= (hh, mm)


def format_price_block(p22: float, p24: float | None, rate_date: date | None,
                       shop_accounts: list[int] | None = None, rate_source: str = "IBJA AM",
                       market: dict | None = None) -> str:
    """
    Indian price lines + grams of 22K each shop account amount reserves at today's rate.
    market (optional, live extras): {"khazana_22k": float, "goldbees": {"price", "prev_close", "time"}}.
    With a Khazana rate, grams are computed at Khazana's actual rate (GST included).
    """
    accounts = SHOP_ACCOUNTS if shop_accounts is None else shop_accounts
    market = market or {}
    when = f" ({rate_source}, {rate_date.strftime('%d %b %Y')})" if rate_date else ""
    line24 = f" | 24K ₹{round(p24):,}/g" if p24 else ""
    lines = [f"💰 India rate{when}: 22K ₹{round(p22):,}/g{line24}"]
    shop = market.get("khazana_22k")
    shop_rate = shop if shop and shop > 0 else p22
    if shop:
        lines.append(f"🏪 Khazana app now: 22K ₹{shop:,.0f}/g (GST incl.)")
    if accounts and shop_rate > 0:
        each = " · ".join(f"₹{a:,} → {a / shop_rate:.3f} g" for a in accounts)
        total = sum(accounts)
        lines.append(f"🏪 Shop (22K): {each}"
                     + (f" · total ₹{total:,} → {total / shop_rate:.3f} g" if len(accounts) > 1 else ""))
    gb = market.get("goldbees")
    if gb and gb.get("price"):
        chg = f" ({(gb['price'] / gb['prev_close'] - 1) * 100:+.1f}% vs prev close)" if gb.get("prev_close") else ""
        lines.append(f"📈 GOLDBEES ₹{gb['price']:,.2f}{chg} — ETF: buy before 3:30 PM today.")
    else:
        lines.append("📈 Gold ETF: buy before 3:30 PM today. Shop rate may be slightly above IBJA; GST extra.")
    return "\n".join(lines)


def fetch_market_extras() -> dict:
    """Live Khazana 22K rate and GOLDBEES quote for messages; a failing source is just left out."""
    import market_watch as mw  # lazy: market_watch imports this module
    out: dict = {}
    try:
        out["khazana_22k"] = mw.fetch_khazana()["22k"]
    except Exception as exc:
        logger.warning("Khazana rate unavailable: %s", exc)
    try:
        out["goldbees"] = mw.fetch_goldbees()
    except Exception as exc:
        logger.warning("GOLDBEES quote unavailable: %s", exc)
    return out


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
# Two-buy monthly plan (fixed ₹11,000 + ₹11,000 every month)
# ---------------------------------------------------------------------------
#   avg = 22K average over the last 30 calendar days (IBJA history, today excluded, crosses months)
#   Buy 1 window: 1st .. BUY1_DEADLINE (15th)
#       buy early if 22K <= avg * (1 - BELOW_AVG%)
#       otherwise buy on the deadline
#   Buy 2 window: the day after Buy 1 .. BUY2_DEADLINE (28th)   (no wait for the 16th)
#       buy early if 22K <= buy1_price * (1 - BUY2_BELOW_BUY1%)
#                 or (22K <= avg * (1 - BELOW_AVG%) and 22K <= buy1_price)   (never above Buy 1)
#       otherwise buy on the deadline
#   No average available (history missing) -> only the Buy-1-price rule and deadlines apply.
#   Deadlines that fall on a weekend move back to Friday (IBJA publishes Mon-Fri).
#   At most one buy per day. A buy missed by month end is flagged on the 1st of next month.

def _buy_deadline(d: date, day: int) -> int:
    """Deadline day in d's month, capped at month end and moved back off Sat/Sun."""
    last = calendar.monthrange(d.year, d.month)[1]
    dd = max(1, min(int(day), last))
    while dd > 1 and date(d.year, d.month, dd).weekday() >= 5:
        dd -= 1
    return dd


def _fmt_day(d: date, day: int) -> str:
    return date(d.year, d.month, day).strftime("%d %b")


def format_start_of_month_msg(month_year: str, price: float, amounts: list[int], d1: int, d2: int,
                              now: date, avg_pct: float, below_pct: float, avg_days: int = AVG_DAYS) -> str:
    return (
        f"🟡 Gold plan for {month_year}: 2 buys of ₹{amounts[0]:,} + ₹{amounts[1]:,}. 22K today ₹{round(price):,}/g.\n"
        f"• Buy 1 (1st–{_ordinal(d1)}): on the first day 22K is {avg_pct}% below its {avg_days}-day average "
        f"— otherwise on {_fmt_day(now, d1)}.\n"
        f"• Buy 2 (any day after Buy 1, by the {_ordinal(d2)}): on the first day 22K is {below_pct}% below your "
        f"Buy 1 price, or {avg_pct}% below its {avg_days}-day average and not above Buy 1 — "
        f"otherwise on {_fmt_day(now, d2)}."
    )


def format_month_summary_msg(month_year: str, high: float, low: float, buys: list[dict] | None,
                             avg_price: float | None = None) -> str:
    parts = [f"Gold month over: {month_year}. High ₹{round(high):,}/g, Low ₹{round(low):,}/g."]
    buys = buys or []
    if buys:
        parts.append(" · ".join(f"Buy {i + 1}: ₹{round(b['price']):,}/g on {b['date'][8:10]}/{b['date'][5:7]} ({b['reason']})"
                                for i, b in enumerate(buys)) + ".")
        your_avg = sum(b["price"] for b in buys) / len(buys)
        if avg_price:
            diff = (avg_price - your_avg) / avg_price * 100
            word = "less" if diff >= 0 else "more"
            parts.append(f"Your average ₹{round(your_avg):,}/g vs month average ₹{round(avg_price):,}/g "
                         f"({abs(diff):.1f}% {word}).")
    else:
        parts.append("No buy alert this month.")
    return " ".join(parts)


ZONE_KEYS = ("zone", "zone_date", "zone_since", "zone_alert_date", "zone_alert_level", "zone_event",
             "last_buy_alert_date")


def gold_zone(price: float, avg: float | None, buy_pct: float = BELOW_AVG_PCT,
              strong_pct: float = STRONG_BELOW_AVG_PCT) -> str | None:
    """'strong' (>= 5% below the 30-day average), 'buy' (>= 3%) or None. Same comparison as the buy rule."""
    if not avg:
        return None
    if _lte(price, avg * (1 - strong_pct / 100)):
        return "strong"
    if _lte(price, avg * (1 - buy_pct / 100)):
        return "buy"
    return None


def format_zone_msg(ev: str, zone: str, price: float, avg: float, since: str, buys: list[dict], amounts: list[int],
                    lvl: float | None, why: str, deadline: str) -> str:
    under = (avg - price) / avg * 100
    name = "STRONG BUY ZONE" if zone == "strong" else "BUY ZONE"
    head = {"enter": f"{'🟢🟢' if zone == 'strong' else '🟢'} GOLD {name}",
            "stronger": "🟢🟢 GOLD MOVED TO THE STRONG BUY ZONE",
            "reminder": f"⏰ Reminder: gold still in the {name.lower()} (since {since[8:10]}/{since[5:7]})"}[ev]
    lines = [head, f"22K ₹{round(price):,}/g is {under:.1f}% below its {AVG_DAYS}-day average ₹{round(avg):,}/g "
                   f"(buy zone ≥{BELOW_AVG_PCT:g}%, strong ≥{STRONG_BELOW_AVG_PCT:g}%)."]
    if len(buys) < len(amounts):
        n = len(buys) + 1
        lines.append(f"Plan: Buy {n} of {len(amounts)} (₹{amounts[n - 1]:,}) triggers at 22K ≤ ₹{round(lvl):,}/g "
                     f"({why}); otherwise on {deadline}." if lvl else f"Plan: Buy {n} of {len(amounts)} on {deadline}.")
    else:
        lines.append("Both planned buys are done this month — any extra buy is your call.")
    return "\n".join(lines)


def format_zone_exit_msg(price: float, avg: float, buy_pct: float) -> str:
    rel = (avg - price) / avg * 100
    where = f"only {rel:.1f}% below" if rel >= 0 else f"{-rel:.1f}% above"
    return (f"⚪ Gold buy zone ended — 22K ₹{round(price):,}/g is {where} its {AVG_DAYS}-day average "
            f"₹{round(avg):,}/g (zone starts {buy_pct:g}% below).")


def deadline_due(st: dict, today: date) -> bool:
    """True when a planned buy is due today by deadline (no dip): the only days a missing rate is worth a message."""
    buys = st.get("buys", []) if st.get("month") == today.strftime("%Y-%m") else []
    d1 = _buy_deadline(today, BUY1_DEADLINE)
    d2 = max(_buy_deadline(today, BUY2_DEADLINE), d1 + 1)
    return (len(buys) == 0 and today.day >= d1) or (len(buys) == 1 and today.day >= d2)


def process_gold_price(
    today_price: float,
    current_date: date | None = None,
    state: dict | None = None,
    monthly_amount: int = MONTHLY_AMOUNT,          # kept for compatibility (sum of the two buys)
    avg_30d: float | None = None,                  # 22K average of the last AVG_DAYS days (today excluded)
    below_avg_pct: float = BELOW_AVG_PCT,
    deadline_day: int | None = None,               # legacy alias for the Buy 2 deadline
    price_24k: float | None = None,
    rate_date: date | None = None,
    shop_accounts: list[int] | None = None,
    rate_source: str = "IBJA AM",
    buy_amounts: list[int] | None = None,
    buy1_deadline: int | None = None,
    buy2_deadline: int | None = None,
    buy2_below_buy1_pct: float | None = None,
    market: dict | None = None,                    # live Khazana / GOLDBEES extras for the price block
) -> tuple[dict, list[str]]:
    """
    Pure evaluation of one day's 22K price for the two-buy monthly plan.
    Returns (updated_state, messages_to_send). Idempotent per IST date.
    """
    if not is_valid_22k_price(today_price):
        raise ValueError(f"Refusing to evaluate invalid 22K price: {today_price!r}")
    today_price = round(float(today_price), 2)

    amounts = list(buy_amounts or BUY_AMOUNTS)
    d1_raw = int(buy1_deadline or BUY1_DEADLINE)
    d2_raw = int(buy2_deadline or deadline_day or BUY2_DEADLINE)
    below_pct = float(BUY2_BELOW_BUY1_PCT if buy2_below_buy1_pct is None else buy2_below_buy1_pct)

    now = current_date or today_ist()
    today_str = now.isoformat()
    current_month_str = now.strftime("%Y-%m")
    month_display = now.strftime("%B %Y")
    day = now.day
    d1 = _buy_deadline(now, d1_raw)
    d2 = max(_buy_deadline(now, d2_raw), d1 + 1)

    st = dict(state or {})
    messages: list[str] = []

    # --- Previous-day reference price (same-day re-run safe) ---------------
    last_check_date = st.get("last_check_date")
    if last_check_date == today_str:
        reference_price = st.get("yesterday_price")
    elif last_check_date is None:
        reference_price = st.get("last_price", st.get("yesterday_price"))
    else:
        reference_price = st.get("last_price")
    if reference_price is not None and not is_valid_22k_price(reference_price):
        reference_price = None
    yesterday_price = float(reference_price) if reference_price is not None else None

    # --- 1. Month rollover: previous month summary (+ missed-buy warning) ----
    rolled_over = st.get("month") != current_month_str
    if rolled_over:
        prev_month = st.get("month")
        if prev_month and "buys" in st and len(st["buys"]) < len(amounts):
            try:
                prev_display = datetime.strptime(prev_month, "%Y-%m").strftime("%B %Y")
            except ValueError:
                prev_display = prev_month
            missed = len(amounts) - len(st["buys"])
            messages.append(
                f"⚠️ {missed} gold buy(s) from {prev_display} never got a rate before month end "
                f"(holidays). Invest that ₹{sum(amounts[len(st['buys']):]):,} today as well.")
        # Buys confirmed via Telegram (/bought) before this month's first check carry into the new month
        pending = [b for b in st.get("pending_buys", []) if str(b.get("date", ""))[:7] == current_month_str]
        keep = {k: st[k] for k in ("am_history", "no_rate_notified", *ZONE_KEYS) if k in st}
        st = {**keep, "month": current_month_str, "month_high": today_price, "month_low": today_price,
              "start_price": today_price, "buys": pending[:len(amounts)], "alerts_sent": [],
              "price_sum": 0.0, "price_count": 0}
        if pending:
            st["last_buy_date"] = pending[-1]["date"]

    alerts_sent = set(st.get("alerts_sent", []))
    buys: list[dict] = list(st.get("buys", []))
    month_high = max(float(st.get("month_high", today_price)), today_price)
    month_low = min(float(st.get("month_low", today_price)), today_price)
    st["month_high"], st["month_low"] = month_high, month_low
    if last_check_date != today_str:                  # count each day once for the month average
        st["price_sum"] = float(st.get("price_sum", 0.0)) + today_price
        st["price_count"] = int(st.get("price_count", 0)) + 1

    # --- 3. Buy rules -----------------------------------------------------------
    avg = float(avg_30d) if avg_30d is not None and is_valid_22k_price(avg_30d) else None
    avg_level = avg * (1.0 - below_avg_pct / 100.0) if avg else None
    is_below_avg = avg_level is not None and _lte(today_price, avg_level)
    under_avg = (avg - today_price) / avg * 100.0 if avg else 0.0
    avg_reason = (f"22K ₹{round(today_price):,}/g is {under_avg:.1f}% below its {AVG_DAYS}-day average "
                  f"₹{round(avg):,}/g." if avg else "")
    if avg is not None:
        st["avg_30d"] = round(avg, 2)

    fired: list[int] = []

    def _buy(n: int, reason_short: str, reason_long: str, deadline: bool) -> None:
        amt = amounts[n - 1]
        icon = "⏰" if deadline else "🟢"
        messages.append(
            f"{icon} GOLD BUY {n} of {len(amounts)} TODAY — ₹{amt:,}\n"
            f"Reason: {reason_long}\n"
            f"Decision: ✅ BUY TODAY — GOLDBEES before 3:30 PM, or pay ₹{amt:,} to the shop."
        )
        buys.append({"date": today_str, "price": today_price, "reason": reason_short})
        st["last_buy_date"] = today_str
        fired.append(n)
        logger.info("GOLD BUY %d triggered (%s) at ₹%.2f", n, reason_short, today_price)

    if st.get("last_buy_date") != today_str and len(buys) < len(amounts):
        n = len(buys) + 1
        if n == 1:
            if is_below_avg:
                _buy(1, "below 30-day avg", avg_reason, False)
            elif day >= d1:
                _buy(1, "deadline", f"No dip in the 1st–{_ordinal(d1)} window; today is the Buy 1 deadline.", True)
        else:                                         # Buy 2: any day after Buy 1 (same-day guarded above)
            b1 = float(buys[0]["price"])
            below_level = b1 * (1.0 - below_pct / 100.0)
            under_b1 = (b1 - today_price) / b1 * 100.0
            if _lte(today_price, below_level):
                _buy(2, "below Buy 1", f"22K ₹{round(today_price):,}/g is {under_b1:.1f}% below your Buy 1 price "
                                       f"₹{round(b1):,}/g.", False)
            elif is_below_avg and _lte(today_price, b1):
                _buy(2, "below 30-day avg", avg_reason + f" Not above your Buy 1 price ₹{round(b1):,}/g.", False)
            elif day >= d2:
                _buy(2, "deadline", f"No cheaper day since Buy 1 (by the {_ordinal(d2)}); "
                                    f"today is the Buy 2 deadline.", True)
    st["buys"] = buys

    # --- 4. Buy zones: message only on entering, a stronger zone, a 7-day reminder, and leaving ----------
    if fired:
        st["last_buy_alert_date"] = today_str
    if avg is not None and st.get("zone_date") != today_str:   # once per IBJA day (same-day re-runs: no repeat)
        z = gold_zone(today_price, avg, below_avg_pct)
        old = st.get("zone")
        alerted = st.get("zone_alert_level")
        last_alert = st.get("zone_alert_date")
        ev = None
        if z and not old:
            ev = "enter"
        elif z == "strong" and alerted != "strong":
            ev = "stronger"
        elif z and last_alert and (now - date.fromisoformat(last_alert)).days >= ZONE_REMIND_DAYS:
            ev = "reminder"
        elif not z and old:
            ev = "exit"
        st["zone"], st["zone_date"] = z, today_str
        if z and not old:
            st["zone_since"] = today_str
        if ev == "exit":
            for k in ("zone_since", "zone_alert_date", "zone_alert_level"):
                st.pop(k, None)
            messages.append(format_zone_exit_msg(today_price, avg, below_avg_pct))
        elif ev:
            st["zone_alert_date"], st["zone_alert_level"] = today_str, z
            st["last_buy_alert_date"] = today_str
            if not fired:   # a buy instruction sent today already says it is below the average
                lvl, why = next_buy_trigger(buys, avg, below_avg_pct, below_pct)
                messages.append(format_zone_msg(ev, z, today_price, avg, st.get("zone_since", today_str), buys,
                                                amounts, lvl, why, _fmt_day(now, d1 if not buys else d2)))
        if ev:
            st["zone_event"] = {"date": today_str, "kind": ev, "zone": z}

    st["yesterday_price"] = yesterday_price
    st["last_price"] = today_price
    st["last_check_date"] = today_str
    st["alerts_sent"] = sorted(alerts_sent)

    block_amounts = shop_accounts if shop_accounts is not None else amounts[:1]
    block = format_price_block(today_price, price_24k, rate_date, block_amounts, rate_source, market)
    messages = [m if m.startswith(("⚪ Gold buy zone ended", "⚠️")) else f"{m}\n\n{block}" for m in messages]
    return st, messages


# ---------------------------------------------------------------------------
# Execution Modes
# ---------------------------------------------------------------------------

def _notify_no_rate(st: dict, today: date, reason: str) -> None:
    """One Telegram notice per day when there is no official IBJA AM rate — never a guessed price."""
    logger.warning("No official IBJA AM rate for %s: %s", today, reason)
    if st.get("no_rate_notified") == today.isoformat():
        return
    if send_telegram(f"ℹ️ No official gold rate today ({today:%d %b}) — {reason}.\n"
                     "No buy decision today (no estimates are used). Checking again next working day; "
                     "a deadline buy moves to the next day IBJA publishes."):
        st["no_rate_notified"] = today.isoformat()
        save_state(st)


def run_daily_check(dry_run: bool = False, simulated_price: float | None = None,
                    current_date: date | None = None, simulated_avg: float | None = None,
                    force_last_run: bool = False) -> bool:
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
    avg30: float | None = simulated_avg
    if simulated_price is not None:
        p22k = simulated_price
        logger.info("Using SIMULATED 22K gold price: ₹%.2f/g", p22k)
    else:
        today = current_date or today_ist()
        last_run = force_last_run or (current_date is None and _past_no_rate_time())
        try:
            rates = fetch_ibja_rates(today=today)
        except Exception as exc:
            if last_run:
                _notify_no_rate(st, today, f"the IBJA website could not be reached ({exc})")
            elif st.get("fail_notified") != today.isoformat() and send_telegram(
                    f"⚠️ Gold rate check failed ({exc}). Will retry in 30 min."):
                st["fail_notified"] = today.isoformat()
                save_state(st)
            raise
        am_hist = merge_am_history(st, rates, today)
        found = ibja_today(rates, today)
        if found is None:
            due = deadline_due(st, today)   # only a deadline day makes a missing rate worth a message
            if today in rates.get("holidays", ()):
                if due:
                    _notify_no_rate(st, today, "IBJA market holiday")
                else:
                    logger.info("IBJA market holiday %s — no deadline buy due, no message.", today)
            elif last_run:
                if due:
                    _notify_no_rate(st, today, "IBJA has not published today's AM rate")
                else:
                    logger.info("No IBJA AM rate for %s — no deadline buy due, no message.", today)
            else:
                logger.info("IBJA AM rate for %s not published yet — will retry.", today)
            return True
        p24k, p22k, prev = found
        rate_date = today
        avg30 = avg_22k_30d(am_hist, today)
        if avg30 is None:
            logger.warning("Fewer than 15 official AM rates in the last %d days — 30-day-average rule "
                           "skipped today (Buy-1 price rule and deadlines still apply).", AVG_DAYS)
        if prev and st.get("last_check_date") != today.isoformat():
            # "Yesterday" = previous IBJA publishing day's official AM rate (not our sampling time)
            st["last_price"], st["last_check_date"] = prev[1], prev[0].isoformat()
        logger.info("IBJA AM %s: 24K ₹%.2f/g | 22K ₹%.2f/g | prev AM %s | %d-day AM avg %s (PDF %s)",
                    today, p24k, p22k, prev, AVG_DAYS, avg30, "ok" if rates.get("pdf_ok") else "missing")

    market = fetch_market_extras() if simulated_price is None else None
    updated_state, messages = process_gold_price(today_price=p22k, state=st, current_date=current_date,
                                                  price_24k=p24k, rate_date=rate_date, avg_30d=avg30,
                                                  market=market)

    print("\n" + "=" * 60)
    print("  GOLD 22K DAILY EVALUATION RESULT")
    print("=" * 60)
    print(f"  Today's 22K Price:  ₹{round(p22k):,}/g")
    print(f"  Month High:         ₹{round(updated_state.get('month_high', p22k)):,}/g")
    print(f"  Month Low:          ₹{round(updated_state.get('month_low', p22k)):,}/g")
    print(f"  Buys this month:    {len(updated_state.get('buys', []))} of {len(BUY_AMOUNTS)}")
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
    zev = updated_state.get("zone_event") or {}
    if rate_date is not None and zev.get("date") == rate_date.isoformat():
        # Market-only copy for the shared channel (no buys, amounts or prices paid), only on buy-zone events
        # (entered / stronger / reminder / ended). A failed post is retried by the next run.
        n_days = sum(1 for d in am_hist if rate_date - timedelta(days=AVG_DAYS) <= d < rate_date)
        if share.post_once("gold", rate_date, share.gold_zone_headline(zev["kind"], zev.get("zone")) + "\n"
                           + share.gold_message(rate_date, p24k, p22k, prev, avg30, AVG_DAYS, n_days, BELOW_AVG_PCT)):
            logger.info("Gold buy-zone update posted to the shared channel.")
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
    """Run the pytest regression suite for the gold engine (tests/test_gold_alert.py)."""
    import subprocess
    tests = _BASE_DIR.parent / "tests" / "test_gold_alert.py"
    return subprocess.call([sys.executable, "-m", "pytest", "-q", str(tests)]) == 0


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
        st["buys"] = []
        st["alerts_sent"] = ["start_of_month"]

    # Simulate a price 4.0% below a 30-day average (exceeds the 3% threshold)
    fake_dip_price = round(month_high * 0.96, 2)
    print(f"Simulating dip: {AVG_DAYS}-day avg = ₹{round(month_high):,}/g -> Today = ₹{round(fake_dip_price):,}/g (-4.0%)")

    # Run check logic with simulated price
    updated_state, messages = process_gold_price(today_price=fake_dip_price, state=st, avg_30d=month_high)

    print("\n" + "=" * 60)
    print("  GOLD 22K SIMULATED DIP EVALUATION RESULT")
    print("=" * 60)
    print(f"  Simulated 22K Price: ₹{round(fake_dip_price):,}/g")
    print(f"  Month High:          ₹{round(updated_state.get('month_high', month_high)):,}/g")
    print(f"  Buys this month:     {len(updated_state.get('buys', []))}")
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
