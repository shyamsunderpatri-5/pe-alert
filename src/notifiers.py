"""
Pluggable notification channels.

Each channel implements a ``send(text)`` method.  Channels read their
credentials from environment variables so they work seamlessly with
GitHub Actions secrets.

Supported channels
------------------
- **telegram** – recommended, free, 5-minute setup.
- **whatsapp** – Meta WhatsApp Cloud API (business-initiated template message).
- **email**    – SMTP (e.g. Gmail with an App Password).
"""

import logging
import os
import smtplib
from email.message import EmailMessage
from pathlib import Path

import requests

try:
    from dotenv import load_dotenv

    _ENV_PATH = Path(__file__).resolve().parent.parent / ".env"
    if _ENV_PATH.is_file():
        load_dotenv(_ENV_PATH)
except ImportError:
    pass

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Base
# ---------------------------------------------------------------------------


class Notifier:
    """Abstract base for notification channels."""

    def send(self, text: str) -> None:
        raise NotImplementedError


# ---------------------------------------------------------------------------
# Telegram
# ---------------------------------------------------------------------------


class Telegram(Notifier):
    """
    Send a plain-text message via the Telegram Bot API.

    Required env vars
    -----------------
    TELEGRAM_TOKEN   – bot token from @BotFather
    TELEGRAM_CHAT_ID – numeric chat / group ID
    """

    def send(self, text: str) -> None:
        token = os.environ["TELEGRAM_TOKEN"]
        chat_id = os.environ["TELEGRAM_CHAT_ID"]

        url = f"https://api.telegram.org/bot{token}/sendMessage"
        resp = requests.post(
            url,
            json={"chat_id": chat_id, "text": text, "parse_mode": "Markdown"},
            timeout=20,
        )
        if resp.status_code == 400:
            # Telegram rejects messages whose Markdown can't be parsed (e.g. an error
            # text containing '_' or '*'). Retry as plain text so alerts are never lost.
            logger.warning("Telegram rejected Markdown (400); retrying as plain text.")
            resp = requests.post(url, json={"chat_id": chat_id, "text": text}, timeout=20)
        resp.raise_for_status()
        logger.info("Telegram message sent.")


# ---------------------------------------------------------------------------
# WhatsApp Cloud API
# ---------------------------------------------------------------------------


class WhatsAppCloud(Notifier):
    """
    Send a template message via the Meta WhatsApp Cloud API.

    Required env vars
    -----------------
    WA_PHONE_NUMBER_ID – phone-number ID from the Meta dashboard
    WA_TOKEN           – permanent system-user token (or short-lived for testing)
    WA_TO              – recipient phone number in E.164 format

    Optional env vars
    -----------------
    WA_TEMPLATE        – approved template name (default: "pe_alert")

    Notes
    -----
    WhatsApp template variables cannot contain newlines.  The ``text``
    parameter is passed as a single ``{{1}}`` body variable — keep it
    one line, or split into multiple parameters in the template.
    """

    def send(self, text: str) -> None:
        phone_id = os.environ["WA_PHONE_NUMBER_ID"]
        token = os.environ["WA_TOKEN"]
        to = os.environ["WA_TO"]
        template = os.environ.get("WA_TEMPLATE", "pe_alert")

        body = {
            "messaging_product": "whatsapp",
            "to": to,
            "type": "template",
            "template": {
                "name": template,
                "language": {"code": "en"},
                "components": [
                    {
                        "type": "body",
                        "parameters": [{"type": "text", "text": text}],
                    }
                ],
            },
        }

        resp = requests.post(
            f"https://graph.facebook.com/v20.0/{phone_id}/messages",
            headers={"Authorization": f"Bearer {token}"},
            json=body,
            timeout=20,
        )
        resp.raise_for_status()
        logger.info("WhatsApp message sent.")


# ---------------------------------------------------------------------------
# Email (SMTP)
# ---------------------------------------------------------------------------


class Email(Notifier):
    """
    Send an email via SMTP (works with Gmail App Passwords, SendGrid, etc.).

    Required env vars
    -----------------
    EMAIL_SMTP_HOST – e.g. smtp.gmail.com
    EMAIL_SMTP_PORT – e.g. 587
    EMAIL_USER      – sender address
    EMAIL_PASSWORD  – SMTP password or App Password
    EMAIL_TO        – recipient address(es), comma-separated
    """

    def send(self, text: str) -> None:
        host = os.environ["EMAIL_SMTP_HOST"]
        port = int(os.environ["EMAIL_SMTP_PORT"])
        user = os.environ["EMAIL_USER"]
        password = os.environ["EMAIL_PASSWORD"]
        to = os.environ["EMAIL_TO"]

        msg = EmailMessage()
        msg["Subject"] = "PE Alert" if "FAILED" not in text else "PE Alert - JOB FAILED"
        msg["From"] = user
        msg["To"] = to
        msg.set_content(text)

        with smtplib.SMTP(host, port, timeout=30) as smtp:
            smtp.starttls()
            smtp.login(user, password)
            smtp.send_message(msg)

        logger.info("Email sent to %s.", to)


# ---------------------------------------------------------------------------
# Registry
# ---------------------------------------------------------------------------

REGISTRY: dict[str, type[Notifier]] = {
    "telegram": Telegram,
    "whatsapp": WhatsAppCloud,
    "email": Email,
}
