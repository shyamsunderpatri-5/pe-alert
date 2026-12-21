"""IPO alerts: run from cron every 15 minutes on weekdays; decides which alerts are due, never sends one twice.

  python -m ipo.ipo_alert                 # scheduled run (sends what is due now)
  python -m ipo.ipo_alert --dry-run       # same, but print instead of sending (and don't mark as sent)
  python -m ipo.ipo_alert --preview       # print the final-verdict + new-IPO message for every tracked IPO now
  python -m ipo.ipo_alert --report NAME   # full rule-by-rule report for one IPO
  python -m ipo.ipo_alert --calibrate     # rebuild backtest + write a PROPOSED calibration (never applied)
  python -m ipo.ipo_alert --approve-calibration
  python -m ipo.ipo_alert --weekly        # weekly accuracy summary now
"""

from __future__ import annotations

import argparse
import gc
import json
import logging
import re
import sys
from datetime import date, datetime, time, timedelta
from pathlib import Path

from . import backtest, collect, messages, scoring
from . import state as st
from .config import DATA_DIR, IST, data_path, load_config, now_ist
from .fetch import Fetcher
from .models import IPO, norm_name

logger = logging.getLogger("ipo")
_ROOT = Path(__file__).resolve().parent.parent


# -- sending -----------------------------------------------------------------
def send(text: str, alert_id: str | None, dry_run: bool) -> bool:
    parts = messages.split(text)
    if dry_run:
        for p in parts:
            print(f"\n----- [DRY RUN] {alert_id or ''} -----\n{p}\n")
        return True
    sys.path.insert(0, str(_ROOT / "GE"))
    import gold_alert as ga  # existing Telegram sender (private chat: TELEGRAM_CHAT_ID)

    ok = True
    for p in parts:
        sent = ga.send_telegram(p, parse_mode="HTML")
        if not sent:  # HTML rejected? deliver as plain text rather than lose the alert
            sent = ga.send_telegram(re.sub(r"<[^>]+>", "", p).replace("&lt;", "<").replace("&gt;", ">").replace("&amp;", "&"))
        ok &= sent
    with open(data_path("alerts_log.jsonl"), "a", encoding="utf-8") as fh:
        fh.write(json.dumps({"ts": now_ist().isoformat(), "id": alert_id, "ok": ok, "chars": len(text)}) + "\n")
    logger.info("Alert %s sent=%s", alert_id, ok)
    return ok


def emit(alert_id: str, text: str, dry_run: bool, shared: bool = False) -> None:
    """Private chat first; buy alerts (shared=True) also go to the shared channel. Errors never do."""
    if not dry_run and st.already_sent(alert_id):
        return
    if send(text, alert_id, dry_run):
        if not dry_run:
            st.mark_sent(alert_id)
        if shared:
            share_buy(alert_id, text, dry_run)


def share_buy(alert_id: str, text: str, dry_run: bool) -> None:
    """Same buy alert, same format (incl. the disclaimer), to the shared channel the owner connected (if any)."""
    sys.path.insert(0, str(_ROOT / "GE"))
    import share  # noqa: PLC0415  (GE/share.py: shared channel registry + sender)

    if dry_run:
        state = "connected" if share.channel() else "NOT connected (would be skipped)"
        print(f"\n----- [DRY RUN -> shared channel, {state}] {alert_id} -----\n(same message as above)\n")
        return
    ok = share.post_alert(alert_id, text)
    logger.info("Alert %s shared channel posted=%s", alert_id, ok)


# -- timing ------------------------------------------------------------------
def _t(s: str) -> time:
    h, m = s.split(":")
    return time(int(h), int(m))


def in_window(now: datetime, start: str, minutes: int, end: str | None = None) -> bool:
    t0 = datetime.combine(now.date(), _t(start), IST)
    t1 = datetime.combine(now.date(), _t(end), IST) if end else t0 + timedelta(minutes=minutes)
    return t0 <= now < t1


