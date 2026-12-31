# Orders: preview, place, track and cancel.
# place_order only works with a confirmation id from preview_order that belongs to this user,
# hasn't expired, hasn't been used, and still matches the cart. All of it is checked in ONE
# transaction with the preview row locked, so two requests can never place the same order.

import asyncio
import json
import logging
import math
from datetime import datetime, timedelta, timezone
from uuid import UUID

import asyncpg
from fastapi import APIRouter, Depends, Query
from sse_starlette.sse import EventSourceResponse

from app import database, order_events
from app.auth import CurrentUser, current_user, require_verified_email
from app.cart import CartState, Evaluation, cart_hash, cart_lines, evaluate, load_state, raise_for_violations
from app.catalog import dish_violations, load_dish, load_restaurant, status_for
from app.config import settings
from app.errors import AppError, not_found
from app.logging_config import short_id
from app.profile import get_profile, with_avoided
from app.safety_rules import HIGH_VALUE_THRESHOLD
from app.schemas import (
    CartLine, OrderEvent, OrderHistory, OrderOut, PlaceOrderIn, Preview, ProfileOut, RecentOrder, Tracking, UsualDish,
)
from app.security import new_confirmation_id

ACTIVE = ("PLACED", "ACCEPTED", "PREPARING", "OUT_FOR_DELIVERY")
CANCELLABLE = ("PLACED", "ACCEPTED")
FINISHED = {"DELIVERED", "CANCELLED"}
log = logging.getLogger("twiggy.orders")

ORDER_SELECT = """SELECT o.*, r.name AS restaurant_name FROM orders o
                  JOIN restaurants r ON r.id = o.restaurant_id"""


# A bad id string gets the same answer as a missing order.
def parse_uuid(value: str, what: str) -> UUID:
    try:
        return UUID(value)
    except (ValueError, TypeError, AttributeError):
        raise not_found(what) from None


# ---------- preview ----------

# Everything the order will contain, frozen at preview time.
def build_snapshot(state: CartState, ev: Evaluation, profile: ProfileOut) -> dict:
    v = ev.verdict
    return {
        "restaurant_id": state.restaurant.id, "restaurant_name": state.restaurant.name,
        "items": [line.model_dump() for line in cart_lines(state.lines)],
        "subtotal": v.subtotal, "delivery_fee": v.delivery_fee, "total": v.total,
        "eta_minutes": ev.eta,
        "prep_minutes": max(d.prep_minutes for d, _q in state.lines),
        "travel_minutes": ev.status.travel_minutes,
        "address": {"text": profile.address_text, "lat": profile.lat, "lng": profile.lng},
    }


# The instruction the assistant gets back with every preview.
def preview_message(ev: Evaluation, profile: ProfileOut) -> str:
    minutes = settings().preview_ttl_seconds // 60
    message = (f"Show this summary to the user and ask them to confirm. Call place_order with this "
               f"confirmation_id only after the user explicitly says yes. It expires in {minutes} minutes "
               f"and works once.")
    if ev.verdict.requires_high_value_confirm:
        message += (f" The total is above ₹{HIGH_VALUE_THRESHOLD}: ask the user a second, separate time, and "
                    f"only then call place_order with acknowledge_high_value=true.")
    if ev.verdict.over_budget:
        message += f" Note: this is above the user's budget of ₹{profile.default_budget}."
    return message


