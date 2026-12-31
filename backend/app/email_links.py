# Email links: the one-time links we email, to verify an address or to choose a new password.
# The secret is random, only its hash is stored, and it sits after the # in the URL, which browsers never send to a
# server, so it can't end up in access logs.

import secrets
from uuid import UUID

import asyncpg

from app import database, email_sender
from app.config import settings
from app.errors import AppError
from app.security import hash_token

VERIFY_HOURS, RESET_HOURS = 48, 1


# The web app's public address. From settings only: the request's Host header can be faked to steal reset links.
def web_app_url() -> str:
    s = settings()
    return f"{(s.public_url or s.render_external_url or s.self_url).rstrip('/')}/app/"


# Make a link of this kind. Older unused ones of the same kind stop working.
async def create_link(user_id: UUID, kind: str, hours: int) -> str:
    secret = secrets.token_urlsafe(32)
    async with database.transaction() as conn:
        await conn.execute("UPDATE email_links SET used_at = now() WHERE user_id = $1 AND kind = $2 AND used_at IS NULL",
                           user_id, kind)
        await conn.execute("INSERT INTO email_links (token_hash, user_id, kind, expires_at) "
                           "VALUES ($1, $2, $3, now() + make_interval(hours => $4))",
                           hash_token(secret), user_id, kind, hours)
    return f"{web_app_url()}#{kind}={secret}"


# Use up a link (inside the caller's transaction) and return whose it is. With user_id, it must be that user's.
async def use_link(conn: asyncpg.Connection, secret: str, kind: str, user_id: UUID | None = None) -> UUID:
    owner = await conn.fetchval(
        """UPDATE email_links SET used_at = now()
           WHERE token_hash = $1 AND kind = $2 AND used_at IS NULL AND expires_at > now()
                 AND ($3::uuid IS NULL OR user_id = $3) RETURNING user_id""",
        hash_token(secret), kind, user_id)
    if owner is None:
        raise AppError("INVALID_LINK", "This link has expired or was already used. Please ask for a new one.", 400)
    return owner


# Email the "confirm your address" link (does nothing when email is off).
async def send_verification(user_id: UUID, email: str) -> None:
    if not email_sender.email_enabled():
        return
    link = await create_link(user_id, "verify", VERIFY_HOURS)
    email_sender.send_in_background(email, "Confirm your email for Twiggy Genie", (
        f"Welcome to Twiggy Genie!\n\nConfirm this email address by opening this link, signed in to your account:\n"
        f"{link}\n\nIt works once, for {VERIFY_HOURS} hours.\n\n"
        "If you didn't create this account, ignore this email: without your click the address stays unconfirmed."))


# Email the "choose a new password" link.
async def send_reset(user_id: UUID, email: str) -> None:
    link = await create_link(user_id, "reset", RESET_HOURS)
    email_sender.send_in_background(email, "Reset your Twiggy Genie password", (
        f"Someone asked for a new password for this account. To choose one, open:\n{link}\n\n"
        f"It works once, for {RESET_HOURS} hour. If it wasn't you, ignore this email: nothing changes."))
