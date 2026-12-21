"""Automatic point-in-time backtest report (growth/auto_backtest.py): due only the night after the fill is DONE,
ONE Telegram report with n / alert group vs universe / beat rate + CI / components / PASS-FAIL, a proposal that is
applied ONLY by /growth approve (never alerts on by itself), and an empty proposal on FAIL."""

import json
import os
import random
import time
from datetime import date, timedelta

import pytest

import growth.config as gc
from growth import auto_backtest as ab
from growth import backtest, bt_analysis as ba, commands, growth_job, pipeline, pit_universe, store
from growth.config import load_config

from test_growth_pit_backtest import _rows

CFG = load_config(with_approved=False)
TODAY = date(2026, 12, 20)


def _noise(rows):
    for r in rows:
        r["fwd"]["h1"]["ret"] = random.Random(r["symbol"] + r["date"]).gauss(0, 15)
    return rows


# -- due --------------------------------------------------------------------------------------------------------------
def _done(days_ago: int):
    p = gc.DATA_DIR / "DONE"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text("pool complete\n")
    t = time.time() - days_ago * 86400
    os.utime(p, (t, t))


def test_due_only_the_night_after_done_and_only_once():
    today = date.today()
    assert ab.due(today)[0] is False                          # fill not finished
    _done(0)
    assert ab.due(today) == (False, "fill finished today: the backtest runs the next night")
    _done(1)
    assert ab.due(today) == (True, "")
    (gc.DATA_DIR / ab.DONE_MARK).write_text("{}")
    assert ab.due(today) == (False, "report already sent")


# -- report + proposal ------------------------------------------------------------------------------------------------
def _wf(rows):
    ba.add_universe_excess(rows, [1])
    return ba.walk_forward(rows, CFG)


def test_pass_report_has_all_parts_and_proposal_needs_approval():
    rows = _rows(n_dates=28, signal="growth")
    wf = _wf(rows)
    txt = ab.render(rows, wf, None, CFG)
    s = wf["test_alert"]
    assert "PASS ✅" in txt and f"Alert group: n={s['n']}" in txt
    assert "vs universe average" in txt and "95% CI" in txt and "beat rate" in txt
    assert "• growth: IC +" in txt and "→ predicts" in txt
    assert "still <b>OFF</b>" in txt and "/growth approve" in txt
    assert wf["train"]["n"] and "default:" not in txt
    prop = ab.proposal(wf, gc.now_ist())
    assert prop["source"] == "pit_walk_forward" and prop["overrides"]["alert"] == {"overall_min": wf["threshold"],
                                                                                   "enabled": True}
    assert max(prop["overrides"]["categories"], key=lambda c: prop["overrides"]["categories"][c]["weight"]) == "growth"
    json.dumps(prop)                                          # stored as JSON


def test_fail_report_and_empty_proposal():
    rows = _noise(_rows(n_dates=28, signal="growth"))
    wf = _wf(rows)
    assert wf["passes"] is False
    txt = ab.render(rows, wf, None, CFG)
    assert "FAIL ❌" in txt and "Nothing to approve" in txt and "/growth approve" not in txt
    assert ("(default: no threshold had enough picks in training)" in txt) == (not wf["train"].get("n"))
    assert ab.proposal(wf, gc.now_ist())["overrides"] == {}


# -- run: one message, proposal in the live folder, alerts stay off until /growth approve --------------------------------
@pytest.fixture
def fake_backtest(monkeypatch):
    holder = {"rows": _rows(n_dates=28, signal="growth")}
    monkeypatch.setattr(backtest, "run", lambda *a, **k: holder["rows"])
    monkeypatch.setattr(pipeline, "load_manual", lambda: {})
    monkeypatch.setattr(pit_universe, "coverage", lambda dates: {"2024-02-29": {"screen_passed": 10, "filled": 9}})
    monkeypatch.setattr(store, "load_prices", lambda mkt, sym, *a, **k: [("2019-01-01", 1.0, 0.0)])
    return holder


def _sender():
    sent = []
    return sent, lambda text, aid, dry: sent.append((text, aid, dry)) or True


