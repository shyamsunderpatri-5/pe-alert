#!/bin/sh
# Run one alert job on the Oracle server.  Usage: run.sh gold | pe | bot | watch | ipo | ipo-night | growth | growth-backtest | growth-pit | paper | heartbeat
# Code lives in ~/app (git clone, auto-updated); state + logs live in ~/data (never touched by git).
APP="$HOME/app"; DATA="$HOME/data"; PY="$HOME/venv/bin/python"
export GOLD_STATE_FILE="$DATA/gold_state.json" BOT_OFFSET_FILE="$DATA/bot_offset.json" PE_STATE_FILE="$DATA/alert_state.json" PE_POOL_FILE="$DATA/pe_pool.json" SHARE_FILE="$DATA/share.json" MARKET_WATCH_FILE="$DATA/market_watch.jsonl" IPO_DATA_DIR="$DATA/ipo" GROWTH_DATA_DIR="$DATA/growth" PAPER_STATE_FILE="$DATA/paper_momentum.json"
mkdir -p "$DATA/logs"
# /tmp/jobs.lock keeps the IPO job (the heavy one) from running at the same time as gold or PE on this small
# server. The IPO job holds it for at most 7 min 20 s (timeout below; a normal run takes about a minute).
# gold and PE are NEVER skipped because of it: runjob waits for the lock (at most $1 seconds) and runs the job
# holding it; if the wait runs out, it logs that and runs the job anyway. bot and watch don't take it.
JOBS_LOCK="${JOBS_LOCK:-/tmp/jobs.lock}"
# While the growth backtest fill (growth-pit, 03:00-08:30, holds the jobs lock) is still going, the growth scan and
# growth backtest are paused: they would wait an hour for the lock and fail. Paused = success ping, no false alert.
# The fill ends for good when the pool is complete or after 21 nights (DONE marker); the next night the same slot
# runs the backtest report (auto_backtest.done when sent), and only then do they resume by themselves.
PIT_DATA="${PIT_DATA:-$HOME/growth-pit-data}"
pit_fill_running() { [ -d "$PIT_DATA" ] && { [ ! -f "$PIT_DATA/DONE" ] || [ ! -f "$PIT_DATA/auto_backtest.done" ]; }; }
# Dead-man's switch (deploy/healthchecks.yaml): each job pings healthchecks.io at start and with its exit code,
# and cron pings "server" every 10 min. A missing or failed ping makes healthchecks.io alert you, so silence
# from the bot means "no buy", never "server dead". The key is read from .env and never echoed or logged;
# without HC_PING_KEY nothing is sent. A failed ping never affects the job.
HC_PING_KEY="${HC_PING_KEY:-$(sed -n 's/^HC_PING_KEY=//p' "$APP/.env" 2>/dev/null | head -n 1 | tr -d "\"'\r ")}"
hc() {
  [ -n "$HC_PING_KEY" ] || return 0
  curl -fsS -m 10 --retry 2 -o /dev/null "${HC_BASE:-https://hc-ping.com}/$HC_PING_KEY/$1${2:+/$2}" >/dev/null 2>&1 || true
}
# hcjob SLUG CMD...: run CMD, report start (in the background, never delays the job) and the exit code
hcjob() {
  slug="$1"; shift
  hc "$slug" start &
  "$@"; rc=$?
  wait
  hc "$slug" "$rc"
  return "$rc"
}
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
  gold) cd "$APP/GE"  && hcjob gold runjob 480 flock -w 120 /tmp/gold.lock "$PY" gold_alert.py --check-now >> "$DATA/logs/gold.log" 2>&1 ;;
  # bot: one listener at a time (-n skips if the previous minute's is still answering); it takes
  # /tmp/gold.lock itself, only while editing the gold state
  bot)  cd "$APP/GE"  && GOLD_LOCK_FILE=/tmp/gold.lock BOT_LISTEN_SECONDS=50 exec flock -n /tmp/bot.lock "$PY" bot_commands.py >> "$DATA/logs/bot.log"  2>&1 ;;
  # watch: one observation row (Khazana rate, live market, GOLDBEES) - no Telegram messages
  watch) cd "$APP/GE" && exec flock -n /tmp/watch.lock "$PY" market_watch.py              >> "$DATA/logs/watch.log" 2>&1 ;;
  # flock -E 0: a run skipped because the previous one is still going is not a failure
  pe)   cd "$APP/src" && hcjob pe runjob 480 flock -n -E 0 /tmp/pe.lock "$PY" main.py >> "$DATA/logs/pe.log"   2>&1 ;;
  # ipo: decides itself which IPO alerts are due (NSE trading days only); never sends the same alert twice
  ipo)  cd "$APP"     && hcjob ipo flock -n -E 0 /tmp/ipo.lock flock -w 120 "$JOBS_LOCK" nice -n 10 timeout -k 20 420 "$PY" -m ipo.ipo_alert >> "$DATA/logs/ipo.log" 2>&1 ;;
  # ipo-night: parses new RHP PDFs and builds the monthly calibration proposal; sends nothing
  ipo-night) cd "$APP" && hcjob ipo-night flock -n -E 0 /tmp/ipo.lock flock -w 600 "$JOBS_LOCK" nice -n 10 timeout -k 60 9000 "$PY" -m ipo.ipo_alert --night >> "$DATA/logs/ipo.log" 2>&1 ;;
  # growth: long-term growth scanner night run (Tue-Sat). Waits up to 1 h for /tmp/jobs.lock (the IPO night job),
  # so it never overlaps gold/PE/IPO; stops itself by 08:15 IST (growth_config.yaml), timeout is only a backstop.
  # Telegram ONLY for the one-time first report (private), a newly qualifying company (private + shared channel),
  # and "Growth job FAILED" (private).
  growth)
    if pit_fill_running; then echo "$(date '+%F %T') growth scan paused: backtest fill running" >> "$DATA/logs/growth.log"; hc growth 0; exit 0; fi
    cd "$APP" && hcjob growth flock -n -E 0 /tmp/growth.lock flock -w 3600 "$JOBS_LOCK" nice -n 15 timeout -k 60 14400 "$PY" -m growth.growth_job --night >> "$DATA/logs/growth.log" 2>&1 ;;
  # growth-backtest: point-in-time backtest -> PROPOSAL only (applied by /growth approve). Sends nothing.
  # Cron starts it every Sunday; it runs on the first Sunday of the month only (other Sundays: success, no work).
  growth-backtest)
    if [ "$(date +%d)" -gt 7 ] || pit_fill_running; then hc growth-backtest 0; exit 0; fi
    cd "$APP" && hcjob growth-backtest flock -n -E 0 /tmp/growth.lock flock -w 3600 "$JOBS_LOCK" nice -n 15 timeout -k 60 12600 "$PY" -m growth.growth_job --backtest >> "$DATA/logs/growth.log" 2>&1 ;;
  # growth-pit: nightly point-in-time backtest fill (separate copy + data folder, sends nothing); guarded, see
  # deploy/growth_pit.sh - exits 0 at once when the pool is complete or after 21 nights
  growth-pit) hcjob growth-pit sh "$APP/deploy/growth_pit.sh" ;;
  # paper: PAPER momentum portfolio (virtual money). Uses (and keeps up to date) the backtest's data folder, which has
  # the full filing and price history. Telegram private chat only: rebalance day, monthly line, "job FAILED".
  paper)
    cd "$APP" && hcjob paper env GROWTH_DATA_DIR="$PIT_DATA" flock -n -E 0 /tmp/paper.lock flock -w 3600 "$JOBS_LOCK" nice -n 15 timeout -k 60 6000 "$PY" -m growth.paper_momentum >> "$DATA/logs/paper.log" 2>&1 ;;
  # heartbeat: proves the server and cron are alive (healthchecks.io alerts if it stops)
  heartbeat) hc server ;;
  *)    echo "usage: run.sh gold|pe|bot|watch|ipo|ipo-night|growth|growth-backtest|growth-pit|paper|heartbeat" >&2; exit 2 ;;
esac
