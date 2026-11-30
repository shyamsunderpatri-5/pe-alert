"""Regression tests for the PE Alert audit fixes (math, staleness, cooldown, silent failures)."""

import json
import sys
from datetime import date
from pathlib import Path
from unittest.mock import MagicMock, patch

import numpy as np
import pandas as pd
import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

import evaluator  # noqa: E402
import main as pe_main  # noqa: E402
import state_manager  # noqa: E402
from data_source import fetch_pe_history  # noqa: E402
from evaluator import evaluate, trading_days_between  # noqa: E402
from notifiers import Telegram  # noqa: E402

TODAY = date(2026, 11, 27)  # a Friday


def _df(values, end=TODAY):
    dates = pd.bdate_range(end=pd.Timestamp(end), periods=len(values))
    return pd.DataFrame({"DATE": dates, "pe": values})


# ---------------------------------------------------------------- workflow
class TestWorkflow:
    def test_github_schedule_disabled_runs_on_oracle(self):
        # Scheduling moved to the Oracle VM cron (see DEPLOY.md); GitHub is manual-only,
        # so the two never send duplicate alerts.
        for wf in ("pe-alert.yml", "gold-alert.yml"):
            text = (ROOT / ".github/workflows" / wf).read_text(encoding="utf-8")
            assert "schedule:" not in text and "workflow_dispatch" in text

    @pytest.mark.parametrize("wf", ["pe-alert.yml", "gold-alert.yml"])
    def test_state_push_is_not_silently_swallowed(self, wf):
        text = (ROOT / ".github/workflows" / wf).read_text(encoding="utf-8")
        assert "|| true)" not in text and ") || true" not in text
        assert "git pull --rebase origin main" in text
        assert "exit 1" in text


# ---------------------------------------------------------------- evaluator math
class TestEvaluatorMath:
    def test_discount_formula_exact(self):
        # median of [20,20,20,20,17] = 20 -> (20-17)/20*100 = 15.0
        r = evaluate(_df([20, 20, 20, 20, 17]), "T", 5, margin_pct=7.0, today=TODAY)
        assert r.discount_pct == 15.0
        assert r.valuation_tier == "DEEP_VALUE"
        assert r.triggered is True

    def test_exactly_7pct_is_mild_and_triggered(self):
        # median 100 -> current 93 => exactly 7% (float noise must not flip it)
        r = evaluate(_df([100, 100, 100, 100, 93]), "T", 5, margin_pct=7.0, today=TODAY)
        assert r.valuation_tier == "MILD_VALUE"
        assert r.triggered is True

    def test_just_below_7pct_is_fair_not_triggered(self):
        r = evaluate(_df([100, 100, 100, 100, 93.01]), "T", 5, margin_pct=7.0, today=TODAY)
        assert r.valuation_tier == "FAIR_VALUE"
        assert r.triggered is False

    def test_nans_and_duplicates_excluded_from_median(self):
        dates = list(pd.bdate_range(end=pd.Timestamp(TODAY), periods=4))
        df = pd.DataFrame({
            "DATE": [dates[0], dates[1], dates[1], dates[1], dates[2], dates[3]],
            "pe": [20.0, 99.0, 99.0, 22.0, np.nan, 21.0],  # dup date -> keep last (22)
        })
        r = evaluate(df, "T", 5, margin_pct=7.0, today=TODAY)
        # valid unique rows: 20, 22, 21 -> median 21
        assert r.baseline_pe == 21.0
        assert r.current_pe == 21.0

    def test_non_positive_pe_rows_dropped(self):
        r = evaluate(_df([20, 0, -5, 20, 20]), "T", 5, margin_pct=7.0, today=TODAY)
        assert r.baseline_pe == 20.0

    def test_hard_consolidated_floor_even_if_guard_disabled(self):
        # Data from 2021 incl. inflated standalone PEs before 2021-04-01
        dates = pd.to_datetime(["2021-03-30", "2021-03-31", "2021-04-01", "2021-04-05", "2021-04-06"])
        df = pd.DataFrame({"DATE": dates, "pe": [40.0, 40.0, 20.0, 20.0, 20.0]})
        r = evaluate(df, "T", window_years=5, max_stale_days=None,
                     enforce_consolidated_cutoff=False, today=date(2021, 4, 6))
        assert r.baseline_pe == 20.0

    def test_all_nan_raises(self):
        with pytest.raises(ValueError):
            evaluate(_df([np.nan, np.nan]), "T", 5, today=TODAY)


