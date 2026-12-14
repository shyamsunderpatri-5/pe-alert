"""
PE Alert — monthly orchestration script.

This is the entry point invoked by GitHub Actions (or locally for testing).
It loads config, fetches PE data, evaluates against the baseline, and sends
notifications through the configured channels.
"""

import argparse
from datetime import date
import io
import logging
import sys
import traceback
from pathlib import Path

# Force UTF-8 on Windows
if sys.platform == "win32":
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

import yaml

from data_source import fetch_pe_history
from evaluator import evaluate
from notifiers import REGISTRY
import zones
from evaluator import today_ist
from state_manager import load_state, save_state
import pool as pe_pool

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "GE"))
import share  # noqa: E402  (market-only copy for the shared channel)

try:
    from dotenv import load_dotenv

    _ENV_PATH = Path(__file__).resolve().parent.parent / ".env"
    if _ENV_PATH.is_file():
        load_dotenv(_ENV_PATH)
except ImportError:
    pass

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s  %(levelname)-8s  %(name)s  %(message)s",
)
logger = logging.getLogger(__name__)

# Resolve config relative to the repo root (one level up from src/)
_REPO_ROOT = Path(__file__).resolve().parent.parent
_CONFIG_PATH = _REPO_ROOT / "config.yaml"


def _zone_header(event: str, st: dict) -> str:
    step, prev = st.get("zone_alert_step"), st.get("zone_alert_prev_step")
    since = st.get("zone_since", "")
    return {
        "enter": "🟢 *PE ENTERED THE BUY ZONE*",
        "stronger": f"🟢🟢 *PE MOVED TO A DEEPER BUY LEVEL* ({prev:g}% → {step:g}% below median)" if prev
                    else "🟢🟢 *PE MOVED TO A DEEPER BUY LEVEL*",
        "new_month": "🗓 *NEW MONTH — PE STILL IN THE BUY ZONE*",
        "reminder": f"⏰ *REMINDER: PE STILL IN THE BUY ZONE* (since {since})",
        "forced": "🟢 *PE BUY ALERT (sent with --force)*",
    }[event]


def _next_step_line(r) -> str:
    """Where the next 'deeper level' alert fires, from the ladder."""
    d = r.exact_discount()
    deeper = sorted(f for f, _ in pe_pool.LADDER if f > d + 1e-9)
    if not deeper:
        return "• *Next alert:* PE is at the deepest level (15%+); a reminder in 7 days / next month while in the zone."
    f = deeper[0]
    pe_at = pe_pool.max_pe_at_or_below(r.exact_baseline(), f)
    return (f"• *Next alert:* if PE reaches {pe_at} or lower ({f:g}% below median → invest "
            f"{pe_pool.invest_percent(f)}%), or a reminder in 7 days / next month while still in the zone.")


def _exit_message(r, margin_pct: float) -> str:
    d = r.discount_pct
    where = f"only {d}% below" if d >= 0 else f"{abs(d)}% above"
    zone_pe = pe_pool.max_pe_at_or_below(r.exact_baseline(), margin_pct)
    return (f"⚪ *PE buy zone ended* ({r.as_of}) — {r.index_name} PE {r.current_pe} is {where} its "
            f"{r.window_years}Y median {r.baseline_pe} (zone: PE ≤ {zone_pe}). No buy; your PE money carries forward.")


