"""
Interactive & automated test utility for Telegram alerts.

Usage:
    python test_telegram.py
    python test_telegram.py --token <BOT_TOKEN> --chat-id <CHAT_ID>
"""

import argparse
import io
import os
import sys
from pathlib import Path

# Force UTF-8 on Windows
sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")

# Allow imports from src/
sys.path.insert(0, str(Path(__file__).resolve().parent / "src"))

from notifiers import Telegram

SAMPLE_ALERT_MESSAGE = """🟢 *PE BUY ALERT* (2026-10-19)

• *Index:* NIFTY 500
• *Current PE:* 21.50
• *5Y Baseline Median:* 23.64
• *Valuation Status:* 9.1% below median
• *Action Guidance:* 🟡 Mildly Undervalued (5% to 15% discount) — Consider 1x top-up.

📌 *Execution Notes:*
1. NAV Cutoff: Place orders before 2:00 PM IST on Coin/Groww/MFCentral for same-day NAV.
2. PPFAS Horizon: Exit load applies for 2 years (2% in Year 1, 1% in Year 2). Deploy capital for 5+ years only.
"""


def check_and_prompt_credentials(token: str | None = None, chat_id: str | None = None) -> bool:
    if token:
        os.environ["TELEGRAM_TOKEN"] = token
    if chat_id:
        os.environ["TELEGRAM_CHAT_ID"] = chat_id

    missing = []
    if not os.environ.get("TELEGRAM_TOKEN"):
        missing.append("TELEGRAM_TOKEN")
    if not os.environ.get("TELEGRAM_CHAT_ID"):
        missing.append("TELEGRAM_CHAT_ID")

    if not missing:
        return True

    print("=" * 65)
    print("  PE Alert — Telegram Channel Test")
    print("=" * 65)
    print("\nMissing required environment variables:")
    for var in missing:
        print(f"  ❌ {var}")

    print("\nYou can either:")
    print("  1. Add them to your .env file:")
    print("     TELEGRAM_TOKEN=123456789:ABCdefGhIJKlmNoPQRsTUVwxyZ")
    print("     TELEGRAM_CHAT_ID=123456789")
    print("  2. Or enter them interactively for this test:\n")

    try:
        if "TELEGRAM_TOKEN" in missing:
            val = input("Telegram Bot Token (from @BotFather): ").strip()
            if not val:
                print("Bot Token is required. Aborted.")
                return False
            os.environ["TELEGRAM_TOKEN"] = val

        if "TELEGRAM_CHAT_ID" in missing:
            val = input("Telegram Chat ID (numeric ID from @userinfobot): ").strip()
            if not val:
                print("Chat ID is required. Aborted.")
                return False
            os.environ["TELEGRAM_CHAT_ID"] = val
    except (KeyboardInterrupt, EOFError):
        print("\nAborted.")
        return False

    return True


def run_telegram_test():
    parser = argparse.ArgumentParser(description="Test PE Alert Telegram Delivery")
    parser.add_argument("--token", help="Override Telegram Bot Token")
    parser.add_argument("--chat-id", help="Override Telegram Chat ID")
    args = parser.parse_args()

    if not check_and_prompt_credentials(token=args.token, chat_id=args.chat_id):
        sys.exit(1)

    masked_token = os.environ["TELEGRAM_TOKEN"][:8] + "..." if len(os.environ["TELEGRAM_TOKEN"]) > 8 else "***"
    print("\n" + "=" * 65)
    print("  Sending test message to Telegram...")
    print(f"  • Bot Token: {masked_token}")
    print(f"  • Chat ID:   {os.environ['TELEGRAM_CHAT_ID']}")
    print("=" * 65)

    try:
        tg = Telegram()
        tg.send(SAMPLE_ALERT_MESSAGE)
        print("\n✅ SUCCESS: Telegram message received successfully!")
        print("Check your Telegram chat/group for the notification.\n")
    except Exception as exc:
        print(f"\n❌ FAILED to send to Telegram: {exc}\n")
        print("Troubleshooting tips:")
        print("  • 401 Unauthorized: Check if your Bot Token is copied correctly from @BotFather.")
        print("  • 400 Bad Request / Chat not found: Have you clicked 'Start' in the bot chat?")
        print("    Bots cannot initiate a conversation with a user first without /start.")
        print("  • Group Chat: If sending to a group, ensure the bot is added as an administrator.")
        sys.exit(1)


if __name__ == "__main__":
    run_telegram_test()
