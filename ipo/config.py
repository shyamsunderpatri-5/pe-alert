"""Config + paths for the IPO module. Thresholds live in ipo_config.yaml; secrets only in env vars."""

from __future__ import annotations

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
CONFIG_FILE = Path(os.getenv("IPO_CONFIG_FILE", str(PKG_DIR / "ipo_config.yaml")))
DATA_DIR = Path(os.getenv("IPO_DATA_DIR", str(PKG_DIR / "data")))


def now_ist() -> datetime:
    return datetime.now(IST)


def load_config(path: Path | None = None) -> dict:
    with open(path or CONFIG_FILE, encoding="utf-8") as f:
        cfg = yaml.safe_load(f)
    approved = DATA_DIR / "approved_calibration.json"
    cfg["_calibration"] = None
    if approved.is_file():
        try:
            cal = json.loads(approved.read_text(encoding="utf-8"))
            cfg["_calibration"] = cal
            # Only weights the user approved override the defaults.
            for kind in ("listing", "quality"):
                cfg["weights"][kind].update(cal.get("weights", {}).get(kind, {}))
        except (OSError, ValueError):
            pass
    return cfg


def data_path(*parts: str) -> Path:
    p = DATA_DIR.joinpath(*parts)
    p.parent.mkdir(parents=True, exist_ok=True)
    return p