def due_alerts(ipo: IPO, now: datetime, cfg: dict, f: Fetcher) -> list[str]:
    s, w = cfg["schedule"], cfg["schedule"]["window_minutes"]
    today, out = now.date(), []
    if ipo.open_date and ipo.close_date:
        prev = collect.prev_trading_day(f, cfg, ipo.open_date)
        cutoff = _t(cfg["sebi"]["upi_cutoff"])
        bidding_open = ipo.open_date <= today <= ipo.close_date and not (today == ipo.close_date and now.time() >= cutoff)
        if (today == prev and in_window(now, s["new_ipo"], w)) or \
                (bidding_open and now.time() >= _t(s["new_ipo_fallback"])):
            out.append("new_ipo")
        # First seen only after bidding closed: one short "closed" summary instead (until listing), never "New IPO"
        closed = today > ipo.close_date or (today == ipo.close_date and now.time() >= cutoff)
        seen = any(st.already_sent(f"{ipo.key}:{k}") for k in ("new_ipo", "final_verdict", "last_call"))
        if closed and not seen and (not ipo.listing_date or today < ipo.listing_date) \
                and now.time() >= _t(s["new_ipo_fallback"]):
            out.append("closed_summary")
        if ipo.open_date <= today < ipo.close_date and in_window(now, s["bidding_update"], w):
            out.append(f"bidding_update:{today}")
        if today == ipo.close_date and in_window(now, s["final_verdict"], w, end=s["last_call"]):
            out.append("final_verdict")
        if today == ipo.close_date and in_window(now, s["last_call"], w, end=cfg["sebi"]["upi_cutoff"]):
            out.append("last_call")
    if ipo.allotment_date and today == ipo.allotment_date and in_window(now, s["allotment"], w):
        out.append("allotment")
    if ipo.listing_date and today == ipo.listing_date and in_window(now, s["listing_preopen"], 60):
        out.append("listing_preopen")
    return out


def day_number(ipo: IPO, today: date, f: Fetcher, cfg: dict) -> int | None:
    if not ipo.open_date:
        return None
    n, d = 0, ipo.open_date
    while d <= today:
        if collect.is_trading_day(f, cfg, d):
            n += 1
        d += timedelta(days=1)
    return n or None


# -- one IPO -----------------------------------------------------------------
def analyse(ipo: IPO, f: Fetcher, cfg: dict, ctx: dict, now: datetime, idx: tuple, with_rhp: bool) -> dict:
    today = now.date()
    collect.enrich(ipo, f, cfg, today, idx[0], idx[1], with_rhp, idx[2])
    final = bool(ipo.close_date and (today > ipo.close_date or (today == ipo.close_date and now.time() >= time(14, 0))))
    a = scoring.analyze(ipo, ctx, cfg, backtest.brlm_stats(), today, final, now)
    st.save_analysis(ipo.key, a)
    return a


def _indexes(f: Fetcher, cfg: dict) -> tuple[dict, dict, dict]:
    from .sources import chittorgarh, ipocentral, ipowatch
    cg = collect._try(None, "chittorgarh_index", chittorgarh.ipo_index, f, cfg, cfg.get("include_sme", False)) or {}
    ic = collect._try(None, "ipocentral_index", ipocentral.index, f, cfg) or {}
    iw = collect._try(None, "ipowatch_live", ipowatch.live, f, cfg) or {}
    return cg, ic, iw


def log_verdict_gmp(a: dict) -> None:
    """Record the GMP the 2:30 PM verdict used, for every IPO, so calibration can measure verdict-time GMP."""
    p, ipo = a["prediction"], a["ipo"]
    g = p.get("gmp") or {}
    st.log_verdict_gmp({"ts": a.get("ts"), "name": ipo["name"], "symbol": ipo.get("symbol"),
                        "issue_price": ipo.get("price_high"), "gmp": g.get("value"), "pct": g.get("pct"),
                        "method": p.get("gmp_source"), "sources": g.get("sources"),
                        "subscription": ipo.get("subscription"), "listing_date": ipo.get("listing_date")})


