"""Automatic India point-in-time backtest: once, the night after the backtest fill finishes.

deploy/growth_pit.sh runs `python -m growth.growth_job --pit-auto --live-dir ~/data/growth` (code from ~/app,
GROWTH_DATA_DIR = the fill's data folder) when the fill wrote DONE on an EARLIER day and no report was sent yet.
It runs the full walk-forward test (bt_analysis.walk_forward: weights + threshold chosen on as-of dates up to
2022-12-31, tested on later dates only) and sends ONE Telegram report to the private chat: sample size, alert group
vs the equal-weighted universe average, beat rate with its 95% CI, component analysis, PASS/FAIL.

Never switches anything on. The verdict goes to proposal.json in the LIVE growth folder (source "pit_walk_forward"):
- PASS: trained weights + threshold + alert.enabled: true, applied only by /growth approve;
- FAIL: an empty proposal, so /growth approve answers "nothing to approve" and alerts stay off.
The full text report (all horizons) is kept in auto_backtest_report.txt next to the fill data.
"""

from __future__ import annotations

import json
import logging
import statistics
from datetime import date, datetime
from pathlib import Path
from typing import Callable

from . import backtest, pipeline, pit_universe, store
from . import bt_analysis as ba
from . import config
from .config import IST, data_path, now_ist
from .messages import e

logger = logging.getLogger("growth.auto_backtest")
DONE_MARK = "auto_backtest.done"   # written after the report is sent; growth_pit.sh then does nothing for good
SOURCE = "pit_walk_forward"


def due(today: date, data_dir: Path | None = None) -> tuple[bool, str]:
    d = data_dir or config.DATA_DIR
    done = d / "DONE"
    if not done.is_file():
        return False, "backtest fill not finished"
    if (d / DONE_MARK).is_file():
        return False, "report already sent"
    if datetime.fromtimestamp(done.stat().st_mtime, IST).date() >= today:
        return False, "fill finished today: the backtest runs the next night"
    return True, ""


def _mean(xs: list[float]) -> float | None:
    return statistics.mean(xs) if xs else None


def _vs_universe(rows: list[dict], h: int) -> dict:
    """Alert group's average forward return vs the universe average on the same dates (once per company-year)."""
    k = f"h{h}"
    rs = [r for r in ba.once_per_year(rows) if r.get("xu", {}).get(k) is not None]
    return {"grp": _mean([r["fwd"][k]["ret"] for r in rs]), "univ": _mean([r["uavg"][k] for r in rs])}


def _pct(v: float | None) -> str:
    return "n/a" if v is None else f"{v:+.1f}%"


def _stat_line(name: str, s: dict) -> str:
    if not s.get("n"):
        return f"{name}: n=0"
    return (f"{name}: n={s['n']}, median vs universe {_pct(s['median_xu'])}, beat {s['beat_u']:.0f}% "
            f"(95% CI {s['ci'][0]:.0f}–{s['ci'][1]:.0f}%)")


def components(rows: list[dict], h: int) -> list[dict]:
    out = []
    for c in ba.CATS:
        q = ba.quintiles(rows, lambda r, c=c: r["cats"].get(c))
        s5, s1 = ba.stats(q.get(5, []), h), ba.stats(q.get(1, []), h)
        ic, nd = ba.mean_ic(rows, lambda r, c=c: r["cats"].get(c), h)
        verdict = "no data" if ic is None else "predicts" if ic > 0.03 else "HURTS" if ic < -0.03 else "no signal"
        out.append({"cat": c, "ic": ic, "dates": nd, "q5": s5.get("median_xu"), "q1": s1.get("median_xu"),
                    "verdict": verdict})
    return out


def survivorship(rows: list[dict], wf: dict, partial: set[str], dropped: list[dict], cfg: dict) -> list[str]:
    """Report section: how the partial-history companies were treated, and the result without them."""
    mine = [r for r in rows if r["symbol"] in partial]
    inc = {r["symbol"] for r in mine}
    picks = [r for r in ba.alert_group(mine, wf["weights"], wf["threshold"]) if r["date"] > wf["train_end"]]
    L = ["", "<b>Partial history (survivorship check)</b>",
         f"{len(partial)} companies have filings that could not be read (NSE 404); those periods are N/A.",
         f"• included {len(inc)} ({len(mine)} company-dates), excluded {len(partial - inc)} "
         f"(never had 4 quarterly results and passed the universe screen)",
         f"• of their company-dates: {sum(1 for r in mine if r.get('gate'))} stopped by the coverage gate; "
         f"{len(picks)} in the out-of-sample alert group"]
    if not dropped:
        return L + ["• without them: no rows"]
    ba.add_universe_excess(dropped, [wf["h"]])
    w2 = ba.walk_forward(dropped, cfg)
    L.append("• " + _stat_line("With them", wf["test_alert"]))
    L.append("• " + _stat_line("Dropped entirely (retrained)", w2["test_alert"]))
    same = w2["passes"] == wf["passes"]
    L.append(f"• verdict without them: {'PASS' if w2['passes'] else 'FAIL'} — "
             + ("same verdict" if same else "⚠ <b>the verdict CHANGES</b>: do not rely on it"))
    return L


