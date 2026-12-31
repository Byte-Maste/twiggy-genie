# Auth: sign-up, login, logout, and working out who is calling.
# A user's identity only ever comes from a verified token, never from a request body.

import logging
from dataclasses import dataclass
from uuid import UUID, uuid4

import asyncpg
from fastapi import APIRouter, Depends, Request

from app import database, email_links, rate_limit
from app.allergens import normalize as normalize_allergens
from app.cities import CITY_CENTERS, normalize_city
from app.config import settings
from app.delivery_time import haversine_km
from app.errors import AppError, unauthorized
from app.logging_config import mask_email, short_id
from app.schemas import LoginIn, ProfileIn, SessionOut, SignupIn
from app.security import (
    API_TOKEN_PREFIX, decode_session_jwt, encode_session_jwt, hash_password_async, hash_token,
    verify_password_async,
)

log = logging.getLogger("twiggy.auth")

MAX_KM_FROM_CITY = 60  # a delivery location further than this from the city centre is in another city


# The caller. session_id is set for web logins and None for MCP API tokens.
@dataclass(frozen=True)
class CurrentUser:
    id: UUID
    session_id: UUID | None


# Check the city, default the address to the city centre, and clean up the allergen names.
def resolve_profile_fields(p: ProfileIn) -> dict:
    city = normalize_city(p.city)
    if (p.lat is None) != (p.lng is None):
        raise AppError("INVALID_ADDRESS", "Give both lat and lng, or neither", 422)
    lat, lng = (p.lat, p.lng) if p.lat is not None else CITY_CENTERS[city]
    if haversine_km(lat, lng, *CITY_CENTERS[city]) > MAX_KM_FROM_CITY:
        raise AppError("INVALID_ADDRESS", f"That location is not in {city}. Pick the city you are in.", 422)
    return {
        "name": p.name,
        "address_text": p.address_text or f"{city} city centre",
        "lat": lat, "lng": lng, "city": city,
        "diet": p.diet,
        "allergens": normalize_allergens(p.allergens),
        "default_budget": p.default_budget,
    }


# Create the user and their profile (inside the caller's transaction).
# A password (already hashed), a Google account (google_sub), or both. Google-only users have no password.
async def create_user(conn: asyncpg.Connection, email: str, password_hash: str | None, profile: ProfileIn,
                      google_sub: str | None = None, verified: bool = False) -> UUID:
    fields = resolve_profile_fields(profile)
    try:
        user_id = await conn.fetchval(
            "INSERT INTO users (email, password_hash, google_sub, email_verified_at) "
            "VALUES ($1, $2, $3, CASE WHEN $4 THEN now() END) RETURNING id",
            email.lower(), password_hash, google_sub, verified,
        )
    except asyncpg.UniqueViolationError:
        log.info("signup refused: %s already has an account", mask_email(email))
        raise AppError("EMAIL_TAKEN", "An account with this email already exists", 409) from None
    log.info("user=%s created (%s): diet=%s allergens=%s city=%s budget=₹%d", short_id(user_id), "google" if google_sub else "password", fields["diet"],
             fields["allergens"] or "none", fields["city"], fields["default_budget"])

    await conn.execute(
        """INSERT INTO profiles (user_id, name, address_text, lat, lng, city, diet, allergens, default_budget)
           VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9)""",
        user_id, fields["name"], fields["address_text"], fields["lat"], fields["lng"], fields["city"],
        fields["diet"], fields["allergens"], fields["default_budget"],
    )
    return user_id


# Start a web session: a sessions row, plus a signed token that points to it.
async def new_session(conn: asyncpg.Connection, user_id: UUID) -> SessionOut:
    s = settings()
    session_id = uuid4()
    token, expires = encode_session_jwt(s.jwt_secret, user_id, session_id, s.jwt_ttl_minutes)
    await conn.execute(
        "INSERT INTO sessions (id, user_id, expires_at) VALUES ($1, $2, $3)", session_id, user_id, expires
    )
    # Signing in during the retention period brings a deleted account back.
    restored = await conn.fetchval("UPDATE users SET deletion_requested_at = NULL "
                                   "WHERE id = $1 AND deletion_requested_at IS NOT NULL RETURNING true", user_id)
    if restored:
        log.info("user=%s signed in again: account deletion cancelled", short_id(user_id))
    return SessionOut(token=token, expires_at=expires, restored=bool(restored))


# Sign the user out everywhere: every web session and every MCP token stops working.
async def end_all_access(conn: asyncpg.Connection, user_id: UUID) -> None:
    await conn.execute("UPDATE sessions SET revoked_at = now() WHERE user_id = $1 AND revoked_at IS NULL", user_id)
    await conn.execute("UPDATE api_tokens SET revoked_at = now() WHERE user_id = $1 AND revoked_at IS NULL", user_id)


# With REQUIRE_EMAIL_VERIFICATION on: refuse until the user confirmed their address. Otherwise does nothing.
async def require_verified_email(user_id: UUID) -> None:
    if settings().require_email_verification and not await database.pool().fetchval(
            "SELECT email_verified_at IS NOT NULL FROM users WHERE id = $1", user_id):
        raise AppError("EMAIL_NOT_VERIFIED", "Please confirm your email address first: open the link we sent you.", 403)


