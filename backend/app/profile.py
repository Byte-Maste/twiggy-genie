# Profile: the user's address, diet, allergens and default budget.

from uuid import UUID

import asyncpg
from fastapi import APIRouter, Depends

from app import database
from app.auth import CurrentUser, current_user, resolve_profile_fields
from app.errors import not_found
from app.schemas import ProfileIn, ProfileOut

PROFILE_COLUMNS = "name, address_text, lat, lng, city, diet, allergens, default_budget"


# Read the profile. Pass `conn` to read inside an open transaction.
async def get_profile(user_id: UUID, conn: asyncpg.Connection | None = None) -> ProfileOut:
    executor = conn or database.pool()
    row = await executor.fetchrow(f"SELECT {PROFILE_COLUMNS} FROM profiles WHERE user_id = $1", user_id)
    if row is None:
        raise not_found("Profile")
    return ProfileOut(**dict(row))


# Replace the profile. Only the user themselves can do this, through REST (no MCP tool changes it).
async def update_profile(user_id: UUID, body: ProfileIn) -> ProfileOut:
    f = resolve_profile_fields(body)
    row = await database.pool().fetchrow(
        f"""UPDATE profiles SET name=$2, address_text=$3, lat=$4, lng=$5, city=$6, diet=$7,
                allergens=$8, default_budget=$9, updated_at=now()
            WHERE user_id = $1 RETURNING {PROFILE_COLUMNS}""",
        user_id, f["name"], f["address_text"], f["lat"], f["lng"], f["city"], f["diet"],
        f["allergens"], f["default_budget"],
    )
    if row is None:
        raise not_found("Profile")
    return ProfileOut(**dict(row))


# ---------- HTTP routes ----------

router = APIRouter(prefix="/me", tags=["profile"])


# GET /api/me/profile
@router.get("/profile", response_model=ProfileOut)
async def get_profile_route(user: CurrentUser = Depends(current_user)) -> ProfileOut:
    return await get_profile(user.id)


# PUT /api/me/profile
@router.put("/profile", response_model=ProfileOut)
async def update_profile_route(body: ProfileIn, user: CurrentUser = Depends(current_user)) -> ProfileOut:
    return await update_profile(user.id, body)
