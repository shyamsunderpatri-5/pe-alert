"""Long-Term Growth Scanner (India NSE + US NYSE/Nasdaq).

  python -m growth.growth_job --night                 # scheduled night run (deploy/run.sh growth)
  python -m growth.growth_job --night --dry-run       # same, but print messages instead of sending; no state change
  python -m growth.growth_job --dry-run --sample IN=20,US=20   # full pipeline on a sample
  python -m growth.growth_job --dry-run --symbols IN:KAYNES,US:CRWD
  python -m growth.growth_job --report KAYNES         # rule-by-rule report (stored result)
  python -m growth.growth_job --backtest [--market IN]  # point-in-time backtest -> PROPOSAL (never applied)
  python -m growth.growth_job --pit-auto --live-dir ~/data/growth   # after the fill: ONE backtest report (Telegram)
  python -m growth.growth_job --approve               # same as /growth approve
  python -m growth.growth_job --dry-run --sample IN=40 --history-quarters 40 --price-days-in 3100   # backtest prep
  python -m growth.growth_job --accuracy

Telegram (private chat, TELEGRAM_CHAT_ID) ONLY: the one-time first report, a company newly meeting the alert
condition, and "Growth job FAILED" (at most once a day). Everything else is recorded silently.
"""

from __future__ import annotations

import argparse
import json
import logging
import random
import re
import sys
import time
import traceback
from datetime import datetime, timedelta
from pathlib import Path

from . import backtest, commands, messages, pipeline, store, tracker
from .config import IST, data_path, load_config, now_ist, secret
from .fetch import FetchError, GrowthFetcher

logger = logging.getLogger("growth")
_ROOT = Path(__file__).resolve().parent.parent


# -- sending (private chat only) ----------------------------------------------------------------------------------------
def send(text: str, alert_id: str, dry_run: bool) -> bool:
    parts = messages.split(text)
    if dry_run:
        for p in parts:
            print(f"\n----- [DRY RUN] {alert_id} ({len(p)} chars) -----\n{p}\n")
        return True
    sys.path.insert(0, str(_ROOT / "GE"))
    import gold_alert as ga  # existing Telegram sender; default chat = TELEGRAM_CHAT_ID (private chat)

    ok = True
    for p in parts:
        sent = ga.send_telegram(p, parse_mode="HTML")
        if not sent:  # HTML rejected? deliver as plain text rather than lose the alert
            sent = ga.send_telegram(re.sub(r"<[^>]+>", "", p).replace("&lt;", "<").replace("&gt;", ">").replace("&amp;", "&"))
        ok &= sent
    store.append_jsonl("sent_log.jsonl", {"ts": now_ist().isoformat(), "id": alert_id, "ok": ok, "chars": len(text)})
    return ok


def share_buy(alert_id: str, text: str, dry_run: bool) -> None:
    """Buy alerts (🚀, compounders) also go to the shared channel, same format and disclaimer. Never the first
    report (top-10 lists) and never FAILED alerts: those stay in the private chat."""
    sys.path.insert(0, str(_ROOT / "GE"))
    import share  # noqa: PLC0415  (GE/share.py: shared channel registry + sender)

    if dry_run:
        state = "connected" if share.channel() else "NOT connected (would be skipped)"
        print(f"\n----- [DRY RUN -> shared channel, {state}] {alert_id} -----\n(same message as above)\n")
        return
    logger.info("alert %s shared channel posted=%s", alert_id, share.post_alert(alert_id, text))


def fail_alert(reason: str, dry_run: bool) -> None:
    now = now_ist()
    logger.error("Growth job FAILED: %s", reason)
    if dry_run:
        print(f"[DRY RUN] would send failure alert: {reason}")
        return
    if store.failure_alert_due(now.date()):
        if send(messages.failure(reason, now), f"failed:{now.date()}", False):
            store.mark_failure_alert(now.date())


