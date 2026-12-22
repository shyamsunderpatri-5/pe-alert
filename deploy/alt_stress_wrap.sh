#!/bin/sh
# TEST-ONLY wrapper (run on the VM, survives closing Claude Code): wait for the alt_backtest rebuild to finish, run the
# stress tests, send ONE Telegram summary (a failure note instead if something broke). Log: ~/alt-bt/stress_wrap.log
cd "$HOME/alt-bt" || exit 1
export GROWTH_DATA_DIR="$HOME/growth-pit-data"; PY="$HOME/venv/bin/python"
note() { "$PY" -c "import sys; from growth import growth_job; growth_job.send(sys.argv[1], 'alt_stress_failed', False)" "$1"; }
while pgrep -f "python -m growth.alt_backtest" >/dev/null; do sleep 60; done
if ! "$PY" -m growth.alt_stress --send > "$HOME/alt-bt/stress.log" 2>&1; then
  note "Momentum stress test FAILED (see ~/alt-bt/stress.log on the VM). Nothing else was sent." || true
fi
