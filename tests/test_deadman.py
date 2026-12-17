"""Dead-man's switch: every scheduled job is watched by healthchecks.io, pings never leak the key or break a job."""

import os
import re
import shutil
import stat
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "deploy"))
import healthchecks_setup as hs  # noqa: E402

CFG = yaml.safe_load((ROOT / "deploy" / "healthchecks.yaml").read_text(encoding="utf-8"))
SLUGS = {c["slug"] for c in CFG["checks"]}
UNWATCHED = {"bot", "watch"}          # bot: listener every minute; watch: observation log, no alerts


def _cron_jobs() -> set[str]:
    jobs = set()
    for line in (ROOT / "deploy" / "crontab").read_text(encoding="utf-8").splitlines():
        m = re.search(r'run\.sh"?\s+([\w-]+)', line)
        if m and not line.lstrip().startswith("#"):
            jobs.add(m.group(1))
    return jobs


def test_every_scheduled_job_has_a_check():
    jobs = _cron_jobs()
    assert "heartbeat" in jobs and "server" in SLUGS
    missing = {j for j in jobs - UNWATCHED - {"heartbeat"} if j not in SLUGS}
    assert not missing, f"cron jobs without a healthchecks.io check: {missing}"


def test_run_sh_reports_each_watched_job():
    sh = (ROOT / "deploy" / "run.sh").read_text(encoding="utf-8")
    for slug in SLUGS - {"server"}:
        assert re.search(rf"\bhcjob {re.escape(slug)} ", sh), f"run.sh does not report {slug}"
    assert "hc server" in sh
    assert "set -x" not in sh                       # would echo the ping URL (with the key) into logs


def test_payloads_match_config():
    body = {b["slug"]: b for b in hs.payloads(CFG)}
    assert set(body) == SLUGS
    for c in CFG["checks"]:
        b = body[c["slug"]]
        assert b["grace"] == c["grace"] * 60 and b["tz"] == "Asia/Kolkata" and b["unique"] == ["slug"]
        assert b["channels"] == "*" and len(b["schedule"].split()) == 5


def test_setup_sends_key_only_in_header_and_never_prints_it(monkeypatch, capsys):
    monkeypatch.setenv("HC_API_KEY", "SECRET-api-key-123")
    sent = []

    class R:
        status_code = 201

    monkeypatch.setattr(hs.requests, "post", lambda url, json, headers, timeout: sent.append((url, json, headers)) or R())
    assert hs.main([]) == 0
    out = capsys.readouterr().out
    assert len(sent) == len(SLUGS) and "SECRET" not in out
    assert all(h == {"X-Api-Key": "SECRET-api-key-123"} and "SECRET" not in u + str(j) for u, j, h in sent)


def test_setup_without_key_says_missing(monkeypatch, capsys):
    monkeypatch.delenv("HC_API_KEY", raising=False)
    monkeypatch.setattr(hs, "load_env", lambda: None)
    assert hs.main([]) == 1 and "missing" in capsys.readouterr().out


def test_dry_run_needs_no_key(monkeypatch, capsys):
    monkeypatch.delenv("HC_API_KEY", raising=False)
    assert hs.main(["--dry-run"]) == 0
    out = capsys.readouterr().out
    assert all(s in out for s in SLUGS)


# ---- run.sh itself (Linux server only: needs sh + flock) -------------------------------------------------------
needs_shell = pytest.mark.skipif(not (shutil.which("sh") and shutil.which("flock")) or os.name == "nt",
                                 reason="needs a POSIX shell and flock (runs on the server)")


def _exe(p: Path, body: str) -> None:
    p.write_text("#!/bin/sh\n" + body, encoding="utf-8")
    p.chmod(p.stat().st_mode | stat.S_IEXEC)


def _sandbox(tmp_path: Path, key: str | None, py_exit: int = 0) -> tuple[dict, Path]:
    home = tmp_path / "home"
    (home / "app" / "GE").mkdir(parents=True)
    (home / "app" / "src").mkdir()
    (home / "venv" / "bin").mkdir(parents=True)
    if key is not None:
        (home / "app" / ".env").write_text(f'OTHER=1\nHC_PING_KEY="{key}"\n', encoding="utf-8")
    bin_ = tmp_path / "bin"
    bin_.mkdir()
    log = tmp_path / "curl.log"
    _exe(bin_ / "curl", f'for a in "$@"; do last="$a"; done; echo "$last" >> "{log}"\n')
    _exe(home / "venv" / "bin" / "python", f"exit {py_exit}\n")
    env = {"HOME": str(home), "PATH": f"{bin_}:{os.environ['PATH']}", "JOBS_LOCK": str(tmp_path / "jobs.lock")}
    return env, log


