"""Persistent state (JSON files in IPO_DATA_DIR): sent alerts, manual GMP, GMP history, predictions vs actual, analyses."""

from __future__ import annotations

import json
import os
from datetime import date, datetime, timedelta
from pathlib import Path

from .config import data_path, now_ist

MANUAL_GMP_MAX_AGE_DAYS = 2


def _load(name: str, default):
    p = data_path(name)
    if not p.is_file():
        return default
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except ValueError:
        return default


def _save(name: str, obj) -> None:
    p = data_path(name)
    tmp = p.with_suffix(p.suffix + ".tmp")
    tmp.write_text(json.dumps(obj, indent=1, ensure_ascii=False, default=str), encoding="utf-8")
    os.replace(tmp, p)  # atomic: the bot and the job never see a half-written file


# -- sent alerts (no duplicates) ---------------------------------------------
def already_sent(alert_id: str) -> bool:
    return alert_id in _load("sent.json", {})


def mark_sent(alert_id: str) -> None:
    sent = _load("sent.json", {})
    sent[alert_id] = now_ist().isoformat()
    _save("sent.json", sent)


# -- manual GMP (/ipo gmp <name> <value>) -------------------------------------
def set_manual_gmp(key: str, name: str, value: float) -> None:
    m = _load("manual_gmp.json", {})
    m[key] = {"name": name, "value": value, "updated": now_ist().isoformat(), "history": []}
    _save("manual_gmp.json", m)


def manual_gmp(key: str, today: date) -> dict | None:
    m = _load("manual_gmp.json", {}).get(key)
    if not m:
        return None
    when = datetime.fromisoformat(m["updated"]).date()
    if (today - when).days > MANUAL_GMP_MAX_AGE_DAYS:
        return None
    return {"value": m["value"], "pct": None, "updated": m["updated"][:16].replace("T", " "), "history": [], "manual": True}


# -- GMP history (one row per source per run) ---------------------------------
def append_gmp(key: str, source: str, value: float | None) -> None:
    if value is None:
        return
    with open(data_path("gmp_history.jsonl"), "a", encoding="utf-8") as fh:
        fh.write(json.dumps({"ts": now_ist().isoformat(), "key": key, "source": source, "gmp": value}) + "\n")


def gmp_history(key: str) -> list[dict]:
    p = data_path("gmp_history.jsonl")
    if not p.is_file():
        return []
    out = []
    for line in p.read_text(encoding="utf-8").splitlines():
        try:
            r = json.loads(line)
        except ValueError:
            continue
        if r.get("key") == key:
            out.append(r)
    return out


# -- analyses (latest per IPO, for /ipo commands) ----------------------------
def save_analysis(key: str, analysis: dict) -> None:
    _save(str(Path("analysis") / f"{key}.json"), analysis)


def load_analyses() -> dict[str, dict]:
    d = data_path("analysis", "x").parent
    out = {}
    for p in sorted(d.glob("*.json")):
        try:
            out[p.stem] = json.loads(p.read_text(encoding="utf-8"))
        except ValueError:
            continue
    return out


# -- predictions vs actual ---------------------------------------------------
def save_prediction(key: str, pred: dict) -> None:
    p = _load("predictions.json", {})
    old = p.get(key, {})
    p[key] = {**old, **pred, "predicted_at": now_ist().isoformat()}
    _save("predictions.json", p)


def record_actual(key: str, actual: dict) -> dict | None:
    p = _load("predictions.json", {})
    if key not in p:
        return None
    p[key]["actual"] = actual
    _save("predictions.json", p)
    return p[key]


def predictions() -> dict:
    return _load("predictions.json", {})


def accuracy(since: date | None = None) -> dict:
    rows = [v for v in predictions().values()
            if v.get("actual") and v["actual"].get("open") and not v.get("invalid_data")]
    if since:
        rows = [r for r in rows if r["actual"].get("date", "") >= since.isoformat()]
    if not rows:
        return {"n": 0}
    hits = in_range = 0
    errs = []
    for r in rows:
        issue = r["issue_price"]
        act_up = r["actual"]["open"] > issue
        if r.get("p_above") is not None:
            pred_up = r["p_above"] >= 50
        else:
            pred_up = r["base"] > issue if r.get("base") is not None else True  # QIB-only: a buy, no price
        hits += act_up == pred_up
        if r.get("base") is not None:
            in_range += r["low"] <= r["actual"]["open"] <= r["high"]
            errs.append(abs(r["actual"]["open"] - r["base"]) / issue * 100)
    return {"n": len(rows), "direction_hit_pct": round(100 * hits / len(rows), 1),
            "in_range_pct": round(100 * in_range / len(errs), 1) if errs else None,
            "avg_abs_err_pct": round(sum(errs) / len(errs), 2) if errs else None}


def week_start(today: date) -> date:
    return today - timedelta(days=today.weekday())


# -- GMP used at the 2:30 PM verdict (future calibrations use this, not the last GMP before listing) ----------
def log_verdict_gmp(rec: dict) -> None:
    with open(data_path("verdict_gmp.jsonl"), "a", encoding="utf-8") as fh:
        fh.write(json.dumps(rec, ensure_ascii=False) + "\n")


def verdict_gmp_log() -> dict:
    """{symbol or normalised name: latest record}."""
    from .models import norm_name

    p = data_path("verdict_gmp.jsonl")
    out: dict = {}
    if p.is_file():
        for line in p.read_text(encoding="utf-8").splitlines():
            try:
                r = json.loads(line)
            except ValueError:
                continue
            if r.get("invalid_data"):
                continue
            if r.get("symbol"):
                out[r["symbol"]] = r
            out[norm_name(r["name"])] = r
    return out