# Check the cart (also against any allergens to avoid just now) and hand out a single-use confirmation id.
async def preview(user_id: UUID, avoid_allergens: list[str] | None = None) -> Preview:
    async with database.transaction() as conn:
        profile = with_avoided(await get_profile(user_id, conn), avoid_allergens)
        state = await load_state(conn, user_id)
        if not state.lines or state.restaurant is None:
            raise AppError("CART_EMPTY", "The cart is empty. Add dishes before previewing.", 409)
        ev = evaluate(state, profile)
        raise_for_violations(ev.verdict.violations, ev.status)

        # The database is the only clock for confirmations: expiry is set (and later checked) with its now().
        confirmation_id = new_confirmation_id()
        expires_at = await conn.fetchval(
            """INSERT INTO order_previews (id, user_id, cart_hash, snapshot, total, high_value, expires_at)
               VALUES ($1, $2, $3, $4, $5, $6, now() + make_interval(secs => $7))
               RETURNING expires_at""",
            confirmation_id, user_id, cart_hash(state, profile), build_snapshot(state, ev, profile),
            ev.verdict.total, ev.verdict.requires_high_value_confirm, float(settings().preview_ttl_seconds),
        )

    v = ev.verdict
    log.info("user=%s preview restaurant=%s total=₹%d items=%d%s", short_id(user_id), state.restaurant.id, v.total,
             len(state.lines), " HIGH-VALUE" if v.requires_high_value_confirm else "")
    return Preview(
        confirmation_id=confirmation_id, expires_at=expires_at,
        restaurant_id=state.restaurant.id, restaurant_name=state.restaurant.name, items=cart_lines(state.lines),
        subtotal=v.subtotal, delivery_fee=v.delivery_fee, total=v.total, eta_minutes=ev.eta,
        address=profile.address_text, requires_high_value_confirmation=v.requires_high_value_confirm,
        over_budget=v.over_budget, message=preview_message(ev, profile),
    )


# ---------- place ----------

# Lock the preview row and check it: owned by this user, not used, not expired.
async def claim_confirmation(conn: asyncpg.Connection, user_id: UUID, confirmation_id: str) -> asyncpg.Record:
    p = await conn.fetchrow(
        """SELECT *, expires_at <= now() AS expired FROM order_previews
           WHERE id = $1 AND user_id = $2 FOR UPDATE""",
        confirmation_id, user_id,
    )
    if p is None:  # unknown, or someone else's: the same answer
        log.warning("user=%s place_order REJECTED: unknown confirmation id", short_id(user_id))
        raise AppError("INVALID_CONFIRMATION",
                       "Unknown confirmation_id. Call preview_order and show it to the user first.", 404)
    if p["used_at"] is not None:
        log.warning("user=%s place_order REJECTED: confirmation id already used", short_id(user_id))
        raise AppError("CONFIRMATION_USED", "This confirmation_id was already used.", 409)
    if p["expired"]:
        log.warning("user=%s place_order REJECTED: confirmation id expired", short_id(user_id))
        raise AppError("CONFIRMATION_EXPIRED", "This confirmation_id has expired. Call preview_order again.", 410)
    return p


# The cart must be exactly what the user saw, and still pass the safety rules now.
def check_cart_still_matches(p: asyncpg.Record, state: CartState, profile: ProfileOut) -> None:
    if not state.lines or cart_hash(state, profile) != p["cart_hash"]:
        log.warning("user=%s place_order REJECTED: cart or address changed after the preview", short_id(p["user_id"]))
        raise AppError("CART_CHANGED_REPREVIEW",
                       "The cart or address changed after the preview. Call preview_order again "
                       "and confirm with the user.", 409)
    ev = evaluate(state, profile)  # the profile or the opening status may have changed since
    raise_for_violations(ev.verdict.violations, ev.status)


# Above ₹2,000: must the user still be asked a second time? Yes, until place_order has said so once for this preview
# (that's remembered here) AND the caller then acknowledges it. Acknowledging on the first call doesn't count.
async def needs_second_yes(conn: asyncpg.Connection, p: asyncpg.Record, acknowledge_high_value: bool) -> bool:
    if not p["high_value"] or (acknowledge_high_value and p["high_value_asked_at"] is not None):
        return False
    await conn.execute(
        "UPDATE order_previews SET high_value_asked_at = COALESCE(high_value_asked_at, now()) WHERE id = $1", p["id"])
    return True