def store_prediction(a: dict) -> None:
    p, ipo = a["prediction"], a["ipo"]
    if p.get("base") is None and a["verdict"] != scoring.QIB_ONLY:  # QIB-only is tracked without a price
        return
    st.save_prediction(IPO.from_json(ipo).key, {
        "name": ipo["name"], "symbol": ipo.get("symbol"), "issue_price": ipo["price_high"],
        "listing_date": ipo.get("listing_date"), "low": p.get("low"), "base": p.get("base"), "high": p.get("high"),
        "p_above": p.get("p_above"), "verdict": a["verdict"], "listing_score": a["listing_score"],
        "quality_score": a["quality_score"], "confidence": a["confidence"]})


def check_results(f: Fetcher, cfg: dict, ctx: dict, now: datetime, dry_run: bool) -> None:
    """Listing-day result vs prediction, from the investorgain tracker (retried until the close price is in).
    Recorded for /ipo accuracy; no message."""
    s = cfg["schedule"]
    if now.time() < _t(s["listing_result"]):
        return
    rows = ctx.get("tracker_rows") or []
    for key, p in st.predictions().items():
        if p.get("actual") or not p.get("listing_date"):
            continue
        ld = date.fromisoformat(p["listing_date"])
        if ld > now.date() or (now.date() - ld).days > 5:
            continue
        hit = next((r for r in rows if (p.get("symbol") and r.get("symbol") == p["symbol"])
                    or norm_name(r["name"]) == norm_name(p["name"])), None)
        if not hit or not hit.get("listing_open"):
            continue
        if not hit.get("listing_close") and now.date() == ld and now.time() < time(23, 0):
            continue  # close not published yet: try the next run
        actual = {"date": ld.isoformat(), "open": hit["listing_open"], "close": hit.get("listing_close")}
        if not dry_run:
            st.record_actual(key, actual)   # accuracy only — no message
        logger.info("listing result recorded for %s: open %s", p["name"], actual["open"])


URGENT = ("final_verdict", "last_call")
# The ONLY IPO messages: 🟢 STRONG APPLY, 🟢 APPLY or 🟢 APPLY (QIB-only, when no GMP exists) on the final bidding day (private chat + shared channel)
SEND_VERDICTS = {"STRONG APPLY": "strong_apply", "APPLY": "apply", scoring.QIB_ONLY: "apply_qib"}
BROKER_NOTE = "Apply now — most brokers close bids ~4:45 PM"


def handle_due(ipo: IPO, a: dict, kind: str, d: str, now: datetime, dry_run: bool, cfg: dict | None = None) -> None:
    """Telegram only for 🟢 STRONG APPLY or 🟢 APPLY at the 2:30 PM verdict, or at the 4:15 PM last call if it only
    reached that verdict then (APPLY at 2:30 PM that becomes STRONG at 4:15 PM sends the upgrade; never a downgrade).
    Everything else (new IPO, updates, closed, allotment, listing day, AVOID...) is recorded silently: predictions and
    the 2:30 PM QIB + GMP are still stored for accuracy and calibration."""
    v = a["verdict"]
    buy = v in SEND_VERDICTS
    if buy and v != scoring.QIB_ONLY:  # backtest of this verdict bucket, with a 95% CI, shown in the alert
        a = dict(a, verdict_backtest=backtest.stats_for(v, cfg or load_config(), now.date()))
    sub = a.get("sub_note") or now.strftime("%H:%M")
    if kind == "final_verdict":
        if not dry_run:
            store_prediction(a)
            log_verdict_gmp(a)   # 2:30 PM QIB (subscription) + GMP: the backtest prefers these
        if buy:
            emit(f"{ipo.key}:{SEND_VERDICTS[v]}", messages.final_verdict(a, f"FINAL DAY — subscription as of {sub}"),
                 dry_run, shared=True)
    elif kind == "last_call":
        if not dry_run:
            store_prediction(a)  # latest numbers replace the 2:30 PM prediction
        already = [x for x in SEND_VERDICTS.values() if not dry_run and st.already_sent(f"{ipo.key}:{x}")]
        upgrade = v == "STRONG APPLY" and "strong_apply" not in already
        if buy and (not already or upgrade):
            title = (f"{'Upgraded to' if already else 'Became'} {v} at the last call — bidding closes 5 PM "
                     f"(subscription as of {sub})")
            if v == scoring.QIB_ONLY:
                title += f"\n{BROKER_NOTE}"
            emit(f"{ipo.key}:{SEND_VERDICTS[v]}", messages.final_verdict(a, title), dry_run, shared=True)
    elif kind == "listing_preopen" and not dry_run:
        store_prediction(a)      # freshest GMP before listing (accuracy tracking)
    if not buy or kind not in URGENT:
        logger.info("%s %s: %s — no message (only %s on the final day is sent)", ipo.name, d, v,
                    " / ".join(SEND_VERDICTS))
    if not dry_run:
        st.mark_sent(f"{ipo.key}:{d}")   # handled: not evaluated again


