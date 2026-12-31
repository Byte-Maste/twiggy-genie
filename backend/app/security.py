# Security helpers: password hashing (argon2id), login tokens (JWT), MCP tokens and confirmation ids.

import asyncio
import hashlib
import secrets
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from uuid import UUID

import jwt
from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError

API_TOKEN_PREFIX = "twg_"
password_hasher = PasswordHasher()
# argon2 is slow on purpose (about 0.1s and 64 MB each), so it runs in these threads, never on the event loop.
# Only two at once: more could use up a small server's memory.
_password_threads = ThreadPoolExecutor(max_workers=2, thread_name_prefix="argon2")


# Hash a password with argon2id before storing it.
def hash_password(password: str) -> str:
    return password_hasher.hash(password)


# Check a password against its stored hash.
def verify_password(password_hash: str, password: str) -> bool:
    try:
        return password_hasher.verify(password_hash, password)
    except (VerificationError, InvalidHashError):
        return False


# Hash a password without blocking the event loop.
async def hash_password_async(password: str) -> str:
    return await asyncio.get_running_loop().run_in_executor(_password_threads, hash_password, password)


# Check a password without blocking the event loop. No stored hash (unknown email, Google-only account) still does
# the same amount of work, so the response time doesn't reveal which emails exist.
async def verify_password_async(password_hash: str | None, password: str) -> bool:
    loop = asyncio.get_running_loop()
    if password_hash is None:
        await loop.run_in_executor(_password_threads, hash_password, password)
        return False
    return await loop.run_in_executor(_password_threads, verify_password, password_hash, password)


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
