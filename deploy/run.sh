#!/bin/sh
# Run one alert job on the Oracle server.  Usage: run.sh gold | pe
# Code lives in ~/app (git clone, auto-updated); state + logs live in ~/data (never touched by git).
APP="$HOME/app"; DATA="$HOME/data"; PY="$HOME/venv/bin/python"
export GOLD_STATE_FILE="$DATA/gold_state.json" PE_STATE_FILE="$DATA/alert_state.json" PE_POOL_FILE="$DATA/pe_pool.json"
mkdir -p "$DATA/logs"
case "$1" in
  gold) cd "$APP/GE"  && exec flock -n /tmp/gold.lock "$PY" gold_alert.py --check-now >> "$DATA/logs/gold.log" 2>&1 ;;
  pe)   cd "$APP/src" && exec flock -n /tmp/pe.lock   "$PY" main.py                >> "$DATA/logs/pe.log"   2>&1 ;;
  *)    echo "usage: run.sh gold|pe" >&2; exit 2 ;;
esac