def test_run_sends_one_report_and_writes_proposal_without_enabling(fake_backtest, tmp_path, monkeypatch):
    live = tmp_path / "live"
    sent, send = _sender()
    rep = ab.run(CFG, TODAY, False, live, send)
    assert rep["passes"] is True and len(sent) == 1 and sent[0][1] == "pit_backtest_report"
    assert "Sample: 90% of screen-passing stocks" in sent[0][0]
    assert (gc.DATA_DIR / ab.DONE_MARK).is_file() and (gc.DATA_DIR / "auto_backtest_report.txt").is_file()
    prop = json.loads((live / "proposal.json").read_text(encoding="utf-8"))
    assert prop["overrides"]["alert"]["enabled"] is True
    # live config is unchanged until the user approves
    monkeypatch.setattr(gc, "DATA_DIR", live)
    assert load_config()["alert"]["enabled"] is False
    out = commands.handle("/growth approve", TODAY)
    assert out[0].startswith("✅ Approved")
    assert load_config()["alert"]["enabled"] is True


def test_run_fail_leaves_nothing_to_approve(fake_backtest, tmp_path, monkeypatch):
    fake_backtest["rows"] = _noise(_rows(n_dates=28, signal="growth"))
    live = tmp_path / "live"
    sent, send = _sender()
    assert ab.run(CFG, TODAY, False, live, send)["passes"] is False and len(sent) == 1
    monkeypatch.setattr(gc, "DATA_DIR", live)
    assert commands.handle("/growth approve", TODAY)[0].startswith("Nothing to approve")
    assert load_config()["alert"]["enabled"] is False


def test_dry_run_writes_nothing(fake_backtest, tmp_path):
    live = tmp_path / "live"
    sent, send = _sender()
    ab.run(CFG, TODAY, True, live, send)
    assert sent[0][2] is True and not (live / "proposal.json").exists()
    assert not (gc.DATA_DIR / ab.DONE_MARK).exists()


def test_failed_send_is_an_error_and_not_marked_done(fake_backtest, tmp_path):
    with pytest.raises(RuntimeError, match="Telegram send failed"):
        ab.run(CFG, TODAY, False, tmp_path / "live", lambda *a: False)
    assert not (gc.DATA_DIR / ab.DONE_MARK).exists()


def test_missing_prices_is_a_clear_error(monkeypatch, tmp_path):
    monkeypatch.setattr(store, "load_prices", lambda *a, **k: [])
    with pytest.raises(RuntimeError, match="copy the price history"):
        ab.run(CFG, TODAY, False, tmp_path, lambda *a: True)


def test_monthly_backtest_never_replaces_the_pit_verdict():
    store.save_json("proposal.json", {"source": "pit_walk_forward", "overrides": {}})
    backtest.build_proposal({}, {"IN": {"weights": {c: 10 for c in CFG["categories"]}, "n_usable": 5,
                                        "overall_min": 70}}, CFG)
    assert store.load_json("proposal.json", None)["source"] == "pit_walk_forward"
    assert store.load_json("proposal_monthly.json", None)["overrides"]["alert"] == {"overall_min": 70}


# -- growth_job --pit-auto -----------------------------------------------------------------------------------------------
def test_cli_not_due_does_nothing(monkeypatch):
    monkeypatch.setattr(ab, "run", lambda *a, **k: pytest.fail("must not run"))
    assert growth_job.main(["--pit-auto"]) == 0


def test_cli_failure_sends_failed_alert(monkeypatch):
    _done(1)
    reasons = []
    monkeypatch.setattr(ab, "run", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("boom")))
    monkeypatch.setattr(growth_job, "fail_alert", lambda reason, dry: reasons.append(reason))
    assert growth_job.main(["--pit-auto", "--live-dir", "x"]) == 1
    assert reasons == ["backtest report: RuntimeError: boom"]


# -- partial-history companies: counted, and the result without them ----------------------------------------------
def test_survivorship_section():
    rows = _rows(n_dates=28, signal="growth")
    wf = _wf(rows)
    syms = sorted({r["symbol"] for r in rows})
    partial = set(syms[:5]) | {"NEVERIN"}
    for r in rows:
        r["gate"] = r["symbol"] == syms[0]
    dropped = [{k: v for k, v in r.items() if k not in ("xu", "uavg")} for r in rows if r["symbol"] not in partial]
    txt = ab.render(rows, wf, None, CFG, ab.survivorship(rows, wf, partial, dropped, CFG))
    n = sum(1 for r in rows if r["symbol"] in partial)
    assert f"included 5 ({n} company-dates), excluded 1 " in txt and f"{n // 5} stopped by the coverage gate" in txt
    assert "Dropped entirely (retrained)" in txt and "verdict without them:" in txt
