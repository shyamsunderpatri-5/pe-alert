"""
Market watch (observation week, started 2026-12-04)
===================================================
Every 15 minutes (cron), record one row of:
  - Khazana Jewellery's live rate (22K / 24K ₹/g, GST included) from its public gold-rate page
  - the live international price (XAU USD/oz, USD-INR) and the Khazana rate it implies
    (spot 22K × import duty × GST)
  - the official India rate (latest IBJA AM/PM, home page only) and that rate + GST
  - the India retail market rate most sites quote (Goodreturns city page, GST incl.), which
    matched Khazana exactly on 4 Dec 2026 — the log shows which of the two changes first
  - the GOLDBEES ETF price (NSE)
Rows are appended to a JSON-lines file. Nothing is sent to Telegram: after a week, `--report`
shows when Khazana changes its rate and how far it lags the live market, to design the strategy.

Each source is fetched independently; one failing source is recorded as null, never a guess.
"""

from __future__ import annotations

import argparse
from collections import Counter
from datetime import datetime, timedelta
import json
import logging
import os
from pathlib import Path
import re
import statistics
import sys

import requests

import gold_alert as ga

logger = logging.getLogger("market_watch")

KHAZANA_URL = os.getenv("KHAZANA_URL", "https://www.khazanajewellery.com/gold-rate.html")
RETAIL_CITY = os.getenv("RETAIL_CITY", "hyderabad")
RETAIL_URL = f"https://www.goodreturns.in/gold-rates/{RETAIL_CITY}.html"
GOLDBEES_URL = "https://query1.finance.yahoo.com/v8/finance/chart/GOLDBEES.NS"
WATCH_FILE = Path(os.getenv("MARKET_WATCH_FILE", str(Path(__file__).resolve().parent / "market_watch.jsonl")))
IMPORT_DUTY_PCT = float(os.getenv("IMPORT_DUTY_PCT", "15.0"))
GST_PCT = float(os.getenv("GST_PCT", "3.0"))
_UA = {"User-Agent": "Mozilla/5.0 (gold-rate-watch)"}


# ---------------------------------------------------------------- sources
def parse_khazana_html(page: str) -> dict[str, float]:
    """Header ticker 'GOLD - 22KT ... ₹11,655.00' -> {'22k': 11655.0, '24k': ...} (₹/g)."""
    out: dict[str, float] = {}
    for kt in ("22", "24"):
        m = re.search(rf"GOLD\s*-\s*{kt}KT\b(?:&#\d+;|[^0-9]){{0,120}}?([\d,]+\.\d+)", page)
        if m:
            v = float(m.group(1).replace(",", ""))
            if 1000 <= v <= 100000:
                out[f"{kt}k"] = v
    if "22k" not in out:
        raise ValueError("Khazana 22KT rate not found on the page (layout changed?)")
    return out


def fetch_khazana() -> dict[str, float]:
    resp = requests.get(KHAZANA_URL, timeout=30, headers=_UA)
    resp.raise_for_status()
    return parse_khazana_html(resp.text)


def parse_retail_html(page: str) -> dict[str, float]:
    """Goodreturns city page: <... id="22K-price" ...>&#x20b9;11,655 -> {'22k': 11655.0, '24k': ...}."""
    out: dict[str, float] = {}
    for kt in ("22", "24"):
        m = re.search(rf'id="{kt}K-price"[^>]*>\s*(?:&#x?[0-9a-fA-F]+;|₹|Rs\.?)?\s*([\d,]+(?:\.\d+)?)', page)
        if m:
            v = float(m.group(1).replace(",", ""))
            if 1000 <= v <= 100000:
                out[f"{kt}k"] = v
    if "22k" not in out:
        raise ValueError("retail 22K rate not found on the page (layout changed?)")
    return out


def fetch_retail() -> dict[str, float]:
    resp = requests.get(RETAIL_URL, timeout=30, headers=_UA)
    resp.raise_for_status()
    return parse_retail_html(resp.text)