def urgent_slot(now: datetime, cfg: dict) -> datetime | None:
    """If now is inside a time-critical alert slot (2:30 PM verdict, 4:15 PM last call), return that slot's start."""
    s, grace = cfg["schedule"], cfg["limits"]["urgent_send_within_minutes"]
    for k in URGENT:
        h, m = map(int, s[k].split(":"))
        start = now.replace(hour=h, minute=m, second=0, microsecond=0)
        if start <= now < start + timedelta(minutes=grace):
            return start
    return None


def set_time_limit(f: Fetcher, now: datetime, cfg: dict) -> bool:
    """Hard limit for this run's downloads. Returns True for a time-critical run."""
    lim = cfg["limits"]
    budget = lim["run_seconds"]
    slot = urgent_slot(now, cfg)
    if slot:
        send_by = slot + timedelta(minutes=lim["urgent_send_within_minutes"])
        budget = min(budget, (send_by - now).total_seconds() - lim["urgent_reserve_seconds"])
        f.stale_ok = {"nse_static", "nse_history", "chittorgarh_static", "rhp"}  # only live demand + GMP are refetched
    f.deadline = _mono() + max(30.0, budget)
    return bool(slot)


def _mono() -> float:
    import time as _time
    return _time.monotonic()


def run(cfg: dict, now: datetime, dry_run: bool, force_weekly: bool = False) -> None:
    f = Fetcher(cfg, DATA_DIR / "cache")
    urgent = set_time_limit(f, now, cfg)
    today = now.date()
    if not collect.is_trading_day(f, cfg, today):
        logger.info("%s is not an NSE trading day — no IPO alerts.", today)
        return
    ctx = collect.market_context(f, cfg, today)
    ipos = collect.discover(f, cfg, today)
    idx = None
    stored = st.load_analyses()
    refresh = timedelta(minutes=cfg["schedule"].get("refresh_minutes", 60))
    work = []
    for ipo in ipos:
        due = [d for d in due_alerts(ipo, now, cfg, f) if dry_run or not st.already_sent(f"{ipo.key}:{d}")]
        last = stored.get(ipo.key, {}).get("ts")
        stale = not last or now - datetime.fromisoformat(last) >= refresh
        if due or (stale and not urgent):  # a 2:30/4:15 PM run spends its time only on the alerts that are due
            work.append((not any(d in URGENT for d in due), ipo, due))
    work.sort(key=lambda w: w[0])  # time-critical alerts first
    for _, ipo, due in work:
        if not due and (f.time_left() or 1) <= 0:
            logger.info("time limit reached: %s refresh postponed", ipo.name)
            continue
        idx = idx or _indexes(f, cfg)
        a = analyse(ipo, f, cfg, ctx, now, idx, with_rhp=False)  # also keeps /ipo list and /ipo <name> fresh
        for d in due:
            handle_due(ipo, a, d.split(":")[0], d, now, dry_run, cfg)
    if not urgent:
        check_results(f, cfg, ctx, now, dry_run)   # records listing results for accuracy (no message)
    if f.failures:
        logger.warning("Fetch failures this run: %s", json.dumps(f.failures)[:2000])


