"""
PE Alert — monthly orchestration script.

This is the entry point invoked by GitHub Actions (or locally for testing).
It loads config, fetches PE data, evaluates against the baseline, and sends
notifications through the configured channels.
"""

import argparse
import io
import logging
import sys
import traceback
from pathlib import Path

# Force UTF-8 on Windows
if sys.platform == "win32":
    sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")
    sys.stderr = io.TextIOWrapper(sys.stderr.buffer, encoding="utf-8", errors="replace")

import yaml

from data_source import fetch_pe_history
from evaluator import evaluate
from notifiers import REGISTRY
from state_manager import record_alert_sent, should_send_alert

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


def _build_message(r) -> str:
    """Format an actionable, tier-based alert message for capital deployment."""

    header = "🟢 *PE BUY ALERT*" if r.triggered else "ℹ️ *MONTHLY PE UPDATE*"
    direction = "below" if r.discount_pct >= 0 else "above"

    msg_lines = [
        f"{header} ({r.as_of})",
        "",
        f"• *Index:* {r.index_name}",
        f"• *Current PE:* {r.current_pe}",
        f"• *{r.window_years}Y Baseline Median:* {r.baseline_pe}",
        f"• *Valuation Status:* {abs(r.discount_pct)}% {direction} median",
        f"• *Action Guidance:* {r.action_guidance}",
        "",
        "📌 *Execution Notes:*",
        "1. NAV Cutoff: Place orders before 2:00 PM IST on Coin/Groww/MFCentral for same-day NAV.",
        "2. PPFAS Horizon: Exit load applies for 2 years (2% in Year 1, 1% in Year 2). Deploy capital for 5+ years only.",
    ]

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

        # 3. Notify with Monthly Cooldown & Tier Upgrade Guard
        if result.triggered:
            cooldown_cfg = cfg.get("cooldown", {})
            monthly_cd = cooldown_cfg.get("monthly_cooldown", True)
            upgrade_dv = cooldown_cfg.get("upgrade_on_deep_value", True)

            if cli_args.force:
                send_ok, reason = True, "forced_by_user (--force flag)"
            else:
                send_ok, reason = should_send_alert(
                    as_of=result.as_of,
                    current_tier=result.valuation_tier,
                    monthly_cooldown=monthly_cd,
                    upgrade_on_deep_value=upgrade_dv,
                )

            if send_ok:
                logger.info("Trigger condition MET (%s): Sending alert.", reason)
                msg = _build_message(result)
                if reason == "tier_upgrade_to_deep_value":
                    msg = "🚨 *MARKET UPGRADE: Dropped deeper into DEEP VALUE zone!*\n\n" + msg

                print("\n" + "=" * 60)
                print("  GENERATED PE ALERT MESSAGE:")
                print("=" * 60)
                print(msg)
                print("=" * 60 + "\n")

                delivered = False
                for ch_name, ch in channels:
                    try:
                        ch.send(msg)
                        delivered = True
                        print(f"✅ Delivered via {ch_name}.")
                    except KeyError as env_err:
                        logger.error("Missing required environment variable for %s: %s", ch_name, env_err)
                        print(f"❌ Could not send via {ch_name}: Missing {env_err} in .env or environment.")
                    except Exception:
                        logger.exception("Failed to send via %s", ch_name)
                        print(f"❌ Failed to send via {ch_name}.")

                if delivered:
                    record_alert_sent(result.as_of, result.current_pe, result.valuation_tier)
                else:
                    print("\nℹ️  Alert message was printed above, but could not be sent to Telegram.")
                    print("   To receive this on your phone, add your bot token and chat ID into .env:\n")
                    print("   TELEGRAM_TOKEN=your_bot_token")
                    print("   TELEGRAM_CHAT_ID=your_chat_id\n")
            else:
                logger.info(
                    "Trigger condition met, but alert suppressed by cooldown: %s",
                    reason,
                )
        elif cfg["notify"].get("send_status_when_no_alert", False):
            logger.info("Trigger condition not met, but send_status_when_no_alert is enabled. Sending status update.")
            msg = _build_message(result)
            for ch_name, ch in channels:
                try:
                    ch.send(msg)
                except Exception:
                    logger.exception("Failed to send via %s", ch_name)
        else:
            logger.info(
                "Quiet mode: Current PE (%s) is not in value zone (baseline %s). No notification sent.",
                result.current_pe,
                result.baseline_pe,
            )

    except Exception as exc:
        # Pipeline error — alert on every channel that works
        error_msg = f"🔴 PE alert job *FAILED*: {exc}\nCheck GitHub Actions logs for details."
        for ch_name, ch in channels:
            try:
                ch.send(error_msg)
            except Exception:
                logger.exception("Could not send failure alert via %s", ch_name)
        traceback.print_exc()
        sys.exit(1)


if __name__ == "__main__":
    main()
