"""Config + paths for the growth scanner. Thresholds live in growth_config.yaml; secrets only in env vars."""

from __future__ import annotations

import copy
import json
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path

import yaml

try:
    from dotenv import load_dotenv

    for _p in (Path(__file__).resolve().parent.parent / ".env", Path(__file__).resolve().parent.parent / "GE" / ".env"):
        if _p.is_file():
            load_dotenv(_p)
except ImportError:  # pragma: no cover
    pass

IST = timezone(timedelta(hours=5, minutes=30))
PKG_DIR = Path(__file__).resolve().parent
CONFIG_FILE = Path(os.getenv("GROWTH_CONFIG_FILE", str(PKG_DIR / "growth_config.yaml")))
DATA_DIR = Path(os.getenv("GROWTH_DATA_DIR", str(PKG_DIR / "data")))
MANUAL_FILE = Path(os.getenv("GROWTH_MANUAL_FILE", str(PKG_DIR / "manual_inputs.yaml")))


def now_ist() -> datetime:
    return datetime.now(IST)


def _deep_update(dst: dict, src: dict) -> None:
    for k, v in src.items():
        if isinstance(v, dict) and isinstance(dst.get(k), dict):
            _deep_update(dst[k], v)
        else:
            dst[k] = v


def load_config(path: Path | None = None, with_approved: bool = True) -> dict:
    with open(path or CONFIG_FILE, encoding="utf-8") as f:
        cfg = yaml.safe_load(f)
    cfg["_defaults"] = copy.deepcopy({k: cfg[k] for k in ("rules", "rule_points", "categories", "alert")})
    cfg["_approved"] = None
    approved = DATA_DIR / "approved_calibration.json"
    if with_approved and approved.is_file():
        try:
            cal = json.loads(approved.read_text(encoding="utf-8"))
            # Only what the user approved (/growth approve) overrides the defaults.
            _deep_update(cfg, cal.get("overrides", {}))
            cfg["_approved"] = {k: cal.get(k) for k in ("approved_at", "proposed_at")}
        except (OSError, ValueError):
            pass
    return cfg


def data_path(*parts: str) -> Path:
    p = DATA_DIR.joinpath(*parts)
    p.parent.mkdir(parents=True, exist_ok=True)
    return p


def secret(name: str) -> str | None:
    """Env secret. Never log or print the value."""
    v = os.getenv(name)
    return v.strip() if v and v.strip() else None
