#!/bin/bash
# Auto-deploy: runs every 5 min from cron. If GitHub main has new commits, update the code,
# install requirements, run the test suite, and reload the crontab. If tests fail, roll back
# to the previous version. Sends one Telegram message per deploy (success or rollback).
set -u
APP="$HOME/app"; DATA="$HOME/data"; PY="$HOME/venv/bin/python"; LOG="$DATA/logs/deploy.log"
mkdir -p "$DATA/logs"
exec 9>/tmp/deploy.lock; flock -n 9 || exit 0
cd "$APP" || exit 1
git fetch -q origin main 2>>"$LOG" || { echo "$(date '+%F %T') git fetch failed" >> "$LOG"; exit 1; }
OLD=$(git rev-parse HEAD); NEW=$(git rev-parse origin/main)
[ "$OLD" = "$NEW" ] && [ "${1:-}" != "--force" ] && exit 0

echo "$(date '+%F %T') deploying ${NEW:0:7} (was ${OLD:0:7})" >> "$LOG"
git reset -q --hard "$NEW"
SUBJ=$(git log -1 --format=%s)
# New requirements are installed on every deploy. If that fails, the tests below fail on the missing
# import and the update is rolled back.
if ! "$PY" -m pip install -q -r requirements.txt -r GE/requirements.txt >> "$LOG" 2>&1; then
  echo "$(date '+%F %T') pip install FAILED for ${NEW:0:7}" >> "$LOG"
fi
if "$PY" -m pytest -q tests >> "$LOG" 2>&1; then
  crontab deploy/crontab
  "$PY" deploy/notify.py "✅ Server updated to ${NEW:0:7}: $SUBJ" >> "$LOG" 2>&1
  echo "$(date '+%F %T') deployed ${NEW:0:7} OK" >> "$LOG"
else
  git reset -q --hard "$OLD"
  crontab deploy/crontab
  "$PY" deploy/notify.py "❌ Update ${NEW:0:7} ($SUBJ) FAILED tests on the server — kept previous version ${OLD:0:7}. Alerts still running." >> "$LOG" 2>&1
  echo "$(date '+%F %T') tests failed, rolled back to ${OLD:0:7}" >> "$LOG"
fi
