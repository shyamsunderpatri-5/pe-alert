"""
Interactive & automated test utility for the Email notifier.

Usage:
    python test_email.py
    python test_email.py --to recipient@example.com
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

from notifiers import Email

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

REQUIRED_ENV_VARS = [
    "EMAIL_SMTP_HOST",
    "EMAIL_SMTP_PORT",
    "EMAIL_USER",
    "EMAIL_PASSWORD",
    "EMAIL_TO",
]


def check_and_prompt_credentials(override_to: str | None = None) -> bool:
    missing = [k for k in REQUIRED_ENV_VARS if not os.environ.get(k)]

    if override_to:
        os.environ["EMAIL_TO"] = override_to
        if "EMAIL_TO" in missing:
            missing.remove("EMAIL_TO")

    if not missing:
        return True

    print("=" * 65)
    print("  PE Alert — Email Method Test")
    print("=" * 65)
    print("\nMissing required environment variables:")
    for var in missing:
        print(f"  ❌ {var}")

    print("\nYou can either:")
    print("  1. Create a .env file (see .env.example) with your credentials")
    print("  2. Or enter them now for this test session:\n")

    default_host = os.environ.get("EMAIL_SMTP_HOST", "smtp.gmail.com")
    default_port = os.environ.get("EMAIL_SMTP_PORT", "587")

    try:
        if "EMAIL_SMTP_HOST" in missing:
            val = input(f"SMTP Host [{default_host}]: ").strip() or default_host
            os.environ["EMAIL_SMTP_HOST"] = val
        if "EMAIL_SMTP_PORT" in missing:
            val = input(f"SMTP Port [{default_port}]: ").strip() or default_port
            os.environ["EMAIL_SMTP_PORT"] = val
        if "EMAIL_USER" in missing:
            val = input("Sender Email (e.g. yourname@gmail.com): ").strip()
            if not val:
                print("Sender email is required. Aborted.")
                return False
            os.environ["EMAIL_USER"] = val
        if "EMAIL_PASSWORD" in missing:
            print("Password / App Password (for Gmail: 16-char App Password):")
            val = input("Password: ").strip()
            if not val:
                print("Password is required. Aborted.")
                return False
            os.environ["EMAIL_PASSWORD"] = val
        if "EMAIL_TO" in missing:
            default_to = os.environ.get("EMAIL_USER", "")
            val = input(f"Recipient Email [{default_to}]: ").strip() or default_to
            if not val:
                print("Recipient email is required. Aborted.")
                return False
            os.environ["EMAIL_TO"] = val
    except (KeyboardInterrupt, EOFError):
        print("\nAborted.")
        return False

    return True


def run_email_test():
    parser = argparse.ArgumentParser(description="Test PE Alert Email Notifier")
    parser.add_argument("--to", help="Override recipient email address")
    args = parser.parse_args()

    if not check_and_prompt_credentials(override_to=args.to):
        sys.exit(1)

    print("\n" + "=" * 65)
    print("  Attempting to send test email...")
    print(f"  • SMTP Server: {os.environ['EMAIL_SMTP_HOST']}:{os.environ['EMAIL_SMTP_PORT']}")
    print(f"  • Sender:      {os.environ['EMAIL_USER']}")
    print(f"  • Recipient:   {os.environ['EMAIL_TO']}")
    print("=" * 65)

    try:
        notifier = Email()
        notifier.send(SAMPLE_ALERT_MESSAGE)
        print("\n✅ SUCCESS: Test email sent successfully!")
        print(f"Check the inbox for {os.environ['EMAIL_TO']} (and Spam folder if first time).\n")
    except Exception as exc:
        print(f"\n❌ FAILED to send email: {exc}\n")
        print("Troubleshooting tips:")
        print("  • If using Gmail, make sure you use a 16-character 'App Password'")
        print("    (Google Account → Security → 2-Step Verification → App passwords).")
        print("  • Standard Google account passwords are blocked by Gmail SMTP.")
        print("  • Ensure port 587 is not blocked by local firewall.")
        sys.exit(1)


if __name__ == "__main__":
    run_email_test()