# ---------------------------------------------------------------- staleness
class TestStaleness:
    def test_trading_days_between(self):
        assert trading_days_between(date(2026, 11, 27), date(2026, 11, 30)) == 1  # Fri -> Mon
        assert trading_days_between(date(2026, 11, 27), date(2026, 11, 29)) == 0  # weekend
        assert trading_days_between(date(2026, 11, 27), date(2026, 11, 27)) == 0

    def test_three_trading_days_ok(self):
        r = evaluate(_df([20, 20, 20]), "T", 5, today=date(2026, 12, 2))  # Fri -> Wed = 3
        assert r.as_of == TODAY

    def test_four_trading_days_raises(self):
        with pytest.raises(RuntimeError, match="Stale data alert"):
            evaluate(_df([20, 20, 20]), "T", 5, today=date(2026, 12, 3))  # Fri -> Thu = 4

    def test_today_ist_is_fixed_offset(self):
        from datetime import datetime, timedelta, timezone
        assert evaluator.today_ist() == datetime.now(timezone(timedelta(hours=5, minutes=30))).date()


# ---------------------------------------------------------------- cooldown
class TestCooldown:
    @pytest.fixture(autouse=True)
    def _state(self, monkeypatch, tmp_path):
        self.f = tmp_path / "alert_state.json"
        monkeypatch.setattr(state_manager, "_STATE_FILE", self.f)

    def _ask(self, d, tier="MILD_VALUE", pe=22.0):
        return state_manager.should_send_alert(as_of=d, current_tier=tier, current_pe=pe,
                                               cooldown_days=3, deeper_dip_pct=1.5)

    def test_three_day_cooldown_boundaries(self):
        state_manager.record_alert_sent(date(2026, 11, 2), 22.0, "MILD_VALUE")
        assert self._ask(date(2026, 11, 2))[0] is False   # same-day rerun
        assert self._ask(date(2026, 11, 4))[0] is False   # 2 days
        ok, reason = self._ask(date(2026, 11, 5))         # 3 days
        assert ok and "cooldown_elapsed_3" in reason

    def test_deep_value_bypasses_cooldown_once(self):
        state_manager.record_alert_sent(date(2026, 11, 2), 22.0, "MILD_VALUE")
        ok, reason = self._ask(date(2026, 11, 3), tier="DEEP_VALUE", pe=21.9)
        assert ok and reason == "tier_upgrade_to_deep_value"
        state_manager.record_alert_sent(date(2026, 11, 3), 21.9, "DEEP_VALUE")
        assert self._ask(date(2026, 11, 4), tier="DEEP_VALUE", pe=21.9)[0] is False

    def test_deeper_dip_bypasses_cooldown(self):
        state_manager.record_alert_sent(date(2026, 11, 2), 22.0, "MILD_VALUE")
        ok, reason = self._ask(date(2026, 11, 3), pe=21.67)  # exactly 1.5% lower
        assert ok and reason.startswith("deeper_dip_detected")

    def test_corrupt_last_pe_does_not_crash(self):
        self.f.write_text(json.dumps({"last_alert_date": "2026-11-02", "last_alert_pe": 0,
                                      "last_alert_tier": "MILD_VALUE"}), encoding="utf-8")
        assert self._ask(date(2026, 11, 3))[0] is False

    def test_state_write_is_atomic(self):
        state_manager.record_alert_sent(date(2026, 11, 2), 22.0, "MILD_VALUE")
        assert json.loads(self.f.read_text())["last_alert_pe"] == 22.0
        assert not self.f.with_suffix(".json.tmp").exists()


# ---------------------------------------------------------------- data source failures
def _resp(status=200, text="", json_data=None):
    m = MagicMock(status_code=status, text=text)
    if status >= 400:
        import requests
        m.raise_for_status.side_effect = requests.HTTPError(f"{status} Forbidden")
    m.json.return_value = json_data
    return m


