"""Persistent storage (GROWTH_DATA_DIR): compact company facts, per-symbol price files, results, alert state.

Everything is small JSON / CSV written atomically, so the bot (reader) and the night job (writer) never see a
half-written file, and memory stays flat: one company or one price series is loaded at a time.
"""

from __future__ import annotations

import json
import os
import re
from datetime import date
from pathlib import Path

from .config import data_path, now_ist


def _safe(sym: str) -> str:
    return re.sub(r"[^A-Za-z0-9_.&-]", "_", sym).replace("&", "and")


def load_json(name: str | Path, default):
    p = data_path(str(name))
    if not p.is_file():
        return default
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except ValueError:
        return default


def save_json(name: str | Path, obj) -> None:
    p = data_path(str(name))
    tmp = p.with_suffix(p.suffix + ".tmp")
    tmp.write_text(json.dumps(obj, ensure_ascii=False, default=str, separators=(",", ":")), encoding="utf-8")
    os.replace(tmp, p)


def append_jsonl(name: str, rec: dict) -> None:
    with open(data_path(name), "a", encoding="utf-8") as fh:
        fh.write(json.dumps(rec, ensure_ascii=False, default=str) + "\n")


def read_jsonl(name: str) -> list[dict]:
    p = data_path(name)
    if not p.is_file():
        return []
    out = []
    with open(p, encoding="utf-8") as fh:
        for line in fh:
            try:
                out.append(json.loads(line))
            except ValueError:
                continue
    return out


# -- company facts ------------------------------------------------------------
def facts_path(mkt: str, sym: str) -> Path:
    return data_path("facts", mkt, _safe(sym) + ".json")


def load_facts(mkt: str, sym: str) -> dict | None:
    return load_json(Path("facts") / mkt / (_safe(sym) + ".json"), None)


def save_facts(mkt: str, sym: str, facts: dict) -> None:
    save_json(Path("facts") / mkt / (_safe(sym) + ".json"), facts)


def list_facts(mkt: str) -> list[str]:
    d = data_path("facts", mkt, "x").parent
    return sorted(p.stem for p in d.glob("*.json"))


# -- prices: one CSV per symbol "date,close,traded_value" (appended daily) --------------------------------------
def price_file(mkt: str, sym: str) -> Path:
    return data_path("prices", mkt, _safe(sym) + ".csv")


def append_prices(mkt: str, day: date, rows: dict[str, tuple], force: bool = False) -> None:
    """rows: symbol -> (close, traded value[, adjusted previous close]). Idempotent per day (days already stored are
    skipped) unless force (re-writing a day with the previous-close column: the later line wins on load)."""
    done = done_days(mkt)
    iso = day.isoformat()
    if iso in done and not force:
        return
    for sym, r in rows.items():
        close, value = r[0], r[1]
        prev = r[2] if len(r) > 2 else None
        with open(price_file(mkt, sym), "a", encoding="utf-8") as fh:
            fh.write(f"{iso},{close:.4f},{value:.0f}" + (f",{prev:.4f}" if prev else "") + "\n")
    if iso not in done:
        with open(data_path("prices", mkt, "_days.txt"), "a", encoding="utf-8") as fh:
            fh.write(iso + "\n")


def mark_no_trading(mkt: str, day: date) -> None:
    with open(data_path("prices", mkt, "_closed.txt"), "a", encoding="utf-8") as fh:
        fh.write(day.isoformat() + "\n")


def done_days(mkt: str) -> set[str]:
    out = set()
    for name in ("_days.txt", "_closed.txt"):
        p = data_path("prices", mkt, name)
        if p.is_file():
            out.update(x.strip() for x in p.read_text(encoding="utf-8").splitlines() if x.strip())
    return out


def trading_days(mkt: str) -> list[str]:
    p = data_path("prices", mkt, "_days.txt")
    return sorted(set(p.read_text(encoding="utf-8").split())) if p.is_file() else []


ADJ_MIN = 0.02  # previous close differing from the last close by more than this = a corporate action


def load_prices(mkt: str, sym: str, as_of: date | None = None, adjusted: bool = False) -> list[tuple[str, float, float]]:
    """[(iso date, close, traded value)] oldest first, only days <= as_of (point-in-time).
    adjusted=False: closes as traded (market cap = shares then x close then).
    adjusted=True: closes before each split / bonus / rights ex-date scaled by NSE's adjusted previous close, using
    only ex-dates up to as_of (point-in-time), so returns and momentum are comparable across the ex-date."""
    p = price_file(mkt, sym)
    if not p.is_file():
        return []
    cut = as_of.isoformat() if as_of else "9999"
    seen: dict[str, tuple] = {}
    with open(p, encoding="utf-8") as fh:
        for line in fh:
            parts = line.rstrip().split(",")
            if len(parts) not in (3, 4) or parts[0] > cut:
                continue
            try:
                rec = (float(parts[1]), float(parts[2]), float(parts[3]) if len(parts) == 4 else None)
            except ValueError:
                continue
            old = seen.get(parts[0])
            seen[parts[0]] = rec if rec[2] is not None or old is None else (rec[0], rec[1], old[2])
    rows = sorted(seen.items())
    if not adjusted:
        return [(d, c, v) for d, (c, v, _p) in rows]
    factors = adjustment_factors(rows)
    out, mult = [], 1.0
    for i in range(len(rows) - 1, -1, -1):  # newest first: scale everything before each ex-date
        d, (c, v, _p) = rows[i]
        out.append((d, c * mult, v))
        if d in factors:
            mult *= factors[d]
    return out[::-1]


def adjustment_factors(rows: list) -> dict[str, float]:
    """ex-date -> factor (adjusted previous close / last traded close) from rows [(date, (close, value, prev))]."""
    out = {}
    for (_d0, (c0, _v0, _p0)), (d1, (_c1, _v1, p1)) in zip(rows, rows[1:]):
        if p1 and c0 > 0 and abs(p1 / c0 - 1) > ADJ_MIN:
            out[d1] = p1 / c0
    return out


# -- results (latest analysis per company; read by /growth commands) ---------------------------------------------
def save_result(mkt: str, sym: str, analysis: dict) -> None:
    save_json(Path("results") / mkt / (_safe(sym) + ".json"), analysis)


def load_result(mkt: str, sym: str) -> dict | None:
    return load_json(Path("results") / mkt / (_safe(sym) + ".json"), None)


def all_results(mkt: str) -> list[dict]:
    d = data_path("results", mkt, "x").parent
    out = []
    for p in sorted(d.glob("*.json")):
        try:
            out.append(json.loads(p.read_text(encoding="utf-8")))
        except ValueError:
            continue
    return out


# -- alert state: alert once; again only after dropping out and re-qualifying -------------------------------------
def alert_state() -> dict:
    return load_json("alert_state.json", {"first_report_sent": None, "companies": {}})


def save_alert_state(st: dict) -> None:
    save_json("alert_state.json", st)


def failure_alert_due(today: date) -> bool:
    st = load_json("failure_alert.json", {})
    return st.get("last") != today.isoformat()


def mark_failure_alert(today: date) -> None:
    save_json("failure_alert.json", {"last": today.isoformat(), "ts": now_ist().isoformat()})


# -- checkpoint ----------------------------------------------------------------------------------------------------
def progress() -> dict:
    return load_json("progress.json", {})


def save_progress(p: dict) -> None:
    save_json("progress.json", p)
