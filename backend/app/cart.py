# Cart: one active cart per user, holding dishes from one restaurant. Every change re-checks the safety rules.

import hashlib
from dataclasses import dataclass
from uuid import UUID

import asyncpg
from fastapi import APIRouter, Depends

from app import database, safety_rules
from app.auth import CurrentUser, current_user
from app.catalog import Dish, Restaurant, RestaurantStatus, dish_violations, load_dish, load_restaurant, status_for
from app.delivery_time import eta_minutes
from app.errors import AppError, not_found
from app.profile import get_profile, with_avoided
from app.schemas import Cart, CartAddIn, CartLine, CartQtyIn, ProfileOut

MAX_QTY = 20


# What's in the cart right now.
@dataclass
class CartState:
    cart_id: UUID
    restaurant: Restaurant | None
    lines: list[tuple[Dish, int]]  # (dish, qty)


# The cart checked against the safety rules, with totals and ETA.
@dataclass
class Evaluation:
    verdict: safety_rules.CartVerdict
    status: RestaurantStatus | None
    eta: int | None


# Turn safety-rule violations into one error. Allergen and diet come first, then closed, then range.
def raise_for_violations(violations: list[safety_rules.Violation], st: RestaurantStatus | None = None) -> None:
    if not violations:
        return
    codes = {v.code for v in violations}
    reasons = [v.message for v in violations]

    if codes & {"ALLERGEN", "DIET"}:
        hard = [v.message for v in violations if v.code in ("ALLERGEN", "DIET")]
        raise AppError("POLICY_VIOLATION", "; ".join(hard), 422, {"reasons": reasons})

    if "RESTAURANT_CLOSED" in codes:
        opens_at = st.opens_at if st else None
        when = f" It opens at {opens_at}." if opens_at else ""
        raise AppError("RESTAURANT_CLOSED", "The restaurant is closed right now and can't take orders." + when,
                       409, {"opens_at": opens_at})

    raise AppError("NOT_DELIVERABLE", "; ".join(reasons), 422, {"reasons": reasons})


# Get (or create) the user's cart, and lock its row until the transaction ends,
# so two requests can't change the same cart at the same time.
async def lock_cart(conn: asyncpg.Connection, user_id: UUID) -> tuple[UUID, str | None]:
    row = await conn.fetchrow(
        """INSERT INTO carts (user_id) VALUES ($1)
           ON CONFLICT (user_id) DO UPDATE SET user_id = EXCLUDED.user_id
           RETURNING id, restaurant_id""",
        user_id,
    )
    return row["id"], row["restaurant_id"]


# Lock the cart and read its dishes.
async def load_state(conn: asyncpg.Connection, user_id: UUID) -> CartState:
    cart_id, restaurant_id = await lock_cart(conn, user_id)
    rows = await conn.fetch(
        """SELECT d.id, d.restaurant_id, d.name, d.veg_type, d.jain_friendly, d.spice_level, d.allergens,
                  d.price, d.prep_minutes, d.rating, ci.qty
           FROM cart_items ci JOIN dishes d ON d.id = ci.dish_id
           WHERE ci.cart_id = $1 ORDER BY ci.added_at, d.id""",
        cart_id,
    )
    lines = []
    for row in rows:
        data = dict(row)
        qty = data.pop("qty")
        data["rating"] = float(data["rating"])
        data["allergens"] = list(data["allergens"])
        lines.append((Dish(**data), qty))
    restaurant = await load_restaurant(restaurant_id, conn) if restaurant_id and lines else None
    return CartState(cart_id, restaurant, lines)


# The cart's dishes in the shape the API returns.
def cart_lines(lines: list[tuple[Dish, int]]) -> list[CartLine]:
    return [
        CartLine(dish_id=d.id, name=d.name, qty=q, unit_price=d.price, line_total=d.price * q,
                 veg_type=d.veg_type, spice_level=d.spice_level, allergens=d.allergens)
        for d, q in lines
    ]