def night(cfg: dict, now: datetime) -> None:
    """Slow work, run after midnight when no other job runs: parse the RHP of every IPO not parsed yet (it is
    done once per IPO) and build the monthly calibration proposal. Sends no Telegram messages."""
    f = Fetcher(cfg, DATA_DIR / "cache")
    f.deadline = _mono() + cfg["limits"]["night_seconds"]
    today = now.date()
    ipos = [i for i in collect.discover(f, cfg, today) if i.status(today) in ("upcoming", "open", "closed")]
    todo = [i for i in ipos if not data_path("rhp_extract", f"{i.key}.json").is_file()]
    logger.info("night: %d IPOs, %d RHPs to parse", len(ipos), len(todo))
    if todo:
        idx = _indexes(f, cfg)
        ctx = collect.market_context(f, cfg, today)
        for ipo in todo:
            analyse(ipo, f, cfg, ctx, now, idx, with_rhp=True)
            gc.collect()
    first = today.replace(day=cfg["schedule"]["calibration_day"])
    prop = data_path("calibration", "proposed_calibration.json")
    built = json.loads(prop.read_text(encoding="utf-8"))["date"][:7] if prop.is_file() else ""
    if today >= first and built != f"{today:%Y-%m}":
        calibrate(f, cfg, today)
    vs = backtest.refresh_verdict_stats(cfg, today)   # STRONG APPLY / APPLY buckets + 95% CI for the alerts
    if vs:
        logger.info("verdict backtest: STRONG APPLY n=%s, APPLY n=%s", vs["STRONG APPLY"].get("n"), vs["APPLY"].get("n"))
    if f.failures:
        logger.warning("Fetch failures this run: %s", json.dumps(f.failures)[:2000])


def weekly(f: Fetcher, cfg: dict, now: datetime, dry_run: bool, force: bool, ipos: list[IPO]) -> None:
    today = now.date()
    nxt = today + timedelta(days=1)
    while not collect.is_trading_day(f, cfg, nxt):
        nxt += timedelta(days=1)
    last_of_week = nxt.isocalendar()[1] != today.isocalendar()[1]
    if not force and not (last_of_week and in_window(now, cfg["schedule"]["weekly_summary"], cfg["schedule"]["window_minutes"])):
        return
    upcoming = [i.name for i in ipos if i.status(today) in ("upcoming", "open")]
    text = messages.weekly_summary(st.accuracy(st.week_start(today)), st.accuracy(), upcoming,
                                   asof=now.strftime("%d %b %H:%M IST"))
    emit(f"weekly:{st.week_start(today)}", text, dry_run)


def monthly_calibration(f: Fetcher, cfg: dict, now: datetime, dry_run: bool) -> None:
    """Sends the proposal the night job built (the backtest is never run during the day)."""
    today = now.date()
    first = today.replace(day=cfg["schedule"]["calibration_day"])
    while not collect.is_trading_day(f, cfg, first):
        first += timedelta(days=1)
    aid = f"calibration:{today:%Y-%m}"
    if today != first or not in_window(now, cfg["schedule"]["calibration_time"], cfg["schedule"]["window_minutes"]):
        return
    if not dry_run and st.already_sent(aid):
        return
    prop = data_path("calibration", "proposed_calibration.json")
    cal = json.loads(prop.read_text(encoding="utf-8")) if prop.is_file() else None
    if not cal or cal["date"][:7] != f"{today:%Y-%m}":
        logger.warning("calibration proposal for %s not built yet (night job); will retry", f"{today:%Y-%m}")
        return
    emit(aid, calibration_message(cal), dry_run)


def calibrate(f: Fetcher, cfg: dict, today: date) -> dict:
    rows = backtest.build_dataset(f, cfg, today)
    return backtest.calibrate(rows, cfg, today)


def calibration_message(cal: dict) -> str:
    o = cal.get("overall") or {}
    h = cal.get("haircut")
    lines = [f"<b>🧪 IPO calibration proposal — {cal['date']}</b>",
             f"{cal['n']} mainboard IPOs: {o.get('hit_rate', 'N/A')}% listed above issue, avg {o.get('avg_gain', 'N/A')}%, worst {o.get('worst', 'N/A')}%",
             f"GMP haircut: {h['base'] * 100:.0f}% (n={h['n']})" if h else "GMP haircut: not enough data, default kept",
             "Proposed listing weights: " + messages.e(", ".join(f"{k} {cal['current_weights']['listing'][k]}→{v}"
                                                        for k, v in cal["weights"]["listing"].items()
                                                        if v != cal["current_weights"]["listing"].get(k)) or "no change"),
             "Nothing is applied until you send /ipo approve.", f"🕒 Data as of {cal['date']} (backtest run)",
             messages.DISCLAIMER]
    return "\n".join(lines)


