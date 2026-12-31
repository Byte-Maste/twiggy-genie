# API tokens: the bearer tokens MCP clients use. Random, shown once, stored only as a SHA-256 hash.

from uuid import UUID

import asyncpg
from fastapi import APIRouter, Depends

from app import database
from app.auth import CurrentUser, require_verified_email, web_user
from app.errors import not_found
from app.schemas import TokenCreatedOut, TokenCreateIn, TokenOut
from app.security import hash_token, new_api_token


# Make a new token. The plain token is returned here and never again.
async def create_token(user_id: UUID, label: str, conn: asyncpg.Connection | None = None) -> TokenCreatedOut:
    token = new_api_token()
    executor = conn or database.pool()
    token_id = await executor.fetchval(
        "INSERT INTO api_tokens (user_id, token_hash, label) VALUES ($1, $2, $3) RETURNING id",
        user_id, hash_token(token), label,
    )
    return TokenCreatedOut(id=str(token_id), label=label, token=token)


# The user's tokens, newest first (labels and dates only, never the token itself).
async def list_tokens(user_id: UUID) -> list[TokenOut]:
    rows = await database.pool().fetch(
        """SELECT id, label, created_at, last_used_at, revoked_at FROM api_tokens
           WHERE user_id = $1 ORDER BY created_at DESC""",
        user_id,
    )
    return [
        TokenOut(id=str(r["id"]), label=r["label"], created_at=r["created_at"],
                 last_used_at=r["last_used_at"], revoked=r["revoked_at"] is not None)
        for r in rows
    ]


# Revoke one of the user's own tokens. Someone else's token id looks the same as a missing one.
async def revoke_token(user_id: UUID, token_id: str) -> None:
    try:
        tid = UUID(token_id)
    except ValueError:
        raise not_found("Token") from None
    done = await database.pool().fetchval(
        "UPDATE api_tokens SET revoked_at = now() WHERE id = $1 AND user_id = $2 AND revoked_at IS NULL RETURNING 1",
        tid, user_id,
    )
    if not done:
        raise not_found("Token")


# ---------- HTTP routes ----------
# web_user: an MCP token can't make, list or revoke tokens.

router = APIRouter(prefix="/me/tokens", tags=["tokens"])


# POST /api/me/tokens
@router.post("", response_model=TokenCreatedOut, status_code=201)
async def create_token_route(body: TokenCreateIn, user: CurrentUser = Depends(web_user)) -> TokenCreatedOut:
    await require_verified_email(user.id)
    return await create_token(user.id, body.label)


# GET /api/me/tokens
@router.get("", response_model=list[TokenOut])
async def list_tokens_route(user: CurrentUser = Depends(web_user)) -> list[TokenOut]:
    return await list_tokens(user.id)


# DELETE /api/me/tokens/{token_id}
@router.delete("/{token_id}", status_code=204)
async def revoke_token_route(token_id: str, user: CurrentUser = Depends(web_user)) -> None:
    await revoke_token(user.id, token_id)