# Create the account and log the user straight in.
async def signup(email: str, password: str, profile: ProfileIn) -> SessionOut:
    password_hash = await hash_password_async(password)  # before the transaction: don't hold a connection
    async with database.transaction() as conn:
        user_id = await create_user(conn, email, password_hash, profile)
        session = await new_session(conn, user_id)
    await email_links.send_verification(user_id, email.lower())
    return session


# Same error for an unknown email and a wrong password, so nobody can probe which emails exist.
async def login(email: str, password: str) -> SessionOut:
    row = await database.pool().fetchrow("SELECT id, password_hash FROM users WHERE email = $1", email.lower())
    # Google-only accounts have no password: same answer as a wrong one.
    if not await verify_password_async(row["password_hash"] if row else None, password):
        log.warning("login FAILED for %s", mask_email(email))
        raise AppError("INVALID_CREDENTIALS", "Email or password is incorrect", 401)
    log.info("user=%s logged in", short_id(row["id"]))
    async with database.transaction() as conn:
        return await new_session(conn, row["id"])


# Logout really revokes the session, so the same token stops working.
async def logout(user: CurrentUser) -> None:
    if user.session_id is not None:
        log.info("user=%s logged out", short_id(user.id))
        await database.pool().execute(
            "UPDATE sessions SET revoked_at = now() WHERE id = $1 AND user_id = $2 AND revoked_at IS NULL",
            user.session_id, user.id,
        )


# Turn a bearer token (an MCP API token or a web login JWT) into the user, or None.
async def authenticate(token: str | None) -> CurrentUser | None:
    if not token:
        return None

    # MCP API tokens: look up the hash, and record that it was used.
    if token.startswith(API_TOKEN_PREFIX):
        user_id = await database.pool().fetchval(
            """UPDATE api_tokens SET last_used_at = now()
               WHERE token_hash = $1 AND revoked_at IS NULL RETURNING user_id""",
            hash_token(token),
        )
        return CurrentUser(user_id, None) if user_id else None

    # Web logins: the JWT must be valid AND its session must still be alive (not logged out, not expired).
    decoded = decode_session_jwt(settings().jwt_secret, token)
    if decoded is None:
        return None
    user_id, session_id = decoded
    alive = await database.pool().fetchval(
        "SELECT 1 FROM sessions WHERE id = $1 AND user_id = $2 AND revoked_at IS NULL AND expires_at > now()",
        session_id, user_id,
    )
    return CurrentUser(user_id, session_id) if alive else None


# "Authorization: Bearer abc" -> "abc"
def bearer_token(request: Request) -> str | None:
    header = request.headers.get("authorization", "")
    scheme, _, value = header.partition(" ")
    return value.strip() if scheme.lower() == "bearer" and value.strip() else None


# FastAPI dependency: every protected route gets the verified user, or a 401.
async def current_user(request: Request) -> CurrentUser:
    user = await authenticate(bearer_token(request))
    if user is None:
        raise unauthorized()
    request.state.user_id = user.id  # so error log lines can say whose request it was
    return user


# FastAPI dependency for account settings (profile, tokens): only a web login may change them. An MCP token given to
# an AI app must not be able to change the delivery address or allergies, or make itself more tokens.
async def web_user(user: CurrentUser = Depends(current_user)) -> CurrentUser:
    if user.session_id is None:
        raise AppError("WEB_LOGIN_REQUIRED", "Sign in to the Twiggy web app to do this; an MCP token can't.", 403)
    return user


# The caller's IP address (for rate limiting). Behind a host that puts the real address in its own header
# (CLIENT_IP_HEADER), use that: X-Forwarded-For can be faked by the caller.
def client_ip(request: Request) -> str:
    header = settings().client_ip_header
    if header and request.headers.get(header):
        return request.headers[header].strip()
    return request.client.host if request.client else "unknown"


# ---------- HTTP routes ----------

router = APIRouter(prefix="/auth", tags=["auth"])


# POST /api/auth/signup
@router.post("/signup", response_model=SessionOut, status_code=201)
async def signup_route(body: SignupIn, request: Request) -> SessionOut:
    rate_limit.check(f"signup:{client_ip(request)}", limit=20)
    profile = ProfileIn(**body.model_dump(exclude={"email", "password"}))
    return await signup(body.email, body.password, profile)


# POST /api/auth/login
@router.post("/login", response_model=SessionOut)
async def login_route(body: LoginIn, request: Request) -> SessionOut:
    rate_limit.check(f"login:{client_ip(request)}", limit=20)
    rate_limit.check(f"login-email:{body.email.lower()}", limit=10)  # guessing one account from many addresses
    return await login(body.email, body.password)


# POST /api/auth/logout
@router.post("/logout", status_code=204)
async def logout_route(user: CurrentUser = Depends(current_user)) -> None:
    await logout(user)