def _run(env: dict, job: str) -> subprocess.CompletedProcess:
    return subprocess.run(["sh", str(ROOT / "deploy" / "run.sh"), job], env=env, capture_output=True, text=True, timeout=60)


@needs_shell
def test_heartbeat_pings_server_without_echoing_key(tmp_path):
    env, log = _sandbox(tmp_path, "k3y-SECRET")
    r = _run(env, "heartbeat")
    assert r.returncode == 0 and "k3y-SECRET" not in r.stdout + r.stderr
    assert log.read_text().split() == ["https://hc-ping.com/k3y-SECRET/server"]


@needs_shell
def test_job_reports_start_and_exit_code(tmp_path):
    env, log = _sandbox(tmp_path, "k3y", py_exit=3)
    r = _run(env, "gold")
    assert r.returncode == 3
    assert sorted(log.read_text().split()) == ["https://hc-ping.com/k3y/gold/3", "https://hc-ping.com/k3y/gold/start"]
    assert "k3y" not in (Path(env["HOME"]) / "data" / "logs" / "gold.log").read_text()


@needs_shell
def test_no_key_no_pings_and_job_still_runs(tmp_path):
    env, log = _sandbox(tmp_path, None)
    assert _run(env, "pe").returncode == 0 and not log.exists()


@needs_shell
def test_failed_ping_never_breaks_the_job(tmp_path):
    env, log = _sandbox(tmp_path, "k3y")
    _exe(Path(env["PATH"].split(":")[0]) / "curl", "exit 7\n")      # network down
    assert _run(env, "gold").returncode == 0


@needs_shell
def test_growth_backtest_skips_other_sundays_with_success_ping(tmp_path):
    env, log = _sandbox(tmp_path, "k3y", py_exit=5)
    _exe(Path(env["PATH"].split(":")[0]) / "date", 'case "$1" in +%d) echo 15;; *) /bin/date "$@";; esac\n')
    r = _run(env, "growth-backtest")
    assert r.returncode == 0 and log.read_text().split() == ["https://hc-ping.com/k3y/growth-backtest/0"]


@needs_shell
def test_growth_backtest_runs_first_sunday(tmp_path):
    env, log = _sandbox(tmp_path, "k3y", py_exit=0)
    _exe(Path(env["PATH"].split(":")[0]) / "date", 'case "$1" in +%d) echo 03;; *) /bin/date "$@";; esac\n')
    assert _run(env, "growth-backtest").returncode == 0
    assert sorted(log.read_text().split()) == ["https://hc-ping.com/k3y/growth-backtest/0",
                                               "https://hc-ping.com/k3y/growth-backtest/start"]


@needs_shell
def test_growth_scan_paused_with_success_ping_while_backtest_fill_runs(tmp_path):
    env, log = _sandbox(tmp_path, "k3y", py_exit=5)            # the job itself would fail: it must not run
    pit = tmp_path / "pit-data"
    pit.mkdir()
    env["PIT_DATA"] = str(pit)
    r = _run(env, "growth")
    assert r.returncode == 0 and log.read_text().split() == ["https://hc-ping.com/k3y/growth/0"]
    assert "paused" in (Path(env["HOME"]) / "data" / "logs" / "growth.log").read_text()
    _exe(Path(env["PATH"].split(":")[0]) / "date", 'case "$1" in +%d) echo 03;; *) /bin/date "$@";; esac\n')
    log.unlink()
    assert _run(env, "growth-backtest").returncode == 0              # first Sunday, but fill still running
    assert log.read_text().split() == ["https://hc-ping.com/k3y/growth-backtest/0"]


@needs_shell
def test_growth_scan_runs_when_fill_done_or_absent(tmp_path):
    env, log = _sandbox(tmp_path, "k3y", py_exit=0)
    pit = tmp_path / "pit-data"
    pit.mkdir()
    (pit / "DONE").write_text("pool complete\n")
    env["PIT_DATA"] = str(pit)
    assert _run(env, "growth").returncode == 0                       # fill done, backtest report not sent yet
    assert log.read_text().split() == ["https://hc-ping.com/k3y/growth/0"]
    log.unlink()
    (pit / "auto_backtest.done").write_text("{}\n")
    assert _run(env, "growth").returncode == 0
    assert sorted(log.read_text().split()) == ["https://hc-ping.com/k3y/growth/0", "https://hc-ping.com/k3y/growth/start"]
    log.unlink()
    env["PIT_DATA"] = str(tmp_path / "none")
    assert _run(env, "growth").returncode == 0 and "growth/start" in log.read_text()