# The user said no (or didn't answer) when asked directly: this confirmation id must not work any more.
async def void_confirmation(user_id: UUID, confirmation_id: str) -> None:
    await database.pool().execute(
        "UPDATE order_previews SET expires_at = now() WHERE id = $1 AND user_id = $2 AND used_at IS NULL",
        confirmation_id, user_id)


# Create the order from the snapshot, use up the confirmation, and empty the cart.
async def create_order(conn: asyncpg.Connection, user_id: UUID, confirmation_id: str,
                       snap: dict, cart_id: UUID) -> asyncpg.Record:
    row = await conn.fetchrow(
        """INSERT INTO orders (user_id, restaurant_id, items, subtotal, delivery_fee, total, address,
               eta_minutes, prep_minutes, travel_minutes, status, preview_id)
           VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9,$10,'PLACED',$11)
           RETURNING id, status, created_at""",
        user_id, snap["restaurant_id"], snap["items"], snap["subtotal"], snap["delivery_fee"],
        snap["total"], snap["address"], snap["eta_minutes"], snap["prep_minutes"],
        snap["travel_minutes"], confirmation_id,
    )
    await conn.execute("UPDATE order_previews SET used_at = now() WHERE id = $1", confirmation_id)
    await conn.execute("INSERT INTO order_events (order_id, status, at) VALUES ($1, 'PLACED', $2)",
                       row["id"], row["created_at"])
    await conn.execute("DELETE FROM cart_items WHERE cart_id = $1", cart_id)
    await conn.execute("UPDATE carts SET restaurant_id = NULL, updated_at = now() WHERE id = $1", cart_id)
    return row


# Place the order: claim the confirmation, check the cart, create the order. All in one transaction.
async def place(user_id: UUID, confirmation_id: str, acknowledge_high_value: bool = False) -> OrderOut:
    await require_verified_email(user_id)
    try:
        async with database.transaction() as conn:
            p = await claim_confirmation(conn, user_id, confirmation_id)
            profile = await get_profile(user_id, conn)
            state = await load_state(conn, user_id)
            check_cart_still_matches(p, state, profile)
            snap = p["snapshot"]
            ask_again = await needs_second_yes(conn, p, acknowledge_high_value)
            if not ask_again:
                row = await create_order(conn, user_id, confirmation_id, snap, state.cart_id)
    except asyncpg.UniqueViolationError:  # backstop: orders.preview_id is UNIQUE in the schema
        log.warning("user=%s place_order REJECTED: confirmation id used by a parallel request", short_id(user_id))
        raise AppError("CONFIRMATION_USED", "This confirmation_id was already used.", 409) from None

    if ask_again:  # raised after the commit, so "asked" is remembered
        raise AppError(
            "HIGH_VALUE_CONFIRMATION_REQUIRED",
            f"The total ₹{p['total']} is above ₹{HIGH_VALUE_THRESHOLD}. Ask the user to confirm again, "
            f"then call place_order with acknowledge_high_value=true.", 409,
        )

    log.info("user=%s ORDER PLACED order=%s restaurant=%s total=₹%d items=%d", short_id(user_id),
             str(row["id"])[:8], snap["restaurant_id"], snap["total"], len(snap["items"]))

    return OrderOut(
        order_id=str(row["id"]), status=row["status"], restaurant_id=snap["restaurant_id"],
        restaurant_name=snap["restaurant_name"], items=[CartLine(**i) for i in snap["items"]],
        total=snap["total"], eta_minutes=snap["eta_minutes"], address=snap["address"]["text"],
        created_at=row["created_at"],
    )


# ---------- read, track, cancel ----------

# A database row -> the API's order shape.
def to_order(row: asyncpg.Record) -> OrderOut:
    return OrderOut(
        order_id=str(row["id"]), status=row["status"], restaurant_id=row["restaurant_id"],
        restaurant_name=row["restaurant_name"], items=[CartLine(**i) for i in row["items"]],
        total=row["total"], eta_minutes=row["eta_minutes"], address=row["address"]["text"],
        created_at=row["created_at"],
    )


