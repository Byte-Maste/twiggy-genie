# Auth: sign-up, login, logout, and working out who is calling.
# A user's identity only ever comes from a verified token, never from a request body.

import logging
from dataclasses import dataclass
from uuid import UUID, uuid4

import asyncpg
from fastapi import APIRouter, Depends, Request

from app import database, rate_limit
from app.allergens import normalize as normalize_allergens
from app.cities import CITY_CENTERS, normalize_city
from app.config import settings
from app.errors import AppError, unauthorized
from app.logging_config import mask_email, short_id
from app.schemas import LoginIn, ProfileIn, SessionOut, SignupIn
from app.security import (
    API_TOKEN_PREFIX, decode_session_jwt, encode_session_jwt, hash_password, hash_token, verify_password,
)

log = logging.getLogger("twiggy.auth")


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
    return {
        "name": p.name,
        "address_text": p.address_text or f"{city} city centre",
        "lat": lat, "lng": lng, "city": city,
        "diet": p.diet,
        "allergens": normalize_allergens(p.allergens),
        "default_budget": p.default_budget,
    }


# Create the user and their profile (inside the caller's transaction).
# A password, a Google account (google_sub), or both. Google-only users have no password.
async def create_user(conn: asyncpg.Connection, email: str, password: str | None, profile: ProfileIn,
                      google_sub: str | None = None) -> UUID:
    fields = resolve_profile_fields(profile)
    try:
        user_id = await conn.fetchval(
            "INSERT INTO users (email, password_hash, google_sub) VALUES ($1, $2, $3) RETURNING id",
            email.lower(), hash_password(password) if password else None, google_sub,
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
    return SessionOut(token=token, expires_at=expires)


# Create the account and log the user straight in.
async def signup(email: str, password: str, profile: ProfileIn) -> SessionOut:
    async with database.transaction() as conn:
        user_id = await create_user(conn, email, password, profile)
        return await new_session(conn, user_id)


# Same error for an unknown email and a wrong password, so nobody can probe which emails exist.
async def login(email: str, password: str) -> SessionOut:
    async with database.transaction() as conn:
        row = await conn.fetchrow("SELECT id, password_hash FROM users WHERE email = $1", email.lower())
        # Google-only accounts have no password: same answer as a wrong one.
        if row is None or row["password_hash"] is None or not verify_password(row["password_hash"], password):
            log.warning("login FAILED for %s", mask_email(email))
            raise AppError("INVALID_CREDENTIALS", "Email or password is incorrect", 401)
        log.info("user=%s logged in", short_id(row["id"]))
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


# The caller's IP address (for rate limiting).
def client_ip(request: Request) -> str:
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
    return await login(body.email, body.password)


# POST /api/auth/logout
@router.post("/logout", status_code=204)
async def logout_route(user: CurrentUser = Depends(current_user)) -> None:
    await logout(user)
