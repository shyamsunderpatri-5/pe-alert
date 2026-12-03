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
from state_manager import load_state, record_alert_sent, should_send_alert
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


def _build_message(r, is_action_alert: bool = True, allocation_note: str | None = None,
                   monthly_amount: int = 10000,
                   fund_name: str = "Parag Parikh Flexi Cap Fund - Direct Growth",
                   last_alert_pe: float | None = None, last_alert_date: str | None = None,
                   deeper_dip_pct: float = 1.5) -> str:
    """Format the PE message. Buy alerts give a % of the PE money you still have (no balance tracking)."""
    rupee = pe_pool.inr
    pct = pe_pool.invest_percent(r.exact_discount()) if r.triggered else 0

    if r.triggered and is_action_alert:
        header = "🟢 *PE BUY ALERT (DIP DETECTED)*"
        decision_line = f"✅ *Decision: INVEST {pct}% of your remaining PE money* (order before 2:00 PM IST next trading day)"
    elif r.triggered and not is_action_alert:
        header = "📊 *MARKET PE STATUS (BUY ZONE — NOT LOWER THAN LAST ALERT)*"
        decision_line = "❌ *Decision: DO NOT INVEST TODAY* — market is not lower than your last buy alert"
    else:
        header = "📊 *MARKET PE STATUS*"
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
        next_pe = pe_pool.max_pe_at_or_below(r.current_pe, deeper_dip_pct)
        msg_lines += [
            f"• 🟢 *INVEST NOW: {pct}% of the PE money you still have* — lump sum (one-time), not SIP",
            f"• *Examples* (money you have → invest): {examples}",
            f"• *Why {pct}%:* PE is {r.discount_pct}% below median. Deeper dip = bigger share: {pe_pool.ladder_text()}",
            f"• *Next buy alert:* only if PE falls to {next_pe} or lower (1.5%+ cheaper), or next month with new money.",
        ]
    elif r.triggered:
        since = f" (PE {last_alert_pe} on {last_alert_date})" if last_alert_pe else ""
        target = (f" Next buy alert if PE ≤ {pe_pool.max_pe_at_or_below(float(last_alert_pe), deeper_dip_pct)}."
                  if last_alert_pe else "")
        msg_lines.append(f"• Market is still cheap but NOT lower than your last buy alert{since}. Hold your money.{target}")
        msg_lines.append(f"• Unused money carries forward; ₹{rupee(monthly_amount)} gets added next month.")
    else:
        msg_lines.append(f"• *Guidance:* {r.action_guidance}")
        msg_lines.append(f"• Do NOT invest today. Keep your PE money — it carries forward (+₹{rupee(monthly_amount)} next month) "
                         "until a buy alert.")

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
    else:
        msg_lines.extend(["", "📌 *Execution Notes:* No new buy action required today."])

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

        # Message context: monthly amount, fund, last buy alert (for "lower than last alert" guidance)
        pool_cfg = cfg.get("pool", {})
        prev = load_state()
        msg_kw = dict(monthly_amount=int(pool_cfg.get("monthly_amount", 10000)),
                      fund_name=pool_cfg.get("fund_name", "Parag Parikh Flexi Cap Fund - Direct Growth"),
                      last_alert_pe=prev.get("last_alert_pe"), last_alert_date=prev.get("last_alert_date"),
                      deeper_dip_pct=float(cfg.get("cooldown", {}).get("deeper_dip_pct", 1.5)))

        # 3. Notify with Daily PE Digest & Monthly Allocation Discipline
        daily_update = cfg.get("notify", {}).get("daily_update", False)
        send_status = cfg.get("notify", {}).get("send_status_when_no_alert", False)

        should_deliver = False
        message_to_send = ""
        record_state = False

        if result.triggered:
            cooldown_cfg = cfg.get("cooldown", {})
            monthly_cd = cooldown_cfg.get("monthly_cooldown", False)
            cd_days = cooldown_cfg.get("cooldown_days", 7)
            upgrade_dv = cooldown_cfg.get("upgrade_on_deep_value", True)
            deeper_dip = cooldown_cfg.get("deeper_dip_pct", 1.5)

            if cli_args.force:
                send_ok, reason = True, "forced_by_user (--force flag)"
            else:
                send_ok, reason = should_send_alert(
                    as_of=result.as_of,
                    current_tier=result.valuation_tier,
                    current_pe=result.current_pe,
                    monthly_cooldown=monthly_cd,
                    cooldown_days=cd_days,
                    upgrade_on_deep_value=upgrade_dv,
                    deeper_dip_pct=deeper_dip,
                    repeat_only_if_lower=cooldown_cfg.get("repeat_only_if_lower", False),
                )

            if send_ok:
                logger.info("Trigger condition MET (%s): Sending actionable BUY alert.", reason)
                msg = _build_message(result, is_action_alert=True, **msg_kw)
                if reason == "tier_upgrade_to_deep_value":
                    msg = "🚨 *MARKET UPGRADE: Dropped deeper into DEEP VALUE zone!*\n\n" + msg
                elif reason.startswith("deeper_dip_detected"):
                    msg = "📉 *DEEPER DIP ALERT: Market has dropped further!*\n\n" + msg
                should_deliver = True
                message_to_send = msg
                record_state = True
            else:
                logger.info(
                    "Trigger condition met, but alert suppressed by dip cooldown: %s",
                    reason,
                )
                if daily_update or send_status:
                    note = None
                    msg = _build_message(result, is_action_alert=False, allocation_note=note, **msg_kw)
                    should_deliver = True
                    message_to_send = msg
        else:
            if daily_update or send_status:
                logger.info("Market not in value zone, sending daily PE status update.")
                msg = _build_message(result, is_action_alert=False, **msg_kw)
                should_deliver = True
                message_to_send = msg
            else:
                logger.info(
                    "Quiet mode: Current PE (%s) is not in value zone (baseline %s). No notification sent.",
                    result.current_pe,
                    result.baseline_pe,
                )

        if should_deliver and message_to_send:
            print("\n" + "=" * 60)
            print("  GENERATED DAILY PE MESSAGE:")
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
                # Never fail silently: no channel delivered -> fail the job (GitHub emails the owner)
                raise RuntimeError("Alert generated but delivery failed on ALL notification channels.")

            if record_state:
                record_alert_sent(result.as_of, result.current_pe, result.valuation_tier)

        # Market-only copy for the shared channel: PE, median, tier, buy-zone level.
        # No ladder %, fund or ₹ amounts. Once per NSE date; never affects the owner's alert.
        try:
            margin = float(cfg["trigger"]["margin_pct"])
            zone = pe_pool.max_pe_at_or_below(result.exact_baseline(), margin)
            if share.post_once("pe", result.as_of, share.pe_message(result, zone, margin)):
                logger.info("Market-only PE update posted to the shared channel.")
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
