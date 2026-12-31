# Google sign-in: the "Sign in with Google" button gives the browser a signed ID token (a JWT from Google).
# We check its signature against Google's public keys, that it was made for OUR client id, that it hasn't
# expired and that the email is verified. Then:
#   - a known Google account, or an existing account with the same email, signs in (and gets linked);
#     if that email was never confirmed, linking removes the old password, sessions and MCP tokens;
#   - a new person needs a food profile first (diet, allergens, city): we answer PROFILE_REQUIRED and the web
#     app sends the same token again with the profile.
# Only the client id is needed (no client secret): we never call Google APIs on the user's behalf.

import asyncio
import logging
from dataclasses import dataclass

import asyncpg
import jwt
from fastapi import APIRouter, Request

from app import database, email_sender, rate_limit
from app.auth import client_ip, create_user, end_all_access, new_session
from app.config import settings
from app.errors import AppError
from app.logging_config import mask_email, short_id
from app.schemas import AuthConfigOut, GoogleSignInIn, ProfileIn, SessionOut

log = logging.getLogger("twiggy.auth")

GOOGLE_CERTS_URL = "https://www.googleapis.com/oauth2/v3/certs"
GOOGLE_ISSUERS = ["accounts.google.com", "https://accounts.google.com"]

# Google's public keys, fetched when needed and cached (the fetch blocks, so it runs in a thread).
_google_keys = jwt.PyJWKClient(GOOGLE_CERTS_URL, cache_keys=True, lifespan=3600)


# Who the Google token says the person is.
@dataclass(frozen=True)
class GoogleIdentity:
    sub: str
    email: str
    name: str


# The public key that signed this token. Tests replace this function with their own key.
def signing_key(credential: str):
    return _google_keys.get_signing_key_from_jwt(credential).key


# Check the token completely (blocking: may download Google's keys). Any problem -> INVALID_GOOGLE_TOKEN.
def check_google_token(credential: str, client_id: str) -> GoogleIdentity:
    try:
        claims = jwt.decode(credential, signing_key(credential), algorithms=["RS256"], audience=client_id,
                            issuer=GOOGLE_ISSUERS, options={"require": ["sub", "email", "exp", "iss", "aud"]})
    except (jwt.PyJWTError, ValueError) as e:
        log.warning("google sign-in FAILED: %s", type(e).__name__)
        raise AppError("INVALID_GOOGLE_TOKEN", "Google sign-in failed. Please try again.", 401) from None
    if claims.get("email_verified") is not True:
        raise AppError("INVALID_GOOGLE_TOKEN", "Your Google email address isn't verified", 401)
    return GoogleIdentity(sub=str(claims["sub"]), email=str(claims["email"]).lower(), name=str(claims.get("name", "")))


# Verify the token without blocking the event loop.
async def verify_google_token(credential: str) -> GoogleIdentity:
    client_id = settings().google_client_id
    if not client_id:
        raise AppError("GOOGLE_DISABLED", "Google sign-in is not set up on this server", 404)
    return await asyncio.to_thread(check_google_token, credential, client_id)


# The existing account for this Google identity: by Google id first, then by email (to link it).
async def find_account(conn: asyncpg.Connection, who: GoogleIdentity) -> asyncpg.Record | None:
    return await conn.fetchrow(
        """SELECT id, google_sub, email_verified_at FROM users WHERE google_sub = $1 OR email = $2
           ORDER BY (google_sub = $1) DESC NULLS LAST LIMIT 1 FOR UPDATE""",
        who.sub, who.email,
    )


# Link a Google identity to an existing password account. If the address was confirmed, the password is the same
# person's and stays. If not, somebody else may have registered it first: only the person Google verified keeps access.
async def link_google(conn: asyncpg.Connection, user_id, sub: str, was_verified: bool) -> None:
    await conn.execute("UPDATE users SET google_sub = $1, email_verified_at = COALESCE(email_verified_at, now()) "
                       "WHERE id = $2", sub, user_id)
    if not was_verified:
        await conn.execute("UPDATE users SET password_hash = NULL WHERE id = $1", user_id)
        await end_all_access(conn, user_id)
    log.info("user=%s linked their Google account%s", short_id(user_id),
             "" if was_verified else "; unconfirmed password, sessions and tokens removed")


# Sign in with Google, creating the account (with its food profile) the first time.
async def google_sign_in(credential: str, profile: ProfileIn | None) -> SessionOut:
    who = await verify_google_token(credential)
    async with database.transaction() as conn:
        row = await find_account(conn, who)
        if row is not None:
            if row["google_sub"] is None:
                await link_google(conn, row["id"], who.sub, row["email_verified_at"] is not None)
            elif row["google_sub"] != who.sub:
                raise AppError("EMAIL_TAKEN", "This email is linked to a different Google account", 409)
            log.info("user=%s signed in with Google", short_id(row["id"]))
            return await new_session(conn, row["id"])

        if profile is None:
            log.info("google sign-up for %s: asking for a food profile", mask_email(who.email))
            raise AppError("PROFILE_REQUIRED", "Welcome! Tell us how you eat to finish creating your account.", 409,
                           details={"email": who.email, "name": who.name})
        if not profile.name:
            profile = profile.model_copy(update={"name": who.name[:100]})
        user_id = await create_user(conn, who.email, None, profile, google_sub=who.sub, verified=True)
        return await new_session(conn, user_id)


# ---------- HTTP routes ----------

router = APIRouter(prefix="/auth", tags=["auth"])


# GET /api/auth/config: what the sign-in page needs (the public Google client id, or null when it's off).
@router.get("/config", response_model=AuthConfigOut)
async def auth_config_route() -> AuthConfigOut:
    return AuthConfigOut(google_client_id=settings().google_client_id or None,
                         password_reset=email_sender.email_enabled())


# POST /api/auth/google: sign in (or finish signing up) with a Google ID token.
@router.post("/google", response_model=SessionOut)
async def google_route(body: GoogleSignInIn, request: Request) -> SessionOut:
    rate_limit.check(f"google:{client_ip(request)}", limit=20)
    return await google_sign_in(body.credential, body.profile)
