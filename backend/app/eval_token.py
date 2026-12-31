# Eval token: POST /api/eval/token, the judges' contract.
# Body {"diet", "allergens", "city", "budget"} -> a brand new user with that profile -> {"token": "..."}.
# The token works as the MCP bearer token.

import logging
import secrets
from uuid import uuid4

from fastapi import APIRouter, Request

from app import database, rate_limit
from app.api_tokens import create_token
from app.auth import client_ip, create_user
from app.config import settings
from app.errors import not_found
from app.logging_config import short_id
from app.schemas import EvalTokenIn, EvalTokenOut, ProfileIn
from app.security import hash_password_async

router = APIRouter(prefix="/eval", tags=["eval"])
log = logging.getLogger("twiggy.auth")


# POST /api/eval/token: a fresh user with this profile, and its MCP token, created in one transaction.
@router.post("/token", response_model=EvalTokenOut)
async def eval_token(body: EvalTokenIn, request: Request) -> EvalTokenOut:
    if not settings().eval_token_enabled:
        raise not_found("Endpoint")
    rate_limit.check(f"eval:{client_ip(request)}", limit=300)

    profile = ProfileIn(
        name="Eval user", city=body.city, diet=body.diet,
        allergens=body.allergens, default_budget=body.budget,
    )

    # A throwaway email and password: nobody logs in as this user, they only use the token.
    password_hash = await hash_password_async(secrets.token_urlsafe(24))
    async with database.transaction() as conn:
        user_id = await create_user(
            conn, f"eval+{uuid4().hex}@eval.twiggy.local", password_hash, profile, verified=True
        )
        created = await create_token(user_id, "eval", conn)
    log.info("user=%s eval token issued (from %s)", short_id(user_id), client_ip(request))
    return EvalTokenOut(token=created.token)