def _build_message(r, is_action_alert: bool = True, allocation_note: str | None = None,
                   monthly_amount: int = 10000,
                   fund_name: str = "Parag Parikh Flexi Cap Fund - Direct Growth",
                   header: str | None = None) -> str:
    """Format a PE buy alert. It gives a % of the PE money you still have (no balance tracking)."""
    rupee = pe_pool.inr
    pct = pe_pool.invest_percent(r.exact_discount()) if r.triggered else 0
    if r.triggered and is_action_alert:
        header = header or "🟢 *PE BUY ALERT (DIP DETECTED)*"
        decision_line = f"✅ *Decision: INVEST {pct}% of your remaining PE money* (order before 2:00 PM IST next trading day)"
    else:
        header = header or "📊 *MARKET PE STATUS*"
        decision_line = "❌ *Decision: DO NOT INVEST TODAY* — market is not in value zone"

    direction = "below" if r.discount_pct >= 0 else "above"
    msg_lines = [
        f"{header} ({r.as_of})",
        decision_line,
        "",
        f"• *Index:* {r.index_name}",
        f"• *Current PE:* {r.current_pe}",
        f"• *{r.window_years}Y Baseline Median:* {r.baseline_pe}",
        f"• *Valuation Status:* {abs(r.discount_pct)}% {direction} median",
        f"• *Valuation Tier:* `{r.valuation_tier}`",
        "",
        f"🎯 *WHAT TO DO ({fund_name}):*",
    ]
    if r.triggered and is_action_alert:
        ex = [m for m in (monthly_amount, 2 * monthly_amount, 3 * monthly_amount) if m]
        examples = " · ".join(f"₹{rupee(m)} → ₹{rupee(m * pct // 100)}" for m in ex)
        msg_lines += [
            f"• 🟢 *INVEST NOW: {pct}% of the PE money you still have* — lump sum (one-time), not SIP",
            f"• *Examples* (money you have → invest): {examples}",
            f"• *Why {pct}%:* PE is {r.discount_pct}% below median. Deeper dip = bigger share: {pe_pool.ladder_text()}",
            _next_step_line(r),
        ]
    else:
        msg_lines.append(f"• *Guidance:* {r.action_guidance}")
    if allocation_note:
        msg_lines.append(f"• *Note:* {allocation_note}")
    if getattr(r, "history_5d", None):
        msg_lines.append("")
        msg_lines.append("📈 *Last 5 Trading Days PE Trend:*")
        for d, pe in r.history_5d:
            marker = " (Latest)" if d == r.as_of else ""
            msg_lines.append(f"  • {d}:  `{pe:.2f}`{marker}")
    if r.triggered and is_action_alert:
        msg_lines.extend([
            "",
            "📌 *Execution Notes:*",
            f"1. Buy {fund_name} as a ONE-TIME (lump sum) order — not SIP — on the NEXT TRADING DAY before 2:00 PM IST "
            "(Coin/Groww/MFCentral). Money must reach the fund by 3:00 PM for that day's NAV.",
            "2. PPFAS Horizon: Exit load applies for 2 years (2% in Year 1, 1% in Year 2). Deploy capital for 5+ years only.",
        ])
    return "\n".join(msg_lines)


