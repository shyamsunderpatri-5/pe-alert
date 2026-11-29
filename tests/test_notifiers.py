"""Unit tests for notifiers (mocked HTTP)."""

import sys
from pathlib import Path
from unittest.mock import patch, MagicMock

import pytest

# Allow importing from src/
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from notifiers import Telegram, WhatsAppCloud, Email  # noqa: E402


class TestTelegram:
    @patch("notifiers.requests.post")
    def test_send_success(self, mock_post, monkeypatch):
        monkeypatch.setenv("TELEGRAM_TOKEN", "fake-token")
        monkeypatch.setenv("TELEGRAM_CHAT_ID", "12345")
        mock_post.return_value = MagicMock(status_code=200)

        Telegram().send("hello")

        mock_post.assert_called_once()
        call_kwargs = mock_post.call_args
        assert "fake-token" in call_kwargs.args[0]
        assert call_kwargs.kwargs["json"]["chat_id"] == "12345"

    def test_missing_env_raises(self, monkeypatch):
        monkeypatch.delenv("TELEGRAM_TOKEN", raising=False)
        monkeypatch.delenv("TELEGRAM_CHAT_ID", raising=False)
        with pytest.raises(KeyError):
            Telegram().send("boom")


class TestWhatsAppCloud:
    @patch("notifiers.requests.post")
    def test_send_success(self, mock_post, monkeypatch):
        monkeypatch.setenv("WA_PHONE_NUMBER_ID", "pid-123")
        monkeypatch.setenv("WA_TOKEN", "wa-tok")
        monkeypatch.setenv("WA_TO", "+911234567890")
        mock_post.return_value = MagicMock(status_code=200)

        WhatsAppCloud().send("test alert")

        mock_post.assert_called_once()
        url = mock_post.call_args.args[0]
        assert "pid-123" in url


class TestEmail:
    @patch("notifiers.smtplib.SMTP")
    def test_send_success(self, mock_smtp_cls, monkeypatch):
        monkeypatch.setenv("EMAIL_SMTP_HOST", "smtp.example.com")
        monkeypatch.setenv("EMAIL_SMTP_PORT", "587")
        monkeypatch.setenv("EMAIL_USER", "user@example.com")
        monkeypatch.setenv("EMAIL_PASSWORD", "secret")
        monkeypatch.setenv("EMAIL_TO", "dest@example.com")

        mock_smtp = MagicMock()
        mock_smtp_cls.return_value.__enter__ = MagicMock(return_value=mock_smtp)
        mock_smtp_cls.return_value.__exit__ = MagicMock(return_value=False)

        Email().send("test email alert")

        mock_smtp_cls.assert_called_once_with("smtp.example.com", 587, timeout=30)