def parse_goldbees_json(data: dict) -> dict:
    meta = data["chart"]["result"][0]["meta"]
    price = float(meta["regularMarketPrice"])
    if not 1 <= price <= 10000:
        raise ValueError(f"GOLDBEES price out of range: {price}")
    prev = meta.get("chartPreviousClose") or meta.get("previousClose")
    t = meta.get("regularMarketTime")
    return {"price": price,
            "prev_close": float(prev) if prev else None,
            "time": datetime.fromtimestamp(t, ga.IST).isoformat(timespec="minutes") if t else None}


def fetch_goldbees() -> dict:
    resp = requests.get(GOLDBEES_URL, params={"interval": "1d", "range": "5d"}, timeout=20, headers=_UA)
    resp.raise_for_status()
    return parse_goldbees_json(resp.json())


def latest_ibja(rates: dict) -> dict:
    """Most recent official IBJA rate: PM beats AM on the same day. {'date','session','22k','24k'}."""
    best = None
    for sess, order in (("am", 0), ("pm", 1)):
        for d, (p24, p22) in rates.get(sess, {}).items():
            key = (d, order)
            if best is None or key > best[0]:
                best = (key, {"date": d.isoformat(), "session": sess.upper(), "22k": p22, "24k": p24})
    if best is None:
        raise ValueError("no IBJA rates on the page")
    return best[1]


def fetch_ibja_latest(today=None) -> dict:
    """IBJA home page only (no 30-day PDF) — light enough for a 15-minute check."""
    resp = requests.get(ga.IBJA_URL, timeout=30, headers={
        "User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 Chrome/120 Safari/537.36"})
    resp.raise_for_status()
    return latest_ibja(ga.parse_ibja_html(resp.text, today))


def implied_shop_22k(spot_22k: float) -> float:
    """Spot 22K (no duty/tax) -> shop rate estimate: + import duty + GST."""
    return spot_22k * (1 + IMPORT_DUTY_PCT / 100) * (1 + GST_PCT / 100)


# ---------------------------------------------------------------- observation
def observe(now: datetime | None = None) -> dict:
    now = now or datetime.now(ga.IST)
    row: dict = {"ts": now.isoformat(timespec="minutes")}
    try:
        k = fetch_khazana()
        row["khazana_22k"], row["khazana_24k"] = k["22k"], k.get("24k")
    except Exception as exc:
        row["khazana_err"] = str(exc)[:200]
    try:
        xau, inr = ga.fetch_usd_gold_oz(), ga.fetch_usd_inr_rate()
        _, spot22 = ga.calculate_22k_inr_per_gram(xau, inr)
        row.update(xau=round(xau, 2), usdinr=round(inr, 4), spot_22k=round(spot22, 2),
                   implied_22k=round(implied_shop_22k(spot22), 2))
    except Exception as exc:
        row["spot_err"] = str(exc)[:200]
    try:
        ib = fetch_ibja_latest(now.date())
        row.update(ibja_date=ib["date"], ibja_session=ib["session"], ibja_22k=ib["22k"], ibja_24k=ib["24k"],
                   ibja_22k_gst=round(ib["22k"] * (1 + GST_PCT / 100), 2))
    except Exception as exc:
        row["ibja_err"] = str(exc)[:200]
    try:
        rt = fetch_retail()
        row["retail_22k"], row["retail_24k"] = rt["22k"], rt.get("24k")
    except Exception as exc:
        row["retail_err"] = str(exc)[:200]
    try:
        gb = fetch_goldbees()
        row["goldbees"], row["goldbees_time"] = gb["price"], gb["time"]
    except Exception as exc:
        row["goldbees_err"] = str(exc)[:200]
    if row.get("khazana_22k") and row.get("implied_22k"):
        # + = Khazana above the live market estimate, - = Khazana below (cheaper than "fair")
        row["gap_pct"] = round((row["khazana_22k"] / row["implied_22k"] - 1) * 100, 2)
    if row.get("khazana_22k") and row.get("retail_22k"):
        row["gap_retail_pct"] = round((row["khazana_22k"] / row["retail_22k"] - 1) * 100, 2)
    if row.get("khazana_22k") and row.get("ibja_22k_gst"):
        row["gap_ibja_pct"] = round((row["khazana_22k"] / row["ibja_22k_gst"] - 1) * 100, 2)
    return row


