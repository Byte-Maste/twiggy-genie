# Email sender: plain-text emails over SMTP, which every provider offers (Brevo, Resend, Mailgun, Gmail...).
# Off until SMTP_HOST and EMAIL_FROM are set. smtplib blocks, so it runs in a thread.

import asyncio
import logging
import smtplib
import ssl
from email.message import EmailMessage
from email.utils import parseaddr

from app.config import settings
from app.logging_config import mask_email

log = logging.getLogger("twiggy.email")
SMTP_TIMEOUT_SECONDS = 15
SSL_PORTS = {465, 2465}   # encrypted from the first byte; every other port upgrades with STARTTLS
_sending: set[asyncio.Task] = set()   # keeps background sends alive until they finish


# Is a mail server configured?
def email_enabled() -> bool:
    return bool(settings().smtp_host and settings().email_from)


# Send one email (blocking).
def send_now(to: str, subject: str, text: str) -> None:
    s = settings()
    message = EmailMessage()
    message["From"], message["To"], message["Subject"] = s.email_from, to, subject
    message.set_content(text)
    context = ssl.create_default_context()
    # Introduce ourselves by the sender's domain. Left out, smtplib looks up this machine's name, which can take 10+ s.
    own_name = parseaddr(s.email_from)[1].rpartition("@")[2] or "localhost"
    if s.smtp_port in SSL_PORTS:
        server = smtplib.SMTP_SSL(s.smtp_host, s.smtp_port, own_name, timeout=SMTP_TIMEOUT_SECONDS, context=context)
    else:
        server = smtplib.SMTP(s.smtp_host, s.smtp_port, own_name, timeout=SMTP_TIMEOUT_SECONDS)
    with server:
        if s.smtp_port not in SSL_PORTS and s.smtp_starttls:
            server.starttls(context=context)
        if s.smtp_username:
            server.login(s.smtp_username, s.smtp_password)
        server.send_message(message)


# Send in a thread and log the result. A failure never breaks the request that caused it.
async def send_and_log(to: str, subject: str, text: str) -> None:
    try:
        await asyncio.to_thread(send_now, to, subject, text)
        log.info("email sent to %s: %s", mask_email(to), subject)
    except (OSError, smtplib.SMTPException, ValueError) as e:
        log.error("email to %s FAILED (%s)", mask_email(to), type(e).__name__)


# Send without making the caller wait (so the response time doesn't show whether an account exists).
def send_in_background(to: str, subject: str, text: str) -> None:
    task = asyncio.create_task(send_and_log(to, subject, text))
    _sending.add(task)
    task.add_done_callback(_sending.discard)


# Shutdown: let the emails being sent finish.
async def finish_sending() -> None:
    if _sending:
        await asyncio.gather(*_sending, return_exceptions=True)
