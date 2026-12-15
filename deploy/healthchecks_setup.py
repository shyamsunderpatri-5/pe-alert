"""Create or update the healthchecks.io checks listed in deploy/healthchecks.yaml (idempotent: matched by slug).

    python deploy/healthchecks_setup.py            # create/update; prints only check names and status
    python deploy/healthchecks_setup.py --dry-run  # show what would be sent (no key needed, nothing sent)

Needs HC_API_KEY (a project's read-write API key) in .env. Keys are never printed or logged.
New checks notify every integration in the project (Telegram/email set up in the healthchecks.io web app).
"""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

import requests
import yaml

ROOT = Path(__file__).resolve().parent.parent
CONFIG = ROOT / "deploy" / "healthchecks.yaml"
API = "https://healthchecks.io/api/v3/checks/"


def load_env() -> None:
    for p in (ROOT / ".env", ROOT / "GE" / ".env"):
        if p.is_file():
            for line in p.read_text(encoding="utf-8").splitlines():
                k, sep, v = line.partition("=")
                if sep and k.strip().startswith("HC_") and k.strip() not in os.environ:
                    os.environ[k.strip()] = v.strip().strip('"').strip("'")


def payloads(cfg: dict) -> list[dict]:
    return [{"name": c["name"], "slug": c["slug"], "tags": "alerts", "schedule": c["schedule"], "tz": cfg["tz"],
             "grace": int(c["grace"]) * 60, "channels": "*", "unique": ["slug"]} for c in cfg["checks"]]


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args(argv)
    cfg = yaml.safe_load(CONFIG.read_text(encoding="utf-8"))
    body = payloads(cfg)
    if a.dry_run:
        for b in body:
            print(f"would create/update  {b['slug']:<10} schedule '{b['schedule']}' {b['tz']}, grace {b['grace'] // 60} min")
        return 0
    load_env()
    key = os.environ.get("HC_API_KEY", "")
    if not key:
        print("HC_API_KEY: missing (add a read-write project API key to .env)")
        return 1
    bad = 0
    for b in body:
        try:
            r = requests.post(API, json=b, headers={"X-Api-Key": key}, timeout=20)
            ok = r.status_code in (200, 201)
            print(f"{b['slug']:<10} {'created' if r.status_code == 201 else 'updated' if r.status_code == 200 else 'FAILED'}"
                  f"{'' if ok else f' (HTTP {r.status_code})'}")
            bad += not ok
        except requests.RequestException as exc:
            print(f"{b['slug']:<10} FAILED ({type(exc).__name__})")
            bad += 1
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