# A fingerprint of exactly what would be ordered and where it would go.
# preview_order saves it; place_order refuses if it changed since.
def cart_hash(state: CartState, profile: ProfileOut) -> str:
    parts = [state.restaurant.id if state.restaurant else "-"]
    parts += sorted(f"{d.id}:{q}:{d.price}" for d, q in state.lines)
    parts += [profile.address_text, f"{profile.lat:.6f},{profile.lng:.6f}"]
    return hashlib.sha256("|".join(parts).encode()).hexdigest()


# Run the safety rules on the whole cart and work out the ETA (slowest dish + travel).
def evaluate(state: CartState, profile: ProfileOut) -> Evaluation:
    st = status_for(state.restaurant, profile) if state.restaurant else None
    verdict = safety_rules.evaluate_cart(
        profile.diet, profile.allergens,
        [(d, q, d.price) for d, q in state.lines],
        restaurant_open=st.open_now if st else True,
        deliverable=st.deliverable if st else True,
        budget=profile.default_budget,
    )
    eta = None
    if st and state.lines:
        eta = eta_minutes(max(d.prep_minutes for d, _q in state.lines), st.distance_km)
    return Evaluation(verdict, st, eta)


# The whole cart for the API: lines, totals, ETA and any warnings.
def to_cart(state: CartState, profile: ProfileOut) -> Cart:
    ev = evaluate(state, profile)
    warnings = list(ev.verdict.warnings) + [v.message for v in ev.verdict.violations]
    return Cart(
        restaurant_id=state.restaurant.id if state.restaurant else None,
        restaurant_name=state.restaurant.name if state.restaurant else None,
        items=cart_lines(state.lines),
        subtotal=ev.verdict.subtotal, delivery_fee=ev.verdict.delivery_fee, total=ev.verdict.total,
        eta_minutes=ev.eta, warnings=warnings,
    )


# Read the cart (locked briefly so the totals are consistent).
async def view(user_id: UUID) -> Cart:
    async with database.transaction() as conn:
        profile = await get_profile(user_id, conn)
        return to_cart(await load_state(conn, user_id), profile)


# Add a dish. Refused if it breaks the user's diet or allergens (the profile's, plus any to avoid just now), or the
# restaurant is closed or too far.
async def add_item(user_id: UUID, dish_id: str, qty: int = 1, replace_cart: bool = False,
                   avoid_allergens: list[str] | None = None) -> Cart:
    if not 1 <= qty <= MAX_QTY:
        raise AppError("INVALID_QTY", f"Quantity must be between 1 and {MAX_QTY}", 422)

    async with database.transaction() as conn:
        profile = with_avoided(await get_profile(user_id, conn), avoid_allergens)
        dish = await load_dish(dish_id, conn)
        restaurant = await load_restaurant(dish.restaurant_id, conn)
        st = status_for(restaurant, profile)
        raise_for_violations(dish_violations(profile, dish, st), st)

        # A cart holds one restaurant. Switching needs replace_cart=true.
        state = await load_state(conn, user_id)
        if state.lines and state.restaurant and state.restaurant.id != restaurant.id:
            if not replace_cart:
                raise AppError(
                    "CART_RESTAURANT_CONFLICT",
                    f"Your cart has items from {state.restaurant.name}. Pass replace_cart=true to start a new "
                    f"cart from {restaurant.name}.", 409,
                )
            await conn.execute("DELETE FROM cart_items WHERE cart_id = $1", state.cart_id)
            state.lines = []

        current = next((q for d, q in state.lines if d.id == dish.id), 0)
        if current + qty > MAX_QTY:
            raise AppError("INVALID_QTY", f"At most {MAX_QTY} of one dish", 422)

        await conn.execute(
            """INSERT INTO cart_items (cart_id, dish_id, qty) VALUES ($1, $2, $3)
               ON CONFLICT (cart_id, dish_id) DO UPDATE SET qty = cart_items.qty + EXCLUDED.qty""",
            state.cart_id, dish.id, qty,
        )
        await conn.execute("UPDATE carts SET restaurant_id = $2, updated_at = now() WHERE id = $1",
                           state.cart_id, restaurant.id)
        return to_cart(await load_state(conn, user_id), profile)