# ---- growth-pit nightly fill guard (deploy/growth_pit.sh) ------------------------------------------------------
def _pit_sandbox(tmp_path: Path, fill_left: int = 5, py_exit: int = 0) -> tuple[dict, Path]:
    env, log = _sandbox(tmp_path, "k3y")
    home = Path(env["HOME"])
    (home / "growth-pit" / "growth").mkdir(parents=True)
    data = home / "growth-pit-data"
    data.mkdir()
    (home / "app" / "deploy").mkdir()
    shutil.copy(ROOT / "deploy" / "growth_pit.sh", home / "app" / "deploy" / "growth_pit.sh")
    # fake python: records its arguments and appends the fill log line the real job writes
    _exe(home / "venv" / "bin" / "python",
         f'echo "$@" >> "{data}/py_args"\n'
         f'echo \'{{"pool": 9, "left": {fill_left}}}\' >> "{data}/pit_fill_log.jsonl"\nexit {py_exit}\n')
    import time
    env["PIT_END_EPOCH"] = str(int(time.time()) + 3600)
    env["PIT_LOCK"] = str(tmp_path / "pit.lock")
    return env, data


@needs_shell
def test_growth_pit_runs_counts_night_and_reports(tmp_path):
    env, data = _pit_sandbox(tmp_path)
    r = _run(env, "growth-pit")
    assert r.returncode == 0, r.stderr
    assert (data / "nights").read_text().strip() == "1" and not (data / "DONE").exists()
    args = (data / "py_args").read_text()
    assert "-m growth.growth_job --pit-fill --seconds" in args
    log = (tmp_path / "curl.log").read_text().split()
    assert sorted(log) == ["https://hc-ping.com/k3y/growth-pit/0", "https://hc-ping.com/k3y/growth-pit/start"]


@needs_shell
def test_growth_pit_marks_done_when_pool_complete_then_does_nothing(tmp_path):
    env, data = _pit_sandbox(tmp_path, fill_left=0)
    assert _run(env, "growth-pit").returncode == 0
    assert (data / "DONE").read_text().startswith("pool complete")
    (data / "py_args").unlink()
    assert _run(env, "growth-pit").returncode == 0 and not (data / "py_args").exists()


@needs_shell
def test_growth_pit_stops_after_max_nights(tmp_path):
    env, data = _pit_sandbox(tmp_path)
    (data / "nights").write_text("21\n")
    assert _run(env, "growth-pit").returncode == 0
    assert not (data / "py_args").exists() and "21 nights" in (data / "DONE").read_text()


@needs_shell
def test_growth_pit_missing_copy_or_late_start_is_a_quiet_success(tmp_path):
    env, data = _pit_sandbox(tmp_path)
    import time
    env["PIT_END_EPOCH"] = str(int(time.time()) + 300)          # under 10 min before 08:30: skip
    assert _run(env, "growth-pit").returncode == 0 and not (data / "py_args").exists()
    assert not (data / "nights").exists()                        # a skipped night does not count
    shutil.rmtree(Path(env["HOME"]) / "growth-pit")
    assert _run(env, "growth-pit").returncode == 0


@needs_shell
def test_growth_pit_failure_reported(tmp_path):
    env, data = _pit_sandbox(tmp_path, py_exit=1)
    assert _run(env, "growth-pit").returncode == 1
    assert "https://hc-ping.com/k3y/growth-pit/1" in (tmp_path / "curl.log").read_text().split()


# ---- the night after DONE: walk-forward backtest report (growth/auto_backtest.py) -------------------------------------
def _done_yesterday(data: Path) -> None:
    import time
    (data / "DONE").write_text("pool complete\n")
    t = time.time() - 86400
    os.utime(data / "DONE", (t, t))


@needs_shell
def test_growth_pit_runs_backtest_report_the_night_after_done(tmp_path):
    env, data = _pit_sandbox(tmp_path)
    (data / "DONE").write_text("pool complete\n")                   # finished today: nothing yet
    assert _run(env, "growth-pit").returncode == 0 and not (data / "py_args").exists()
    _done_yesterday(data)
    assert _run(env, "growth-pit").returncode == 0
    args = (data / "py_args").read_text()
    assert "-m growth.growth_job --pit-auto --live-dir" in args and args.strip().endswith("/data/growth")
    assert "--pit-fill" not in args and (data / "auto_tries").read_text().strip() == "1"
    (data / "auto_backtest.done").write_text("{}\n")                # sent: never again
    (data / "py_args").unlink()
    assert _run(env, "growth-pit").returncode == 0 and not (data / "py_args").exists()


@needs_shell
def test_growth_pit_backtest_report_failure_retries_then_gives_up(tmp_path):
    env, data = _pit_sandbox(tmp_path, py_exit=1)
    _done_yesterday(data)
    for i in (1, 2, 3):
        assert _run(env, "growth-pit").returncode == 1
        assert (data / "auto_tries").read_text().strip() == str(i)
    (data / "py_args").unlink()
    assert _run(env, "growth-pit").returncode == 0 and not (data / "py_args").exists()
    assert "gave up after 3" in (data / "auto_backtest.done").read_text()
