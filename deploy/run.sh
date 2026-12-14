#!/bin/sh
# Run one alert job on the Oracle server.  Usage: run.sh gold | pe | bot | watch | ipo | ipo-night | growth | growth-backtest
# Code lives in ~/app (git clone, auto-updated); state + logs live in ~/data (never touched by git).
APP="$HOME/app"; DATA="$HOME/data"; PY="$HOME/venv/bin/python"
export GOLD_STATE_FILE="$DATA/gold_state.json" BOT_OFFSET_FILE="$DATA/bot_offset.json" PE_STATE_FILE="$DATA/alert_state.json" PE_POOL_FILE="$DATA/pe_pool.json" SHARE_FILE="$DATA/share.json" MARKET_WATCH_FILE="$DATA/market_watch.jsonl" IPO_DATA_DIR="$DATA/ipo" GROWTH_DATA_DIR="$DATA/growth"
mkdir -p "$DATA/logs"
# /tmp/jobs.lock keeps the IPO job (the heavy one) from running at the same time as gold or PE on this small
# server. The IPO job holds it for at most 7 min 20 s (timeout below; a normal run takes about a minute).
# gold and PE are NEVER skipped because of it: runjob waits for the lock (at most $1 seconds) and runs the job
# holding it; if the wait runs out, it logs that and runs the job anyway. bot and watch don't take it.
JOBS_LOCK="${JOBS_LOCK:-/tmp/jobs.lock}"
runjob() {
  wait="$1"; shift
  flock -E 75 -w "$wait" "$JOBS_LOCK" "$@"; rc=$?
  if [ "$rc" -eq 75 ]; then
    echo "$(date '+%F %T') waited ${wait}s for $JOBS_LOCK; running $* anyway" >> "$DATA/logs/jobs.log"
    "$@"; rc=$?
  fi
  return "$rc"
}
case "$1" in
  gold) cd "$APP/GE"  && runjob 480 flock -w 120 /tmp/gold.lock "$PY" gold_alert.py --check-now >> "$DATA/logs/gold.log" 2>&1 ;;
  # bot: one listener at a time (-n skips if the previous minute's is still answering); it takes
  # /tmp/gold.lock itself, only while editing the gold state
  bot)  cd "$APP/GE"  && GOLD_LOCK_FILE=/tmp/gold.lock BOT_LISTEN_SECONDS=50 exec flock -n /tmp/bot.lock "$PY" bot_commands.py >> "$DATA/logs/bot.log"  2>&1 ;;
  # watch: one observation row (Khazana rate, live market, GOLDBEES) - no Telegram messages
  watch) cd "$APP/GE" && exec flock -n /tmp/watch.lock "$PY" market_watch.py              >> "$DATA/logs/watch.log" 2>&1 ;;
  pe)   cd "$APP/src" && runjob 480 flock -n /tmp/pe.lock "$PY" main.py >> "$DATA/logs/pe.log"   2>&1 ;;
  # ipo: decides itself which IPO alerts are due (NSE trading days only); never sends the same alert twice
  ipo)  cd "$APP"     && exec flock -n /tmp/ipo.lock flock -w 120 "$JOBS_LOCK" nice -n 10 timeout -k 20 420 "$PY" -m ipo.ipo_alert >> "$DATA/logs/ipo.log" 2>&1 ;;
  # ipo-night: parses new RHP PDFs and builds the monthly calibration proposal; sends nothing
  ipo-night) cd "$APP" && exec flock -n /tmp/ipo.lock flock -w 600 "$JOBS_LOCK" nice -n 10 timeout -k 60 9000 "$PY" -m ipo.ipo_alert --night >> "$DATA/logs/ipo.log" 2>&1 ;;
  # growth: long-term growth scanner night run (Tue-Sat). Waits up to 1 h for /tmp/jobs.lock (the IPO night job),
  # so it never overlaps gold/PE/IPO; stops itself by 08:15 IST (growth_config.yaml), timeout is only a backstop.
  # Telegram ONLY for the one-time first report, a newly qualifying company, and "Growth job FAILED".
  growth) cd "$APP" && exec flock -n /tmp/growth.lock flock -w 3600 "$JOBS_LOCK" nice -n 15 timeout -k 60 14400 "$PY" -m growth.growth_job --night >> "$DATA/logs/growth.log" 2>&1 ;;
  # growth-backtest: point-in-time backtest -> PROPOSAL only (applied by /growth approve). Sends nothing.
  growth-backtest) cd "$APP" && exec flock -n /tmp/growth.lock flock -w 3600 "$JOBS_LOCK" nice -n 15 timeout -k 60 12600 "$PY" -m growth.growth_job --backtest >> "$DATA/logs/growth.log" 2>&1 ;;
  *)    echo "usage: run.sh gold|pe|bot|watch|ipo|ipo-night|growth|growth-backtest" >&2; exit 2 ;;
esac