def render(rows: list[dict], wf: dict, cov: dict | None, cfg: dict, extra: list[str] | None = None) -> str:
    """The ONE Telegram message (HTML). rows must already carry universe excess (ba.add_universe_excess)."""
    h = wf["h"]
    test = [r for r in rows if r["date"] > wf["train_end"]]
    grp = ba.alert_group(test, wf["weights"], wf["threshold"])
    s = wf["test_alert"]
    vs = _vs_universe(grp, h)
    verdict = "PASS ✅" if wf["passes"] else "FAIL ❌"
    L = [f"📊 <b>Growth backtest (India, point-in-time): {verdict}</b>",
         f"{len(rows)} company-dates · {len({r['date'] for r in rows})} dates · "
         f"{len({r['symbol'] for r in rows})} companies"]
    if cov:
        sp = [v["filled"] / v["screen_passed"] * 100 for v in cov.values() if v["screen_passed"]]
        if sp:
            L.append(f"Sample: {statistics.mean(sp):.0f}% of screen-passing stocks have filled history "
                     f"({min(sp):.0f}–{max(sp):.0f}% by date)")
    L += ["",
          f"<b>Out of sample</b> (trained on dates ≤ {e(wf['train_end'])}, tested after; {h}-yr forward; "
          f"each company once per year)",
          f"Alert group: n={s.get('n', 0)}"]
    if s.get("n"):
        L += [f"• avg return {_pct(vs['grp'])} vs universe average {_pct(vs['univ'])} (same dates)",
              f"• median vs universe {_pct(s['median_xu'])} · vs Nifty 500 {_pct(s['median_xi'])}",
              f"• beat rate {s['beat_u']:.0f}% (95% CI {s['ci'][0]:.0f}–{s['ci'][1]:.0f}%)"]
    L += [_stat_line("Current rules", wf["test_current_rules"]),
          _stat_line("Top 10% by score", wf["test_top_decile"]),
          _stat_line("Train period alert group", wf["train"]),
          "",
          f"<b>Components</b> ({h}-yr; IC = per-date rank correlation; Q5/Q1 = median vs universe, top/bottom fifth; "
          f"medians sit below the average because a few big winners lift it, so compare Q5 with Q1)"]
    for c in components(rows, h):
        if c["ic"] is None:
            L.append(f"• {c['cat']}: not enough data")
            continue
        L.append(f"• {c['cat']}: IC {c['ic']:+.3f}, Q5 {_pct(c['q5'])} / Q1 {_pct(c['q1'])} → {c['verdict']}")
    w = ", ".join(f"{k} {v:g}" for k, v in sorted(wf["weights"].items(), key=lambda t: -t[1]))
    thr_note = "" if wf["train"].get("n") else " (default: no threshold had enough picks in training)"
    L += extra or []
    L += ["", f"Trained weights: {e(w)}", f"Threshold: overall ≥ {wf['threshold']}{thr_note}", "",
          "Rule: PASS needs out-of-sample median vs universe &gt; 0 and the beat-rate CI above 50%."]
    if wf["passes"]:
        L.append("Alerts are still <b>OFF</b>. Reply /growth approve to switch them on with these weights and "
                 "threshold.")
    else:
        L.append("Alerts stay <b>OFF</b>. Nothing to approve.")
    return "\n".join(L)


def proposal(wf: dict, now: datetime) -> dict:
    ov: dict = {}
    if wf["passes"]:
        ov = {"categories": {c: {"weight": w} for c, w in wf["weights"].items()},
              "alert": {"overall_min": wf["threshold"], "enabled": True}}
    return {"proposed_at": now.isoformat(), "source": SOURCE, "passes": wf["passes"], "overrides": ov,
            "test_alert": wf["test_alert"]}


def run(cfg: dict, today: date, dry_run: bool, live_dir: Path | None, send: Callable[[str, str, bool], bool]) -> dict:
    if not store.load_prices("IN", pipeline.INDEX):
        raise RuntimeError(f"no index prices in {config.DATA_DIR}/prices/IN: copy the price history there first")
    dates = backtest.as_of_dates(cfg, "IN", today)
    partial = {r["symbol"] for r in pit_universe.load_pool()
               if pit_universe.is_partial(store.load_facts("IN", r["symbol"]))}
    dropped: list[dict] = []
    rows = backtest.run(cfg, "IN", today, pipeline.load_manual(), pit=True, drop=partial, dropped=dropped)
    if not rows:
        raise RuntimeError("the point-in-time backtest produced no rows")
    cov = pit_universe.coverage(dates)
    full = ba.report(rows, cfg, cov)       # all horizons, kept on disk; also adds universe excess to rows
    data_path("auto_backtest_report.txt").write_text(full, encoding="utf-8")
    wf = ba.walk_forward(rows, cfg)
    text = render(rows, wf, cov, cfg, survivorship(rows, wf, partial, dropped, cfg) if partial else None)
    now = now_ist()
    prop = proposal(wf, now)
    if dry_run:
        print(f"\n[DRY RUN] proposal (not written): {json.dumps(prop['overrides'])}")
    elif live_dir is not None:
        live_dir.mkdir(parents=True, exist_ok=True)
        (live_dir / "proposal.json").write_text(json.dumps(prop, indent=1), encoding="utf-8")
    if not send(text, "pit_backtest_report", dry_run):
        raise RuntimeError("Telegram send failed for the backtest report")
    if not dry_run:
        data_path(DONE_MARK).write_text(json.dumps({"sent_at": now.isoformat(), "passes": wf["passes"]}) + "\n",
                                        encoding="utf-8")
    return {"rows": len(rows), "passes": wf["passes"], "test_n": wf["test_alert"].get("n", 0)}
