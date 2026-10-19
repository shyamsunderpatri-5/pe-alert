"""
PE Alert — monthly orchestration script.

This is the entry point invoked by GitHub Actions (or locally for testing).
It loads config, fetches PE data, evaluates against the baseline, and sends
notifications through the configured channels.
"""

import logging
import sys
import traceback
from pathlib import Path

import yaml

from data_source import fetch_pe_history
from evaluator import evaluate
from notifiers import REGISTRY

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

        # 3. Notify
        if result.triggered:
            logger.info("Trigger condition MET: PE is below historical baseline. Sending alert.")
            msg = _build_message(result)
            for ch_name, ch in channels:
                try:
                    ch.send(msg)
                except Exception:
                    logger.exception("Failed to send via %s", ch_name)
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
                "Quiet mode: Current PE (%s) is not below historical baseline (%s). No notification sent.",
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
