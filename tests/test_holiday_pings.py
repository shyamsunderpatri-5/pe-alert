"""On NSE / IBJA holidays gold, PE and IPO still run from cron and must EXIT 0: deploy/run.sh then pings
healthchecks.io with exit code 0 (success), so a holiday never shows up as "down" or "failed"."""

import sys
from datetime import date, datetime

import pandas as pd
import pytest

sys.path.insert(0, "src")
sys.path.insert(0, "GE")
import gold_alert as ga  # noqa: E402
from evaluator import evaluate  # noqa: E402
import zones  # noqa: E402

from ipo import collect, ipo_alert  # noqa: E402

HOLIDAY = date(2026, 11, 24)          # an IBJA/NSE holiday (Tuesday) in the fixtures


def test_gold_job_exits_0_on_ibja_holiday(monkeypatch):
    sent = []
    monkeypatch.setattr(sys, "argv", ["gold_alert.py", "--check-now"])
    monkeypatch.setattr(ga, "today_ist", lambda: HOLIDAY)
    monkeypatch.setattr(ga, "load_state", lambda: {})
    monkeypatch.setattr(ga, "save_state", lambda s: None)
    monkeypatch.setattr(ga, "send_telegram", lambda *a, **k: sent.append(a) or True)
    monkeypatch.setattr(ga, "fetch_ibja_rates", lambda **k: {"am": {}, "pm": {}, "holidays": {HOLIDAY}})
    with pytest.raises(SystemExit) as e:
        ga.main()
    assert e.value.code == 0 and sent == []          # success ping, no message


def _pe_history(last: date) -> pd.DataFrame:
    days = pd.bdate_range(end=pd.Timestamp(last), periods=1300)
    return pd.DataFrame({"DATE": days, "pe": [22.0 + (i % 50) / 25 for i in range(len(days))]})


@pytest.mark.parametrize("today,last_data", [
    (date(2026, 11, 24), date(2026, 11, 23)),        # one-day holiday: yesterday's PE
    (date(2026, 11, 25), date(2026, 11, 20)),        # Mon+Tue+Wed closed (longer than any NSE break): still fine
])
def test_pe_evaluates_without_error_on_holiday(today, last_data):
    r = evaluate(_pe_history(last_data), index_name="NIFTY 500", window_years=5, margin_pct=7.0, today=today)
    assert r.as_of == last_data                      # no exception -> main() exits 0 -> success ping
    st = {"last_eval_as_of": last_data.isoformat()}
    assert zones.decide(st, r.as_of, 20.0)[0] is None   # same NSE date again: no repeat alert


def test_ipo_job_exits_cleanly_on_nse_holiday(monkeypatch, tmp_path):
    monkeypatch.setattr(ipo_alert, "DATA_DIR", tmp_path)            # cache dir stays out of the real data dir
    monkeypatch.setattr(collect, "is_trading_day", lambda f, c, d: False)
    monkeypatch.setattr(collect, "discover", lambda *a, **k: pytest.fail("must not fetch on a holiday"))
    ipo_alert.main(["--now", "2026-12-25T14:35"])     # returns normally -> exit 0 -> success ping
