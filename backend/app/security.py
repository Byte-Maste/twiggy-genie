# Security helpers: password hashing (argon2id), login tokens (JWT), MCP tokens and confirmation ids.

import hashlib
import secrets
from datetime import datetime, timedelta, timezone
from uuid import UUID

import jwt
from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError

API_TOKEN_PREFIX = "twg_"
password_hasher = PasswordHasher()


# Hash a password with argon2id before storing it.
def hash_password(password: str) -> str:
    return password_hasher.hash(password)


# Check a password against its stored hash.
def verify_password(password_hash: str, password: str) -> bool:
    try:
        return password_hasher.verify(password_hash, password)
    except (VerificationError, InvalidHashError):
        return False


# A new MCP token, e.g. "twg_3f9...". Only its hash is ever stored.
def new_api_token() -> str:
    return API_TOKEN_PREFIX + secrets.token_urlsafe(32)


# Tokens are stored as their SHA-256 hash, never as plain text.
def hash_token(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


# A random, unguessable id for preview_order, e.g. "cnf_Xy12...".
def new_confirmation_id() -> str:
    return "cnf_" + secrets.token_urlsafe(16)


# A signed login token that carries the user id and the session id.
def encode_session_jwt(secret: str, user_id: UUID, session_id: UUID, ttl_minutes: int) -> tuple[str, datetime]:
    expires = datetime.now(timezone.utc) + timedelta(minutes=ttl_minutes)
    token = jwt.encode({"sub": str(user_id), "sid": str(session_id), "exp": expires}, secret, algorithm="HS256")
    return token, expires


# Check the signature and expiry, then return (user_id, session_id), or None if the token is bad.
def decode_session_jwt(secret: str, token: str) -> tuple[UUID, UUID] | None:
    try:
        claims = jwt.decode(token, secret, algorithms=["HS256"], options={"require": ["sub", "sid", "exp"]})
        return UUID(claims["sub"]), UUID(claims["sid"])
    except (jwt.PyJWTError, ValueError, KeyError):
        return None