# -- alerts ----------------------------------------------------------------------------------------------------------------
def process_alerts(results: list[dict], cfg: dict, initial_done: bool, dry_run: bool) -> list[str]:
    if not cfg["alert"].get("enabled", False):
        n = sum(1 for a in results if a["qualified"])
        logger.info("growth alerts are OFF (alert.enabled: false): %d companies meet the condition, nothing sent", n)
        return []
    now = now_ist()
    st = store.alert_state()
    comps = st.setdefault("companies", {})
    bt = store.load_json("backtest_summary.json", None)
    sent = []
    if not st.get("first_report_sent"):
        if not initial_done:
            logger.info("first full scan not complete yet: no messages (first report pending)")
            return sent
        q = [a for a in results if a["qualified"]]
        ins = sorted([a for a in q if a["market"] == "IN"], key=lambda a: -a["overall"])
        uss = sorted([a for a in q if a["market"] == "US"], key=lambda a: -a["overall"])
        if send(messages.first_report(ins, uss, bt, cfg, now), "first_report", dry_run):
            sent.append("first_report")
            if not dry_run:
                for a in q:
                    comps[a["key"]] = {"qualified": True, "alerted_at": now.isoformat(), "via": "first_report"}
                for a in ins[:10] + uss[:10]:
                    tracker.record(a, now.date(), "first_report")
                st["first_report_sent"] = now.isoformat()
    else:
        for a in results:
            prev = comps.get(a["key"], {})
            if a["qualified"] and not prev.get("qualified"):
                aid = f"alert:{a['key']}:{now.date()}"
                text = messages.alert(a, bt, cfg, now)
                if send(text, aid, dry_run):
                    sent.append(aid)
                    share_buy(aid, text, dry_run)
                    if not dry_run:
                        comps[a["key"]] = {"qualified": True, "alerted_at": now.isoformat(), "via": "alert",
                                           "n_alerts": prev.get("n_alerts", 0) + 1}
                        tracker.record(a, now.date(), "alert")
            elif not a["qualified"] and prev.get("qualified") and not dry_run:
                prev.update({"qualified": False, "dropped_at": now.date().isoformat(),
                             "dropped_because": a["not_qualified_because"][:3]})  # silent
    if not dry_run:
        store.save_alert_state(st)
    return sent


# -- night run ---------------------------------------------------------------------------------------------------------------
def _seconds_left_tonight(cfg: dict) -> float:
    now = now_ist()
    hh, mm = map(int, cfg["schedule"]["night_stop_ist"].split(":"))
    stop = now.replace(hour=hh, minute=mm, second=0, microsecond=0)
    lim = cfg["limits"]["night_seconds"]
    return min(lim, (stop - now).total_seconds()) if now < stop else lim


def _due(facts: dict | None, today, cfg: dict) -> bool:
    if cfg["limits"].get("force_refresh"):
        return True
    if not facts or facts.get("status") in ("new", "partial"):
        return True
    chk = facts.get("checked")
    if not chk:
        return True
    age = (today - datetime.fromisoformat(chk).date()).days
    if facts.get("status") in ("out_of_range", "excluded"):
        return age >= cfg["limits"]["out_of_range_recheck_days"]
    return age >= cfg["limits"]["recheck_days"]


def _parse_sample(s: str | None) -> dict:
    out = {}
    for part in (s or "").split(","):
        if "=" in part:
            k, v = part.split("=")
            out[k.strip().upper()] = int(v)
    return out


