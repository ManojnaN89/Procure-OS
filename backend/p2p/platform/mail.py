"""Sending email through SMTP (Mailpit or an authenticated production server)."""

import smtplib
import ssl
from email.message import EmailMessage
from email.utils import make_msgid

from p2p.config import get_settings

DEFAULT_SENDER = "p2p@cbcpl.example"


class DeliveryUncertain(OSError):
    """SMTP stopped responding during delivery, so acceptance cannot be determined."""


def failure_reason(exc: Exception) -> str:
    """Describe SMTP failure without exposing server configuration or authentication details."""
    if isinstance(exc, smtplib.SMTPAuthenticationError):
        return "The mail server rejected its sign-in."
    if isinstance(exc, smtplib.SMTPRecipientsRefused):
        return "The mail server refused the supplier's email address."
    if isinstance(exc, smtplib.SMTPResponseException):
        return f"The mail server refused the message (SMTP {exc.smtp_code})."
    if isinstance(exc, OSError):
        return "The mail server could not be reached."
    return "The email could not be prepared or sent."


def new_message_id() -> str:
    return make_msgid(domain=get_settings().mail_domain)


def sender_address(sender: str = DEFAULT_SENDER) -> str:
    settings = get_settings()
    return (settings.smtp_sender or settings.smtp_user or DEFAULT_SENDER) if sender == DEFAULT_SENDER else sender


def send_email(
    to: str,
    subject: str,
    body: str,
    *,
    sender: str = DEFAULT_SENDER,
    reply_to: str | None = None,
    message_id: str | None = None,
    attachments: list[tuple[str, str, bytes]] | None = None,
    html: str | None = None,
) -> str:
    """Send a plain-text email, optionally with an HTML version and attachments (filename, content type, bytes). Returns
    the Message-ID."""
    msg = EmailMessage()
    msg["From"] = sender_address(sender)
    msg["To"] = to
    msg["Subject"] = subject
    msg["Message-ID"] = message_id or new_message_id()
    if reply_to:
        msg["Reply-To"] = reply_to
    msg.set_content(body)
    if html:
        msg.add_alternative(html, subtype="html")
    for name, content_type, data in attachments or []:
        maintype, _, subtype = content_type.partition("/")
        msg.add_attachment(data, maintype=maintype or "application", subtype=subtype or "octet-stream", filename=name)
    s = get_settings()
    accepted = False
    try:
        with smtplib.SMTP(s.smtp_host, s.smtp_port, timeout=10) as smtp:
            if s.smtp_starttls or s.smtp_user:
                smtp.starttls(context=ssl.create_default_context())
            if s.smtp_user:
                smtp.login(s.smtp_user, s.smtp_password)
            try:
                smtp.send_message(msg)
            except OSError as exc:
                if isinstance(exc, smtplib.SMTPException) and not isinstance(exc, smtplib.SMTPServerDisconnected):
                    raise
                raise DeliveryUncertain("The connection closed before SMTP confirmed delivery.") from exc
            accepted = True
    except OSError:
        if not accepted:
            raise
    return str(msg["Message-ID"])