class TestDataSourceFailures:
    @patch("data_source.time.sleep")
    @patch("data_source.requests.post")
    def test_http_403_raises_after_retries(self, mock_post, _sleep):
        mock_post.return_value = _resp(403)
        with pytest.raises(RuntimeError, match="failed after 3 attempts"):
            fetch_pe_history("NIFTY 500", years=1, attempts=3, min_rows_per_year=1)
        assert mock_post.call_count == 3

    @patch("data_source.requests.post")
    def test_timeout_raises(self, mock_post):
        import requests
        mock_post.side_effect = requests.Timeout("timed out")
        with pytest.raises(RuntimeError, match="timed out"):
            fetch_pe_history("NIFTY 500", years=1, attempts=1)

    @patch("data_source.requests.post")
    def test_schema_change_raises(self, mock_post):
        rows = [{"Date": "18 Oct 2026", "PE": "21"}]
        mock_post.return_value = _resp(text=json.dumps(rows), json_data=rows)
        with pytest.raises(RuntimeError, match="schema changed"):
            fetch_pe_history("NIFTY 500", years=1, attempts=1, min_rows_per_year=1)

    @patch("data_source.requests.post")
    def test_truncation_counted_after_dropping_nans(self, mock_post):
        rows = [{"DATE": "18 Oct 2026", "pe": "21"}, {"DATE": "19 Oct 2026", "pe": "-"}]
        mock_post.return_value = _resp(text=json.dumps(rows), json_data=rows)
        with pytest.raises(RuntimeError, match="truncated"):
            fetch_pe_history("NIFTY 500", years=1, attempts=1, min_rows_per_year=2)


# ---------------------------------------------------------------- notifier + main
class TestTelegramFallback:
    @patch("notifiers.requests.post")
    def test_markdown_400_retries_plain(self, mock_post, monkeypatch):
        monkeypatch.setenv("TELEGRAM_TOKEN", "t")
        monkeypatch.setenv("TELEGRAM_CHAT_ID", "1")
        bad, good = MagicMock(status_code=400), MagicMock(status_code=200)
        mock_post.side_effect = [bad, good]
        Telegram().send("window_years <= 5 *broken")
        assert mock_post.call_count == 2
        assert "parse_mode" not in mock_post.call_args.kwargs["json"]


class _Recorder:
    sent: list = []

    def send(self, text):
        _Recorder.sent.append(text)


class _Broken:
    def send(self, text):
        raise ConnectionError("down")


class TestMainNeverSilent:
    @pytest.fixture(autouse=True)
    def _setup(self, monkeypatch, tmp_path):
        _Recorder.sent = []
        monkeypatch.setattr(sys, "argv", ["main.py"])
        monkeypatch.setattr(state_manager, "_STATE_FILE", tmp_path / "s.json")

    def test_fetch_error_sends_explicit_alert(self, monkeypatch):
        monkeypatch.setattr(pe_main, "REGISTRY", {"telegram": _Recorder, "email": _Recorder})
        monkeypatch.setattr(pe_main, "fetch_pe_history",
                            MagicMock(side_effect=RuntimeError("HTTP 403 Forbidden")))
        with pytest.raises(SystemExit) as e:
            pe_main.main()
        assert e.value.code == 1
        assert _Recorder.sent and all("FAILED" in m and "403" in m for m in _Recorder.sent)

    def test_stale_data_sends_explicit_alert(self, monkeypatch):
        monkeypatch.setattr(pe_main, "REGISTRY", {"telegram": _Recorder, "email": _Recorder})
        monkeypatch.setattr(pe_main, "fetch_pe_history",
                            MagicMock(return_value=_df([20, 20, 20], end=date(2020, 1, 1))))
        with pytest.raises(SystemExit):
            pe_main.main()
        assert any("Stale" in m for m in _Recorder.sent)

    def test_all_channels_failing_exits_nonzero_and_no_state(self, monkeypatch, tmp_path):
        monkeypatch.setattr(pe_main, "REGISTRY", {"telegram": _Broken, "email": _Broken})
        monkeypatch.setattr(pe_main, "fetch_pe_history", MagicMock(return_value=_df([20] * 5 + [17], end=evaluator.today_ist())))
        with pytest.raises(SystemExit) as e:
            pe_main.main()
        assert e.value.code == 1
        assert not (tmp_path / "s.json").exists()