def main() -> None:
    parser = argparse.ArgumentParser(description="PE Alert Orchestration Runner")
    parser.add_argument("--force", action="store_true", help="Bypass cooldown and force sending alert")
    cli_args, _ = parser.parse_known_args()

    logger.info("Loading config from %s", _CONFIG_PATH)
    cfg = yaml.safe_load(_CONFIG_PATH.read_text())

    # Instantiate configured channels
    channel_names = cfg["notify"]["channels"]
    channels = []
    for name in channel_names:
        cls = REGISTRY.get(name)
        if cls is None:
            logger.warning("Unknown channel %r — skipping.", name)
            continue
        channels.append((name, cls()))

    if not channels:
        logger.error("No valid notification channels configured. Exiting.")
        sys.exit(1)

    try:
        # 1. Fetch live market history
        df = fetch_pe_history(
            index_name=cfg["index_name"],
            years=cfg["baseline"]["window_years"],
            attempts=cfg["retry"]["attempts"],
            backoff_seconds=cfg["retry"]["backoff_seconds"],
        )
        logger.info("Fetched %d rows of PE history.", len(df))

        # 2. Evaluate with safety guards
        result = evaluate(
            df,
            index_name=cfg["index_name"],
            window_years=cfg["baseline"]["window_years"],
            method=cfg["baseline"]["method"],
            margin_pct=cfg["trigger"]["margin_pct"],
        )
        logger.info(
            "Evaluation: triggered=%s, PE=%s, baseline=%s, tier=%s",
            result.triggered,
            result.current_pe,
            result.baseline_pe,
            result.valuation_tier,
        )

        # Message context: monthly amount, fund
        pool_cfg = cfg.get("pool", {})
        msg_kw = dict(monthly_amount=int(pool_cfg.get("monthly_amount", 10000)),
                      fund_name=pool_cfg.get("fund_name", "Parag Parikh Flexi Cap Fund - Direct Growth"))

        # 3. Buy-zone events only: enter / deeper ladder step / new month / 7-day reminder / exit
        prev = load_state()
        remind = int(cfg.get("alerts", {}).get("reminder_days", zones.REMIND_DAYS))
        event, new_state = zones.decide(prev, result.as_of, result.exact_discount(), remind)
        if cli_args.force and event is None and result.triggered:
            event = "forced"
        new_state.update(last_pe=result.current_pe, last_pe_as_of=str(result.as_of),
                         last_baseline_pe=result.baseline_pe)
        message_to_send = ""
        if event in (*zones.BUY_EVENTS, "forced"):
            message_to_send = _build_message(result, is_action_alert=True, header=_zone_header(event, new_state),
                                             **msg_kw)
            new_state["last_buy_alert_date"] = today_ist().isoformat()
            new_state.update(last_alert_pe=result.current_pe, last_alert_date=str(result.as_of),
                             last_alert_tier=result.valuation_tier)
        elif event == "exit":
            message_to_send = _exit_message(result, float(cfg["trigger"]["margin_pct"]))
        logger.info("PE zone event: %s (PE %s, %.2f%% below median)", event, result.current_pe, result.exact_discount())

        if message_to_send:
            print("\n" + "=" * 60)
            print("  PE ALERT:")
            print("=" * 60)
            print(message_to_send)
            print("=" * 60 + "\n")

            delivered = False
            for ch_name, ch in channels:
                try:
                    ch.send(message_to_send)
                    delivered = True
                    print(f"✅ Delivered via {ch_name}.")
                except KeyError as env_err:
                    logger.error("Missing required environment variable for %s: %s", ch_name, env_err)
                    print(f"❌ Could not send via {ch_name}: Missing {env_err} in .env or environment.")
                except Exception:
                    logger.exception("Failed to send via %s", ch_name)
                    print(f"❌ Failed to send via {ch_name}.")

            if not delivered:
                # Never fail silently: no channel delivered -> fail the job (state not saved, next run retries)
                raise RuntimeError("Alert generated but delivery failed on ALL notification channels.")
        else:
            logger.info("No buy-zone change: PE %s (%.2f%% vs median). No message.", result.current_pe,
                        result.exact_discount())
        save_state(new_state)

        # Market-only copy for the shared channel (PE, median, tier, zone level; no ladder %, fund or ₹):
        # only on the same buy-zone events. Never affects the owner's alert.
        if event and event != "forced":
            try:
                margin = float(cfg["trigger"]["margin_pct"])
                zone = pe_pool.max_pe_at_or_below(result.exact_baseline(), margin)
                if share.post_once("pe", result.as_of, share.pe_zone_headline(event) + "\n"
                                   + share.pe_message(result, zone, margin)):
                    logger.info("PE buy-zone update posted to the shared channel.")
            except Exception:
                logger.exception("Shared channel PE post failed (owner alert unaffected).")

    except Exception as exc:
        # Pipeline error — alert on every channel that works
        # (HTTP 403/timeout, schema change, stale data, etc. are NEVER hidden by quiet mode)
        error_msg = (
            f"🔴 PE alert job FAILED ({type(exc).__name__}): {exc}\n"
            "No buy/no-buy decision could be made today. Check the server log (logs/pe.log)."
        )
        for ch_name, ch in channels:
            try:
                ch.send(error_msg)
            except Exception:
                logger.exception("Could not send failure alert via %s", ch_name)
        traceback.print_exc()
        sys.exit(1)


if __name__ == "__main__":
    main()
