"""Send one Telegram message using the gold alert's bot settings (GE/.env). Usage: notify.py "text"."""
import os
import sys
from pathlib import Path

import requests
from dotenv import load_dotenv

load_dotenv(Path(__file__).resolve().parent.parent / "GE" / ".env")
tok, chat = os.getenv("TELEGRAM_BOT_TOKEN"), os.getenv("TELEGRAM_CHAT_ID")
if tok and chat:
    requests.post(f"https://api.telegram.org/bot{tok}/sendMessage",
                  json={"chat_id": chat, "text": " ".join(sys.argv[1:])}, timeout=20)
