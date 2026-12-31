# Account: confirm the email address, reset a forgotten password, and delete the account.
# Deleting signs the user out everywhere at once. The data (orders and chats too) is kept for RETENTION_DAYS and then
# erased for good (retention.py). Signing in again before that brings the account back.

import logging
from uuid import UUID

from fastapi import APIRouter, Depends, Request

from app import database, email_links, email_sender, rate_limit
from app.auth import CurrentUser, client_ip, current_user, end_all_access, web_user
from app.config import settings
from app.errors import AppError, not_found
from app.logging_config import short_id
from app.schemas import AccountOut, DeleteAccountIn, ForgotPasswordIn, ResetPasswordIn, VerifyEmailIn
from app.security import hash_password_async, verify_password_async

log = logging.getLogger("twiggy.auth")


# The user's own account facts.
async def get_account(user_id: UUID) -> AccountOut:
    row = await database.pool().fetchrow(
        "SELECT email, email_verified_at, password_hash IS NOT NULL AS has_password FROM users WHERE id = $1", user_id)
    if row is None:
        raise not_found("Account")
    return AccountOut(email=row["email"], email_verified=row["email_verified_at"] is not None,
                      has_password=row["has_password"], email_enabled=email_sender.email_enabled(),
                      verification_required=settings().require_email_verification,
                      retention_days=settings().retention_days)


# Confirm the address. The link only works for the account that is signed in: if somebody else registered your
# address, your click must not confirm it for them.
async def verify_email(user_id: UUID, secret: str) -> None:
    async with database.transaction() as conn:
        await email_links.use_link(conn, secret, "verify", user_id)
        await conn.execute("UPDATE users SET email_verified_at = COALESCE(email_verified_at, now()) WHERE id = $1", user_id)
    log.info("user=%s verified their email", short_id(user_id))


# Email a reset link if the account exists. The caller gets the same answer either way.
async def forgot_password(email: str) -> None:
    if not email_sender.email_enabled():
        raise AppError("EMAIL_DISABLED", "This server can't send emails yet, so passwords can't be reset.", 503)
    row = await database.pool().fetchrow("SELECT id, email FROM users WHERE email = $1", email.lower())
    if row is not None:
        log.info("user=%s asked for a password reset", short_id(row["id"]))
        await email_links.send_reset(row["id"], row["email"])


# Set the new password. Opening the link proves the address, and everyone who was signed in is signed out.
async def reset_password(secret: str, password: str) -> None:
    password_hash = await hash_password_async(password)
    async with database.transaction() as conn:
        user_id = await email_links.use_link(conn, secret, "reset")
        await conn.execute("UPDATE users SET password_hash = $2, email_verified_at = COALESCE(email_verified_at, now()) "
                           "WHERE id = $1", user_id, password_hash)
        await end_all_access(conn, user_id)
    log.info("user=%s reset their password; signed out everywhere", short_id(user_id))


# Start deleting the account. A password account must give its password, so a borrowed session isn't enough.
async def delete_account(user_id: UUID, password: str | None) -> None:
    stored = await database.pool().fetchval("SELECT password_hash FROM users WHERE id = $1", user_id)
    if stored is not None and not await verify_password_async(stored, password or ""):
        raise AppError("WRONG_PASSWORD", "That password is not correct.", 403)
    async with database.transaction() as conn:
        await conn.execute("UPDATE users SET deletion_requested_at = now() WHERE id = $1", user_id)
        await end_all_access(conn, user_id)
    log.info("user=%s deleted their account (erased after %d days)", short_id(user_id), settings().retention_days)


# ---------- HTTP routes ----------

router = APIRouter(tags=["account"])


# GET /api/me/account
@router.get("/me/account", response_model=AccountOut)
async def account_route(user: CurrentUser = Depends(current_user)) -> AccountOut:
    return await get_account(user.id)


# POST /api/me/account/delete
@router.post("/me/account/delete", status_code=204)
async def delete_account_route(body: DeleteAccountIn, request: Request, user: CurrentUser = Depends(web_user)) -> None:
    rate_limit.check(f"delete-account:{user.id}", limit=5)
    await delete_account(user.id, body.password)
    await request.app.state.agent_pool.close_user(user.id)


# POST /api/auth/verify/send: email the confirmation link again.
@router.post("/auth/verify/send", status_code=204)
async def send_verification_route(user: CurrentUser = Depends(web_user)) -> None:
    rate_limit.check(f"verify-send:{user.id}", limit=3, window_seconds=3600)
    account = await get_account(user.id)
    if not account.email_enabled:
        raise AppError("EMAIL_DISABLED", "This server can't send emails yet.", 503)
    if not account.email_verified:
        await email_links.send_verification(user.id, account.email)


# POST /api/auth/verify
@router.post("/auth/verify", status_code=204)
async def verify_route(body: VerifyEmailIn, user: CurrentUser = Depends(web_user)) -> None:
    await verify_email(user.id, body.token)


# POST /api/auth/forgot: always 204, whether or not the account exists.
@router.post("/auth/forgot", status_code=204)
async def forgot_route(body: ForgotPasswordIn, request: Request) -> None:
    rate_limit.check(f"forgot:{client_ip(request)}", limit=20)
    rate_limit.check(f"forgot-email:{body.email.lower()}", limit=3, window_seconds=3600)
    await forgot_password(body.email)


# POST /api/auth/reset
@router.post("/auth/reset", status_code=204)
async def reset_route(body: ResetPasswordIn, request: Request) -> None:
    rate_limit.check(f"reset:{client_ip(request)}", limit=20)
    await reset_password(body.token, body.password)