def night(cfg: dict, dry_run: bool, sample: dict | None = None, symbols: list[str] | None = None,
          seconds: float | None = None) -> dict:
    t0 = time.monotonic()
    now = now_ist()
    today = now.date()
    budget = pipeline.Budget(seconds or _seconds_left_tonight(cfg), cfg["limits"]["memory_soft_mb"])
    f = GrowthFetcher(cfg, data_path("cache", "x").parent)
    f.deadline = budget.end
    rep: dict = {"start": now.isoformat(), "dry_run": dry_run, "markets": {}, "problems": []}
    want = {m: [s.split(":", 1)[1] for s in symbols or [] if s.upper().startswith(m + ":")] for m in ("IN", "US")}
    markets = [m for m in ("IN", "US") if not (sample or symbols) or (sample or {}).get(m) or want.get(m)]
    manual = pipeline.load_manual()
    results: list[dict] = []
    initial = store.progress()
    surv = None

    # ---- India ------------------------------------------------------------------------------------------------------
    if "IN" in markets:
        r = rep["markets"]["IN"] = {}
        r["prices"] = pipeline.update_prices_in(f, cfg, today, budget)
        r["corp_actions"] = pipeline.update_corp_actions(f, cfg, today, budget)
        lists = pipeline.lists_in(f, cfg)
        surv = lists["surveillance"]
        if surv is None:
            rep.setdefault("warnings", []).append("NSE ASM/GSM lists unavailable: surveillance filter not applied today")
        comps = lists["companies"]
        if want["IN"]:
            comps = [c for c in comps if c["symbol"] in want["IN"]]
        elif sample and sample.get("IN"):
            pool = [c for c in comps if c["symbol"] in lists["sectors"] and pipeline.price_screen("IN", c["symbol"], cfg)["ok"]]
            random.Random(7).shuffle(pool)
            comps = pool[: sample["IN"] * 3]  # oversample: some fall outside the m-cap range
        queue, screened = [], {"illiquid/penny": 0, "no prices yet": 0}
        for c in comps:
            ps = pipeline.price_screen("IN", c["symbol"], cfg)
            if ps["ok"] is False:
                screened["illiquid/penny"] += 1
                continue
            if ps["ok"] is None:
                screened["no prices yet"] += 1
                continue
            if _due(store.load_facts("IN", c["symbol"]), today, cfg):
                queue.append(c)
        r.update({"listed_eq": len(lists["companies"]), "screened_out": screened, "queue": len(queue),
                  "bse_only": "not covered (BSE blocks automated access: HTTP 403)"})
        logger.info("IN: %d companies due for refresh (%s)", len(queue), screened)
        done = fails = 0
        in_range = 0
        for c in queue:
            if not budget.ok(reserve=420):
                break
            try:
                facts = pipeline.refresh_in(f, cfg, c, lists["sectors"].get(c["symbol"]), today, budget)
                done += 1
                in_range += facts.get("status") in ("full", "partial")
                if sample and sample.get("IN") and in_range >= sample["IN"]:
                    break
            except FetchError as exc:
                fails += 1
                logger.info("IN %s: %s", c["symbol"], exc)
            except Exception:  # one bad company never stops the scan
                fails += 1
                logger.exception("IN %s failed", c["symbol"])
        r.update({"refreshed": done, "refresh_failed": fails})
        if not (sample or symbols):
            remaining = [c for c in queue if (store.load_facts("IN", c["symbol"]) or {}).get("status") in (None, "new", "partial")]
            initial["initial_done_IN"] = initial.get("initial_done_IN") or not remaining

    # ---- US ----------------------------------------------------------------------------------------------------------
    if "US" in markets:
        r = rep["markets"]["US"] = {}
        if not secret("SEC_USER_AGENT"):
            rep["problems"].append("US skipped: SEC_USER_AGENT is not set in .env")
        else:
            tick = pipeline.lists_us(f, cfg)
            r["prices"] = pipeline.update_prices_us(f, cfg, today, {t["ticker"] for t in tick}, budget) \
                if secret("MASSIVE_API_KEY") else {"skipped": "MASSIVE_API_KEY not set"}
            if want["US"]:
                tick = [t for t in tick if t["ticker"] in want["US"]]
            elif sample and sample.get("US"):
                pool = [t for t in tick if pipeline.price_screen("US", t["ticker"], cfg)["ok"]]
                random.Random(7).shuffle(pool)
                tick = pool[: sample["US"] * 3]
            queue = [t for t in tick if pipeline.price_screen("US", t["ticker"], cfg)["ok"]
                     and _due(store.load_facts("US", t["ticker"]), today, cfg)]
            r.update({"listed": len(tick), "queue": len(queue)})
            done = fails = in_range = 0
            for t in queue:
                if not budget.ok(reserve=420):
                    break
                try:
                    facts = pipeline.refresh_us(f, cfg, t, today)
                    done += 1
                    in_range += facts.get("status") == "full"
                    if sample and sample.get("US") and in_range >= sample["US"]:
                        break
                except FetchError as exc:
                    fails += 1
                    logger.info("US %s: %s", t["ticker"], exc)
                except Exception:
                    fails += 1
                    logger.exception("US %s failed", t["ticker"])
            r.update({"refreshed": done, "refresh_failed": fails})
            if not (sample or symbols):
                left = [t for t in queue if (store.load_facts("US", t["ticker"]) or {}).get("status") in (None, "new")]
                initial["initial_done_US"] = initial.get("initial_done_US") or not left

    # ---- analysis, finalist enrichment, analysis again ------------------------------------------------------------------
    syms_for = {}
    for m in markets:
        if sample or symbols:
            syms_for[m] = [s for s in store.list_facts(m)
                           if (store.load_facts(m, s) or {}).get("checked") == today.isoformat()]
        else:
            syms_for[m] = None
    pdf_budget = [cfg["limits"]["pdf_per_night"]]
    for m in markets:
        if m == "US" and not secret("SEC_USER_AGENT"):
            continue
        skipped: set = set()
        res = pipeline.analyze_all(m, cfg, today, manual, surv if m == "IN" else None, syms_for[m], skipped)
        enriched = 0
        for a in res:
            g = a["categories"]["growth"]["score"]
            if not a.get("in_universe") or g is None or g < cfg["limits"]["finalist_growth_min"]:
                continue
            facts = store.load_facts(m, a["symbol"])
            last = facts.get("enriched")
            if last and (today - datetime.fromisoformat(last).date()).days < cfg["limits"]["enrich_days"]:
                continue
            if not budget.ok(reserve=240):
                break
            try:
                if m == "IN":
                    pipeline.enrich_in(f, cfg, facts, today, budget, pdf_budget)
                else:
                    pipeline.enrich_us(f, cfg, facts, today, budget)
                enriched += 1
            except Exception:
                logger.exception("enrich %s failed", a["key"])
        if enriched:
            res = pipeline.analyze_all(m, cfg, today, manual, surv if m == "IN" else None, syms_for[m], skipped)
        if skipped:
            rep["markets"].setdefault(m, {})["skipped: error"] = sorted(skipped)
        rep["markets"].setdefault(m, {}).update({"analysed": len(res), "in_universe": sum(1 for a in res if a.get("in_universe")),
                                                 "qualified": sum(1 for a in res if a["qualified"]), "enriched": enriched})
        results += res

    # ---- messages ---------------------------------------------------------------------------------------------------
    if sample or symbols:
        # dry-run sample: show what the alert / report would look like (nothing is marked as sent)
        q = [a for a in results if a["qualified"]]
        rep["sample_alerts"] = [a["key"] for a in q]
        bt = store.load_json("backtest_summary.json", None)
        for a in q:
            send(messages.alert(a, bt, cfg, now_ist()), f"alert:{a['key']}", True)
        ins = sorted([a for a in q if a["market"] == "IN"], key=lambda a: -a["overall"])
        uss = sorted([a for a in q if a["market"] == "US"], key=lambda a: -a["overall"])
        send(messages.first_report(ins, uss, bt, cfg, now_ist()), "first_report(preview)", True)
    else:
        initial_done = bool(initial.get("initial_done_IN")) and bool(initial.get("initial_done_US"))
        rep["sent"] = process_alerts(results, cfg, initial_done, dry_run)
        if not dry_run:
            store.save_progress(initial)

    rep.update({"seconds": round(time.monotonic() - t0), "peak_mb": round(pipeline.peak_mb(), 1),
                "stopped": budget.stopped, "requests": f.requests_made, "fetch_failures": len(f.failures),
                "failure_sample": f.failures[:5]})
    store.append_jsonl("runs.jsonl", rep)
    logger.info("run report: %s", json.dumps({k: v for k, v in rep.items() if k != "failure_sample"}, default=str))
    return rep


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--night", action="store_true")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--sample")
    ap.add_argument("--symbols")
    ap.add_argument("--seconds", type=float)
    ap.add_argument("--report")
    ap.add_argument("--backtest", action="store_true")
    ap.add_argument("--market")
    ap.add_argument("--approve", action="store_true")
    ap.add_argument("--accuracy", action="store_true")
    ap.add_argument("--history-quarters", type=int, help="deeper filing history (backtest preparation)")
    ap.add_argument("--price-days-in", type=int, help="deeper NSE price backfill (backtest preparation)")
    ap.add_argument("--price-days-us", type=int, help="US price backfill days (Massive: 5 calls/min)")
    ap.add_argument("--bt-start-in", type=int, help="first backtest year for India")
    ap.add_argument("--force-refresh", action="store_true", help="re-check every company's filing list now")
    ap.add_argument("--backfill-prev", action="store_true", help="one-off: add NSE previous close to stored days, then fetch the corporate-actions history (splits/bonuses)")
    ap.add_argument("--pit-pool", action="store_true", help="build the point-in-time backtest pool (India)")
    ap.add_argument("--pit-fill", action="store_true", help="fetch filing history for pool stocks (resumable)")
    ap.add_argument("--pit-backtest", action="store_true", help="India backtest on the point-in-time universe + analysis")
    ap.add_argument("--pit-auto", action="store_true",
                    help="the night after the fill is DONE: walk-forward backtest + ONE Telegram report (growth_pit.sh)")
    ap.add_argument("--live-dir", help="live growth data folder for proposal.json (applied only by /growth approve)")
    a = ap.parse_args(argv)
    for stream in (sys.stdout, sys.stderr):  # dry-run messages contain emoji (Windows consoles are not UTF-8)
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, ValueError):
            pass
    logging.basicConfig(level=logging.INFO, format="%(asctime)s  %(levelname)-7s  %(name)s  %(message)s")
    for noisy in ("urllib3", "requests", "pypdf"):
        logging.getLogger(noisy).setLevel(logging.WARNING)  # never log request details
    cfg = load_config()
    if a.history_quarters:
        cfg["limits"]["history_quarters"] = a.history_quarters
    if a.price_days_in:
        cfg["limits"]["price_backfill_days_in"] = a.price_days_in
    if a.price_days_us:
        cfg["limits"]["price_backfill_days_us"] = a.price_days_us
    if a.force_refresh:
        cfg["limits"]["force_refresh"] = True
    if a.bt_start_in:
        cfg["backtest"]["start_year_in"] = a.bt_start_in
    today = now_ist().date()
    if a.report:
        print("\n".join(commands.handle(f"/growth {a.report}", today)))
        return 0
    if a.approve:
        print("\n".join(commands.handle("/growth approve", today)))
        return 0
    if a.accuracy:
        print("\n".join(commands.handle("/growth accuracy", today)))
        return 0
    if a.backfill_prev:
        f = GrowthFetcher(cfg, data_path("cache", "x").parent)
        print(pipeline.backfill_prev_close(f, cfg, pipeline.Budget(a.seconds or 7200, 10000)))
        print(pipeline.update_corp_actions(f, cfg, now_ist().date(), pipeline.Budget(1800, 10000)))
        return 0
    if a.pit_pool or a.pit_fill or a.pit_backtest:
        from . import bt_analysis, pit_universe
        dates = backtest.as_of_dates(cfg, "IN", today)
        if a.pit_pool:
            pool = pit_universe.build_pool(cfg, dates)
            print(f"pool: {len(pool)} stocks passed the price + liquidity screen on at least one of {len(dates)} dates")
        if a.pit_fill:
            f = GrowthFetcher(cfg, data_path("cache", "x").parent)
            budget = pipeline.Budget(a.seconds or 7200, cfg["limits"]["memory_soft_mb"])
            f.deadline = budget.end
            lists = pipeline.lists_in(f, cfg)
            comps = {c["symbol"]: c for c in lists["companies"]}
            print(pit_universe.fill(f, cfg, today, budget, comps, lists["sectors"]))
        if a.pit_backtest:
            rows = backtest.run(cfg, "IN", today, pipeline.load_manual(), pit=True)
            print(bt_analysis.report(rows, cfg, pit_universe.coverage(dates)))
        print(f"peak memory: {pipeline.peak_mb():.0f} MB")
        return 0
    if a.pit_auto:
        from . import auto_backtest
        ok, why = auto_backtest.due(today)
        if not ok and not a.dry_run:
            print(f"backtest report not due: {why}")
            return 0
        try:
            print(auto_backtest.run(cfg, today, a.dry_run, Path(a.live_dir) if a.live_dir else None, send))
        except Exception as exc:
            traceback.print_exc()
            fail_alert(f"backtest report: {type(exc).__name__}: {exc}", a.dry_run)
            return 1
        print(f"peak memory: {pipeline.peak_mb():.0f} MB")
        return 0
    if a.backtest:
        manual = pipeline.load_manual()
        sums, props = {}, {}
        for m in ([a.market.upper()] if a.market else ["IN", "US"]):
            rows = backtest.run(cfg, m, today, manual)
            sums[m] = backtest.summarize(rows, cfg, m)
            props[m] = backtest.propose(rows, cfg, m)
        prop = backtest.build_proposal(sums, props, cfg)
        print(backtest.render(sums, prop, cfg))
        print(f"peak memory: {pipeline.peak_mb():.0f} MB")
        return 0
    try:
        rep = night(cfg, a.dry_run, _parse_sample(a.sample) or None,
                    [s.strip() for s in a.symbols.split(",")] if a.symbols else None, a.seconds)
    except Exception as exc:
        traceback.print_exc()
        fail_alert(f"{type(exc).__name__}: {exc}", a.dry_run)
        return 1
    if rep["problems"] and not (a.sample or a.symbols):
        fail_alert("; ".join(rep["problems"]), a.dry_run)
    return 0


if __name__ == "__main__":
    sys.exit(main())
