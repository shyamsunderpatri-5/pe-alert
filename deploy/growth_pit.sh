#!/bin/sh
# Growth point-in-time backtest fill: one night's run (cron 03:00 IST, see deploy/crontab; run.sh growth-pit).
# Separate code copy (~/growth-pit) and data folder (~/growth-pit-data), so live growth/gold/PE/IPO state is never
# touched. Waits for the shared jobs lock, runs nice'd with idle I/O and a memory cap, and stops by 08:30.
# Exits 0 doing nothing when: the copy is missing, the pool is complete (DONE marker), MAX_NIGHTS nights have run,
# or too little time is left before 08:30. Sends no Telegram messages; healthchecks.io sees the exit code.
PIT_APP="${PIT_APP:-$HOME/growth-pit}"; PIT_DATA="${PIT_DATA:-$HOME/growth-pit-data}"; PY="${PY:-$HOME/venv/bin/python}"
JOBS_LOCK="${JOBS_LOCK:-/tmp/jobs.lock}"; PIT_LOCK="${PIT_LOCK:-/tmp/growth-pit.lock}"
MAX_NIGHTS="${MAX_NIGHTS:-21}"; END_AT="${PIT_END_AT:-08:30}"; MEM_KB="${PIT_MEM_KB:-1500000}"
export GROWTH_DATA_DIR="$PIT_DATA" TZ=Asia/Kolkata
log() { echo "$(date '+%F %T') $*" >> "$PIT_DATA/nightly.log"; }

[ -d "$PIT_APP/growth" ] && [ -d "$PIT_DATA" ] || exit 0
if [ -f "$PIT_DATA/DONE" ]; then
  # The night AFTER the fill finished: the walk-forward backtest + ONE Telegram report (growth/auto_backtest.py),
  # run with the deployed code (~/app) on the fill's data. It never switches alerts on (/growth approve does).
  # auto_backtest.done (written by the job after sending) ends this for good; after 3 failed tries it gives up.
  APP="${APP:-$HOME/app}"; LIVE_DIR="${GROWTH_LIVE_DIR:-$HOME/data/growth}"; MAX_TRIES="${AUTO_MAX_TRIES:-3}"
  [ -f "$PIT_DATA/auto_backtest.done" ] && exit 0
  [ "$(date -r "$PIT_DATA/DONE" +%F)" \< "$(date +%F)" ] || exit 0
  tries=$(cat "$PIT_DATA/auto_tries" 2>/dev/null || echo 0)
  case "$tries" in ''|*[!0-9]*) tries=0 ;; esac
  if [ "$tries" -ge "$MAX_TRIES" ]; then
    echo "gave up after $tries failed tries $(date +%F)" > "$PIT_DATA/auto_backtest.done"
    log "backtest report: gave up after $tries failed tries"; exit 0
  fi
  end="${PIT_END_EPOCH:-$(date -d "today $END_AT" +%s)}"
  log "backtest report (try $((tries + 1)) of $MAX_TRIES): waiting for the jobs lock"
  flock -n -E 0 "$PIT_LOCK" flock -w 3600 "$JOBS_LOCK" sh -c '
    left=$(( '"$end"' - $(date +%s) - 120 ))
    [ "$left" -gt 1800 ] || { echo "too little time left before '"$END_AT"' - skipped"; exit 0; }
    echo "$(( '"$tries"' + 1 ))" > "'"$PIT_DATA"'/auto_tries"
    ulimit -v '"$MEM_KB"'
    cd "'"$APP"'" && exec nice -n 15 ionice -c3 timeout -k 60 "$left" "'"$PY"'" -m growth.growth_job --pit-auto --live-dir "'"$LIVE_DIR"'"
  ' >> "$PIT_DATA/nightly.log" 2>&1
  rc=$?
  log "backtest report done (exit $rc)"
  exit "$rc"
fi
nights=$(cat "$PIT_DATA/nights" 2>/dev/null || echo 0)
case "$nights" in ''|*[!0-9]*) nights=0 ;; esac
if [ "$nights" -ge "$MAX_NIGHTS" ]; then
  echo "stopped after $nights nights (MAX_NIGHTS)" > "$PIT_DATA/DONE"; log "max nights reached - stopping for good"; exit 0
fi

end="${PIT_END_EPOCH:-$(date -d "today $END_AT" +%s)}"
log "night $((nights + 1)) of $MAX_NIGHTS: waiting for the jobs lock"
# flock -n -E 0 on the pit lock: a second copy (manual start, overlapping cron) quietly does nothing
flock -n -E 0 "$PIT_LOCK" flock -w 3600 "$JOBS_LOCK" sh -c '
  left=$(( '"$end"' - $(date +%s) - 120 ))
  [ "$left" -gt 600 ] || { echo "too little time left before '"$END_AT"' - skipped"; exit 0; }
  echo "$(( '"$nights"' + 1 ))" > "'"$PIT_DATA"'/nights"
  ulimit -v '"$MEM_KB"'
  cd "'"$PIT_APP"'" && exec nice -n 15 ionice -c3 timeout -k 60 "$left" "'"$PY"'" -m growth.growth_job --pit-fill --seconds $((left - 60))
' >> "$PIT_DATA/nightly.log" 2>&1
rc=$?
log "night done (exit $rc)"
if tail -n 1 "$PIT_DATA/pit_fill_log.jsonl" 2>/dev/null | grep -q '"left": 0[,}]'; then
  echo "pool complete $(date +%F)" > "$PIT_DATA/DONE"; log "pool complete - stopping for good"
fi
[ "$rc" -eq 124 ] && rc=0                   # stopped by the 08:30 timeout: expected, resumes next night
exit "$rc"