def append_row(row: dict, path: Path = WATCH_FILE) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as f:
        f.write(json.dumps(row, ensure_ascii=False) + "\n")


def load_rows(path: Path = WATCH_FILE) -> list[dict]:
    if not path.is_file():
        return []
    rows = []
    for line in path.read_text(encoding="utf-8").splitlines():
        try:
            rows.append(json.loads(line))
        except ValueError:
            continue
    return rows


# ---------------------------------------------------------------- report
def _changes(rows: list[dict], key: str) -> list[tuple[str, float, float]]:
    out, last = [], None
    for r in rows:
        v = r.get(key)
        if v is None:
            continue
        if last is not None and v != last:
            out.append((r["ts"], last, v))
        last = v
    return out


def report(rows: list[dict], days: int = 7, now: datetime | None = None) -> str:
    now = now or datetime.now(ga.IST)
    since = now - timedelta(days=days)
    rows = [r for r in rows if datetime.fromisoformat(r["ts"]) >= since]
    if not rows:
        return "No observations yet."
    lines = [f"📒 Market watch — {len(rows)} checks since {since:%d %b %H:%M}"]

    # Rate changes (first check showing a new rate; the true change is within the 15 min before)
    for key, label in (("khazana_22k", "🏪 Khazana"), ("retail_22k", "🌐 India retail (Goodreturns)")):
        changes = _changes(rows, key)
        lines.append(f"\n{label} 22K changed {len(changes)} times:")
        for ts, a, b in changes:
            lines.append(f"  {ts[5:16].replace('T', ' ')}  ₹{a:,.0f} → ₹{b:,.0f} ({(b / a - 1) * 100:+.2f}%)")
        hours = Counter(datetime.fromisoformat(ts).hour for ts, *_ in changes)
        if hours:
            lines.append("  Change hours (IST): " + ", ".join(f"{h:02d}:00×{n}" for h, n in sorted(hours.items())))

    gaps = [r["gap_pct"] for r in rows if r.get("gap_pct") is not None]
    if gaps:
        lines.append(f"\n📏 Khazana vs live market (spot + {IMPORT_DUTY_PCT:g}% duty + {GST_PCT:g}% GST): "
                     f"median {statistics.median(gaps):+.2f}%, min {min(gaps):+.2f}%, max {max(gaps):+.2f}%")
        cheap = [r for r in rows if r.get("gap_pct") is not None and r["gap_pct"] <= -1.0]
        lines.append(f"  Checks where Khazana was ≥1% below the market (pay-now chances): {len(cheap)}")
    gr = [r["gap_retail_pct"] for r in rows if r.get("gap_retail_pct") is not None]
    if gr:
        same = sum(1 for g in gr if g == 0)
        lines.append(f"📏 Khazana vs India retail rate: same in {same} of {len(gr)} checks, "
                     f"min {min(gr):+.2f}%, max {max(gr):+.2f}%")
    gi = [r["gap_ibja_pct"] for r in rows if r.get("gap_ibja_pct") is not None]
    if gi:
        lines.append(f"📏 Khazana vs latest IBJA rate + {GST_PCT:g}% GST: median {statistics.median(gi):+.2f}%, "
                     f"min {min(gi):+.2f}%, max {max(gi):+.2f}%")
    errs = {k: sum(1 for r in rows if k in r) for k in ("khazana_err", "retail_err", "spot_err", "ibja_err", "goldbees_err")}
    if any(errs.values()):
        lines.append("\n⚠️ Failed fetches: " + ", ".join(f"{k[:-4]} {v}" for k, v in errs.items() if v))
    return "\n".join(lines)


def main() -> None:
    p = argparse.ArgumentParser(description="Khazana / market / GOLDBEES observation log")
    p.add_argument("--report", action="store_true", help="Print the observation report instead of observing")
    p.add_argument("--days", type=int, default=7)
    args = p.parse_args()
    if args.report:
        print(report(load_rows(), args.days))
        return
    row = observe()
    append_row(row)
    print(json.dumps(row, ensure_ascii=False))
    if "khazana_22k" not in row and "xau" not in row:
        sys.exit(1)


if __name__ == "__main__":
    main()