# Load one of this user's orders. Another user's order looks exactly like a missing one.
async def owned_order(conn, user_id: UUID, order_id: str, lock: bool = False) -> asyncpg.Record:
    oid = parse_uuid(order_id, "Order")
    row = await conn.fetchrow(
        f"{ORDER_SELECT} WHERE o.id = $1 AND o.user_id = $2" + (" FOR UPDATE OF o" if lock else ""),
        oid, user_id,
    )
    if row is None:
        raise not_found("Order")
    return row


# One of this user's orders.
async def get_order(user_id: UUID, order_id: str) -> OrderOut:
    return to_order(await owned_order(database.pool(), user_id, order_id))


# The user's usual dishes: the ones they ordered most (cancelled orders don't count), most ordered first.
# Each is re-checked against today's rules, so a dish they can no longer have is marked, never offered.
async def usual_dishes(user_id: UUID, limit: int = 3) -> list[UsualDish]:
    rows = await database.pool().fetch(
        """SELECT item->>'dish_id' AS dish_id, count(*) AS times, max(o.created_at) AS last_at
           FROM orders o, jsonb_array_elements(o.items) AS item
           WHERE o.user_id = $1 AND o.status <> 'CANCELLED'
           GROUP BY 1 ORDER BY times DESC, last_at DESC LIMIT $2""",
        user_id, limit,
    )
    if not rows:
        return []
    profile = await get_profile(user_id)
    usual = []
    for row in rows:
        dish = await load_dish(row["dish_id"])
        restaurant = await load_restaurant(dish.restaurant_id)
        reasons = [v.message for v in dish_violations(profile, dish, status_for(restaurant, profile))]
        usual.append(UsualDish(
            dish_id=dish.id, name=dish.name, restaurant_id=restaurant.id, restaurant_name=restaurant.name,
            times_ordered=row["times"], last_ordered_at=row["last_at"], price=dish.price,
            allowed_for_you=not reasons, blocked_reasons=reasons,
        ))
    return usual


# The usual dishes plus the last few orders: what "same as last time" can mean.
async def order_history(user_id: UUID) -> OrderHistory:
    usual = await usual_dishes(user_id)
    recent = [RecentOrder(order_id=o.order_id, restaurant_name=o.restaurant_name, total=o.total, status=o.status,
                          created_at=o.created_at) for o in await list_orders(user_id, limit=5)]
    note = ("Offer the first usual dish that is allowed_for_you when the user asks for 'the usual' or "
            "'same as last time'. Never offer a blocked one." if usual else "No past orders yet.")
    return OrderHistory(usual=usual, recent_orders=recent, note=note)


# This user's latest orders, newest first.
async def list_orders(user_id: UUID, limit: int = 20) -> list[OrderOut]:
    rows = await database.pool().fetch(
        f"{ORDER_SELECT} WHERE o.user_id = $1 ORDER BY o.created_at DESC LIMIT $2", user_id, limit)
    return [to_order(r) for r in rows]


# Status, minutes remaining (for display only) and the full status history. No id = the latest order.
async def track(user_id: UUID, order_id: str | None = None) -> Tracking:
    pool = database.pool()
    if order_id:
        row = await owned_order(pool, user_id, order_id)
    else:
        row = await pool.fetchrow(
            f"{ORDER_SELECT} WHERE o.user_id = $1 ORDER BY o.created_at DESC LIMIT 1", user_id)
        if row is None:
            raise not_found("Order")

    events = await pool.fetch("SELECT status, at FROM order_events WHERE order_id = $1 ORDER BY id", row["id"])
    remaining = 0
    if row["status"] in ACTIVE:
        expected = row["created_at"] + timedelta(minutes=row["eta_minutes"] / settings().sim_speed)
        remaining = max(0, math.ceil((expected - datetime.now(timezone.utc)).total_seconds() / 60))

    return Tracking(
        order_id=str(row["id"]), status=row["status"], restaurant_name=row["restaurant_name"],
        eta_remaining_minutes=remaining,
        history=[OrderEvent(status=e["status"], at=e["at"]) for e in events],
    )


