"""
Weekly "bot running" note (Sunday): one short line so you know the gold/PE alerts are alive, because
they are silent unless there is a buy situation. Skipped if a buy alert (gold or PE) was sent this week
(Monday..today). Sent once per week.

    python heartbeat.py            # send if due
    python heartbeat.py --dry-run  # print only
"""

from __future__ import annotations

import argparse
import json
import logging
import os
from datetime import date, timedelta
from pathlib import Path

import gold_alert as ga

logger = logging.getLogger(__name__)
_HERE = Path(__file__).resolve().parent
HEARTBEAT_FILE = Path(os.getenv("HEARTBEAT_FILE", str(_HERE / "heartbeat_state.json")))


def _read(p: str | Path | None) -> dict:
    try:
        return json.loads(Path(p).read_text(encoding="utf-8")) if p else {}
    except Exception:
        return {}


def _d(iso: str | None) -> str:
    return date.fromisoformat(iso[:10]).strftime("%d %b") if iso else "N/A"


def build(gold: dict, pe: dict, today: date) -> str | None:
    """The note, or None when a buy alert already went out this week."""
    week_start = today - timedelta(days=today.weekday())
    for st in (gold, pe):
        last = st.get("last_buy_alert_date")
        if last and date.fromisoformat(last[:10]) >= week_start:
            return None
    pe_txt = (f"{pe['last_pe']} ({_d(pe.get('last_pe_as_of'))})" if pe.get("last_pe") is not None else "N/A")
    if pe.get("zone_step") is not None:
        pe_txt += f", in buy zone since {_d(pe.get('zone_since'))}"
    gold_txt = (f"₹{round(gold['last_price']):,}/g 22K ({_d(gold.get('last_check_date'))})"
                if gold.get("last_price") is not None else "N/A")
    if gold.get("zone"):
        gold_txt += f", in {'strong ' if gold['zone'] == 'strong' else ''}buy zone since {_d(gold.get('zone_since'))}"
    return f"✅ Gold/PE bot running — no buy signal this week. Nifty 500 PE: {pe_txt} | Gold: {gold_txt}"


def run(today: date | None = None, dry_run: bool = False) -> str | None:
    today = today or ga.today_ist()
    week = (today - timedelta(days=today.weekday())).isoformat()
    sent = _read(HEARTBEAT_FILE)
    if sent.get("week") == week and not dry_run:
        return None
    text = build(_read(os.getenv("GOLD_STATE_FILE", str(_HERE / "gold_state.json"))),
                 _read(os.getenv("PE_STATE_FILE")), today)
    if text is None:
        logger.info("Buy alert sent this week — no 'bot running' note.")
        return None
    print(text)
    if not dry_run and ga.send_telegram(text):
        HEARTBEAT_FILE.write_text(json.dumps({"week": week, "sent": today.isoformat()}), encoding="utf-8")
    return text


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s  %(levelname)-8s  %(name)s  %(message)s")
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--dry-run", action="store_true")
    run(dry_run=ap.parse_args().dry_run)