# Set the quantity of a dish already in the cart ("make it two"). 0 removes it.
async def set_qty(user_id: UUID, dish_id: str, qty: int) -> Cart:
    if not 0 <= qty <= MAX_QTY:
        raise AppError("INVALID_QTY", f"Quantity must be between 0 and {MAX_QTY}", 422)

    async with database.transaction() as conn:
        profile = await get_profile(user_id, conn)
        state = await load_state(conn, user_id)
        line = next(((d, q) for d, q in state.lines if d.id == dish_id), None)
        if line is None:
            raise not_found("Cart item")
        dish, current = line

        if qty == 0:
            await conn.execute("DELETE FROM cart_items WHERE cart_id = $1 AND dish_id = $2", state.cart_id, dish_id)
        else:
            # Asking for more is checked like a fresh add (the profile or opening status may have changed).
            if qty > current and state.restaurant:
                st = status_for(state.restaurant, profile)
                raise_for_violations(dish_violations(profile, dish, st), st)
            await conn.execute("UPDATE cart_items SET qty = $3 WHERE cart_id = $1 AND dish_id = $2",
                               state.cart_id, dish_id, qty)

        await forget_restaurant_if_empty(conn, state.cart_id)
        return to_cart(await load_state(conn, user_id), profile)


# Empty the cart.
async def clear(user_id: UUID) -> Cart:
    async with database.transaction() as conn:
        profile = await get_profile(user_id, conn)
        cart_id, _ = await lock_cart(conn, user_id)
        await conn.execute("DELETE FROM cart_items WHERE cart_id = $1", cart_id)
        await conn.execute("UPDATE carts SET restaurant_id = NULL, updated_at = now() WHERE id = $1", cart_id)
        return to_cart(await load_state(conn, user_id), profile)


# An empty cart belongs to no restaurant, so the next dish can come from anywhere.
async def forget_restaurant_if_empty(conn: asyncpg.Connection, cart_id: UUID) -> None:
    await conn.execute(
        """UPDATE carts SET restaurant_id = NULL, updated_at = now()
           WHERE id = $1 AND NOT EXISTS (SELECT 1 FROM cart_items WHERE cart_id = $1)""",
        cart_id,
    )


# ---------- HTTP routes ----------

router = APIRouter(prefix="/cart", tags=["cart"])


# GET /api/cart
@router.get("", response_model=Cart)
async def view_route(user: CurrentUser = Depends(current_user)) -> Cart:
    return await view(user.id)


# POST /api/cart/items
@router.post("/items", response_model=Cart)
async def add_route(body: CartAddIn, user: CurrentUser = Depends(current_user)) -> Cart:
    return await add_item(user.id, body.dish_id, body.qty, body.replace_cart)


# PUT /api/cart/items/{dish_id}
@router.put("/items/{dish_id}", response_model=Cart)
async def set_qty_route(dish_id: str, body: CartQtyIn, user: CurrentUser = Depends(current_user)) -> Cart:
    return await set_qty(user.id, dish_id, body.qty)


# DELETE /api/cart/items/{dish_id}
@router.delete("/items/{dish_id}", response_model=Cart)
async def remove_route(dish_id: str, user: CurrentUser = Depends(current_user)) -> Cart:
    return await set_qty(user.id, dish_id, 0)


# DELETE /api/cart
@router.delete("", response_model=Cart)
async def clear_route(user: CurrentUser = Depends(current_user)) -> Cart:
    return await clear(user.id)
