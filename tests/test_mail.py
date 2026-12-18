import ssl
from unittest.mock import patch

import pytest
from pydantic import ValidationError

from app.core.config import Settings, settings
from app.core.mail import SMTP_TIMEOUT_SECONDS, send_mail


@pytest.mark.parametrize(
    ("port", "implicit", "starttls"), [(465, True, False), (587, False, True), (1025, False, False)]
)
def test_mail_transport(monkeypatch: pytest.MonkeyPatch, port: int, implicit: bool, starttls: bool) -> None:
    monkeypatch.setattr(settings, "SMTP_HOST", "mail.test")
    monkeypatch.setattr(settings, "SMTP_PORT", port)
    monkeypatch.setattr(settings, "SMTP_SSL", implicit)
    monkeypatch.setattr(settings, "SMTP_STARTTLS", starttls)
    monkeypatch.setattr(settings, "SMTP_FROM", "sender@example.org")
    monkeypatch.setattr(settings, "SMTP_USERNAME", "sender" if implicit or starttls else "")

    with patch("smtplib.SMTP") as plain, patch("smtplib.SMTP_SSL") as secure:
        send_mail("receiver@example.org", "Subject", "Body")

    used, unused = (secure, plain) if implicit else (plain, secure)
    unused.assert_not_called()
    used.assert_called_once()
    assert used.call_args.args == ("mail.test", port)
    assert used.call_args.kwargs["timeout"] == SMTP_TIMEOUT_SECONDS
    smtp = used.return_value.__enter__.return_value
    expected = (["starttls"] if starttls else []) + (["login"] if implicit or starttls else []) + ["send_message"]
    assert [call[0] for call in smtp.method_calls] == expected
    if implicit or starttls:
        context = (used if implicit else smtp.starttls).call_args.kwargs["context"]
        assert context.check_hostname
        assert context.verify_mode == ssl.CERT_REQUIRED


def test_reject_conflicting_smtp_modes() -> None:
    with pytest.raises(ValidationError, match="SMTP_SSL and SMTP_STARTTLS are mutually exclusive"):
        Settings(SMTP_SSL=True, SMTP_STARTTLS=True)
