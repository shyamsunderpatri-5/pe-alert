#!/bin/sh
# Run one alert job on the Oracle server.  Usage: run.sh gold | pe | bot | watch
# Code lives in ~/app (git clone, auto-updated); state + logs live in ~/data (never touched by git).
APP="$HOME/app"; DATA="$HOME/data"; PY="$HOME/venv/bin/python"
export GOLD_STATE_FILE="$DATA/gold_state.json" BOT_OFFSET_FILE="$DATA/bot_offset.json" PE_STATE_FILE="$DATA/alert_state.json" PE_POOL_FILE="$DATA/pe_pool.json" SHARE_FILE="$DATA/share.json" MARKET_WATCH_FILE="$DATA/market_watch.jsonl"
mkdir -p "$DATA/logs"
case "$1" in
  gold) cd "$APP/GE"  && exec flock -w 120 /tmp/gold.lock "$PY" gold_alert.py --check-now >> "$DATA/logs/gold.log" 2>&1 ;;
  # bot: one listener at a time (-n skips if the previous minute's is still answering); it takes
  # /tmp/gold.lock itself, only while editing the gold state
  bot)  cd "$APP/GE"  && GOLD_LOCK_FILE=/tmp/gold.lock BOT_LISTEN_SECONDS=50 exec flock -n /tmp/bot.lock "$PY" bot_commands.py >> "$DATA/logs/bot.log"  2>&1 ;;
  # watch: one observation row (Khazana rate, live market, GOLDBEES) - no Telegram messages
  watch) cd "$APP/GE" && exec flock -n /tmp/watch.lock "$PY" market_watch.py              >> "$DATA/logs/watch.log" 2>&1 ;;
  pe)   cd "$APP/src" && exec flock -n /tmp/pe.lock   "$PY" main.py                >> "$DATA/logs/pe.log"   2>&1 ;;
  *)    echo "usage: run.sh gold|pe|bot|watch" >&2; exit 2 ;;
esac