# Cancel is only allowed before the restaurant starts preparing.
async def cancel(user_id: UUID, order_id: str) -> OrderOut:
    async with database.transaction() as conn:
        row = await owned_order(conn, user_id, order_id, lock=True)
        if row["status"] not in CANCELLABLE:
            raise AppError("CANNOT_CANCEL",
                           f"Order is {row['status']}; it can only be cancelled before preparation starts.", 409)
        await conn.execute("UPDATE orders SET status = 'CANCELLED', updated_at = now(), status_changed_at = now() "
                           "WHERE id = $1", row["id"])
        await conn.execute("INSERT INTO order_events (order_id, status) VALUES ($1, 'CANCELLED')", row["id"])
        row = await owned_order(conn, user_id, order_id)
    order_events.publish(str(row["id"]), {"status": "CANCELLED"})
    log.info("user=%s order=%s CANCELLED", short_id(user_id), str(row["id"])[:8])
    return to_order(row)


# ---------- HTTP routes ----------

router = APIRouter(prefix="/orders", tags=["orders"])


# POST /api/orders/preview
@router.post("/preview", response_model=Preview)
async def preview_route(user: CurrentUser = Depends(current_user)) -> Preview:
    return await preview(user.id)


# POST /api/orders
@router.post("", response_model=OrderOut, status_code=201)
async def place_route(body: PlaceOrderIn, user: CurrentUser = Depends(current_user)) -> OrderOut:
    return await place(user.id, body.confirmation_id, body.acknowledge_high_value)


# GET /api/orders
@router.get("", response_model=list[OrderOut])
async def list_route(limit: int = Query(20, ge=1, le=100),
                     user: CurrentUser = Depends(current_user)) -> list[OrderOut]:
    return await list_orders(user.id, limit)


# GET /api/orders/history: the user's usual dishes and recent orders (must come before /{order_id}).
@router.get("/history", response_model=OrderHistory)
async def history_route(user: CurrentUser = Depends(current_user)) -> OrderHistory:
    return await order_history(user.id)


# GET /api/orders/{order_id}
@router.get("/{order_id}", response_model=OrderOut)
async def get_route(order_id: str, user: CurrentUser = Depends(current_user)) -> OrderOut:
    return await get_order(user.id, order_id)


# GET /api/orders/{order_id}/track
@router.get("/{order_id}/track", response_model=Tracking)
async def track_route(order_id: str, user: CurrentUser = Depends(current_user)) -> Tracking:
    return await track(user.id, order_id)


# POST /api/orders/{order_id}/cancel
@router.post("/{order_id}/cancel", response_model=OrderOut)
async def cancel_route(order_id: str, user: CurrentUser = Depends(current_user)) -> OrderOut:
    return await cancel(user.id, order_id)


# Live status over SSE. The token comes in the Authorization header like everywhere else, never in the URL
# (URLs end up in access logs).
@router.get("/{order_id}/events")
async def events_route(order_id: str, user: CurrentUser = Depends(current_user)):
    order = await track(user.id, order_id)  # also checks the order belongs to this user

    # Send the current status first, then each change, until it's delivered or cancelled.
    async def stream():
        queue = order_events.subscribe(order.order_id)
        try:
            # Read the status after subscribing, so a change in between can't be missed.
            current = await track(user.id, order.order_id)
            yield {"event": "status", "data": json.dumps({"status": current.status})}
            if current.status in FINISHED:
                return
            while True:
                try:
                    event = await asyncio.wait_for(queue.get(), timeout=15)
                except asyncio.TimeoutError:
                    yield {"event": "ping", "data": "{}"}  # keeps proxies from closing the connection
                    continue
                yield {"event": "status", "data": json.dumps(event)}
                if event.get("status") in FINISHED:
                    return
        finally:
            order_events.unsubscribe(order.order_id, queue)

    return EventSourceResponse(stream())