# -- CLI ---------------------------------------------------------------------
def preview(cfg: dict, now: datetime, name: str | None = None, full: bool = False) -> None:
    f = Fetcher(cfg, DATA_DIR / "cache")
    today = now.date()
    ctx = collect.market_context(f, cfg, today)
    ipos = collect.discover(f, cfg, today)
    if name:
        ipos = [i for i in ipos if norm_name(name) in norm_name(i.name)]
    idx = _indexes(f, cfg)
    for ipo in ipos:
        a = analyse(ipo, f, cfg, ctx, now, idx, with_rhp=True)
        if full:
            text = messages.full_report(a)
        elif a["stage"] == "upcoming":
            text = messages.new_ipo(a)
        else:
            text = messages.final_verdict(a, f"Preview — {a['stage']}, subscription as of {a.get('sub_note') or 'N/A'}")
        send(text, f"preview:{ipo.key}", dry_run=True)
    print("\n===== Data source failures this run =====")
    if not f.failures:
        print("none")
    for x in f.failures:
        print(f"- [{x['source']}] {x['url']}: {x['error']}")


def guarded(job, name: str, now: datetime, dry_run: bool) -> None:
    """Run a job; if it crashes, send ONE "job failed" message per day (so you know the bot broke), then re-raise."""
    try:
        job()
    except Exception as exc:
        logger.exception("%s failed", name)
        aid = f"job_failed:{name}:{now.date()}"
        if dry_run or not st.already_sent(aid):
            emit(aid, f"🔴 {messages.e(name)} FAILED ({type(exc).__name__}): {messages.e(str(exc)[:300])}\n"
                      "IPO alerts may be missing until it is fixed. Server log: logs/ipo.log", dry_run)
        raise


def main(argv=None) -> None:
    ap = argparse.ArgumentParser(description="IPO analysis alerts")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--preview", action="store_true")
    ap.add_argument("--report")
    ap.add_argument("--calibrate", action="store_true")
    ap.add_argument("--approve-calibration", action="store_true")
    ap.add_argument("--use-proposed", action="store_true", help="preview only: use the proposed (unapproved) calibration")
    ap.add_argument("--weekly", action="store_true")
    ap.add_argument("--night", action="store_true", help="night job: parse new RHPs, build the monthly calibration")
    ap.add_argument("--now", help="pretend it is this IST time, e.g. 2026-12-14T14:35 (dry runs/tests)")
    args = ap.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s  %(levelname)-8s  %(name)s  %(message)s")
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    cfg = load_config()
    if args.use_proposed:
        if not (args.preview or args.report or args.dry_run):
            ap.error("--use-proposed is for --preview / --report / --dry-run only")
        p = data_path("calibration", "proposed_calibration.json")
        cal = json.loads(p.read_text(encoding="utf-8"))
        cfg["_calibration"] = cal
        cfg["weights"]["listing"].update(cal["weights"]["listing"])
    now = datetime.fromisoformat(args.now).replace(tzinfo=IST) if args.now else now_ist()

    if args.approve_calibration:
        cal = backtest.approve()
        print(f"Approved calibration of {cal['date']} (n={cal['n']}). It is used from the next run.")
    elif args.night:
        guarded(lambda: night(cfg, now), "IPO night job", now, False)
    elif args.calibrate:
        cal = calibrate(Fetcher(cfg, DATA_DIR / "cache"), cfg, now.date())
        print(backtest.render_report(cal, cfg))
        print(f"\nProposal saved: {data_path('calibration', 'proposed_calibration.json')} (NOT applied)")
    elif args.report:
        preview(cfg, now, args.report, full=True)
    elif args.preview:
        preview(cfg, now)
    else:
        guarded(lambda: run(cfg, now, args.dry_run, force_weekly=args.weekly), "IPO job", now, args.dry_run)


if __name__ == "__main__":
    main()
