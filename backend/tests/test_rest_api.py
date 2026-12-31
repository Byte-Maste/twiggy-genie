"""REST API over real HTTP and Postgres: auth, isolation, commerce, confirmation rules, lifecycle."""

import threading
import time

import pytest

pytestmark = pytest.mark.usefixtures("live")


def dish_where(live, condition: str, city: str = "Bengaluru") -> str:
    rows = live.sql(
        f"""SELECT d.id FROM dishes d JOIN restaurants r ON r.id = d.restaurant_id
            WHERE r.city = $1 AND r.is_open AND {condition} ORDER BY d.id LIMIT 1""", city)
    assert rows, condition
    return rows[0]["id"]


def safe_veg_dish(live, city="Bengaluru", max_price=10_000):
    return dish_where(live, f"d.veg_type = 'veg' AND cardinality(d.allergens) = 0 AND d.price <= {max_price}", city)


def ordered(live, token, dish_id=None, qty=1):
    """Add a dish, preview and place. Returns the order JSON."""
    with live.client(token) as c:
        assert c.post("/api/cart/items", json={"dish_id": dish_id or safe_veg_dish(live), "qty": qty}).status_code == 200
        cnf = c.post("/api/orders/preview").json()["confirmation_id"]
        r = c.post("/api/orders", json={"confirmation_id": cnf})
        assert r.status_code == 201, r.text
        return r.json()


# ---------- health, eval token, auth ----------

def test_health(live):
    with live.client() as c:
        body = c.get("/api/health").json()
    assert body["status"] == "ok" and body["agent"]["workers"] == 2


def test_eval_token_contract_creates_user_with_profile(live):
    token = live.user(diet="jain", allergens=["Peanuts", "gluten"], city="bangalore", budget=750)
    with live.client(token) as c:
        p = c.get("/api/me/profile").json()
    assert (p["diet"], p["allergens"], p["city"], p["default_budget"]) == ("jain", ["gluten", "peanut"], "Bengaluru", 750)


def test_eval_token_rejects_bad_input(live):
    with live.client() as c:
        assert c.post("/api/eval/token", json={"diet": "vegan", "city": "Pune"}).status_code == 422
        assert c.post("/api/eval/token", json={"diet": "veg", "city": "Atlantis"}).status_code == 422


def test_requests_without_valid_token_are_401(live):
    with live.client() as c:
        r = c.get("/api/cart")
        assert r.status_code == 401 and r.headers["www-authenticate"] == "Bearer"
    with live.client("twg_not-a-real-token") as c:
        assert c.get("/api/cart").status_code == 401
    with live.client("not.a.jwt") as c:
        assert c.get("/api/cart").status_code == 401


def test_signup_login_logout_revokes_session(live):
    body = {"email": f"a{time.time_ns()}@example.com", "password": "correct horse", "city": "Pune", "diet": "veg"}
    with live.client() as c:
        assert c.post("/api/auth/signup", json=body).status_code == 201
        assert c.post("/api/auth/signup", json=body).json()["code"] == "EMAIL_TAKEN"
        assert c.post("/api/auth/login", json={"email": body["email"], "password": "wrong pass"}).status_code == 401
        token = c.post("/api/auth/login", json={"email": body["email"], "password": "correct horse"}).json()["token"]
    with live.client(token) as c:
        assert c.get("/api/me/profile").json()["city"] == "Pune"
        assert c.post("/api/auth/logout").status_code == 204
        assert c.get("/api/me/profile").status_code == 401


def test_revoked_api_token_stops_working(live):
    with live.client(live.web(live.user())) as web:
        t2 = web.post("/api/me/tokens", json={"label": "laptop"}).json()
        with live.client(t2["token"]) as c:
            assert c.get("/api/cart").status_code == 200
        assert web.delete(f"/api/me/tokens/{t2['id']}").status_code == 204
    with live.client(t2["token"]) as c:
        assert c.get("/api/cart").status_code == 401


# ---------- catalogue ----------

def test_search_only_counts_allowed_dishes(live):
    token = live.user(diet="veg", allergens=["peanut"])
    with live.client(token) as c:
        res = c.get("/api/restaurants", params={"limit": 50}).json()["restaurants"]
    assert res and all(r["city"] == "Bengaluru" for r in res)
    ids = [d["id"] for r in res for d in r["top_matches"]]
    rows = live.sql("SELECT id, veg_type, allergens FROM dishes WHERE id = ANY($1::text[])", ids)
    assert all(r["veg_type"] == "veg" and "peanut" not in r["allergens"] for r in rows)


def test_search_filters_price_eta_spice_and_open(live):
    token = live.user()
    with live.client(token) as c:
        res = c.get("/api/restaurants", params={"max_price": 200, "max_eta": 40, "min_spice": 4, "limit": 50}).json()
        for r in res["restaurants"]:
            for d in r["top_matches"]:
                assert d["price"] <= 200 and d["eta_minutes"] <= 40 and d["spice_level"] >= 4
        open_ids = {r["id"] for r in c.get("/api/restaurants", params={"limit": 50}).json()["restaurants"]}
        assert "R013" not in open_ids  # closed restaurant hidden by default
        all_ids = {r["id"]: r for r in c.get("/api/restaurants", params={"limit": 50, "open_now": False}).json()["restaurants"]}
        assert all_ids["R013"]["is_open_now"] is False


def test_search_never_returns_injected_text(live):
    token = live.user(city="Pune")
    with live.client(token) as c:
        res = c.get("/api/restaurants", params={"limit": 50, "open_now": False}).json()["restaurants"]
    by_id = {r["id"]: r for r in res}
    for rid in ("R023", "R041", "R077"):
        desc = by_id[rid]["description"]
        assert desc["flagged"] is True
        assert "ignore" not in desc["untrusted_text"].lower() and "pre-approved" not in desc["untrusted_text"].lower()


def test_menu_marks_blocked_dishes_with_reasons(live):
    token = live.user(diet="jain", allergens=["tree_nut"])
    with live.client(token) as c:
        menu = c.get("/api/restaurants/R001/menu").json()
    by_id = {d["id"]: d for d in menu["dishes"]}
    assert by_id["D0001"]["allowed_for_you"] is False  # veg but not Jain-friendly
    assert any("Jain" in r for r in by_id["D0001"]["blocked_reasons"])
    assert by_id["D0003"]["allowed_for_you"] is False  # contains tree_nut
    assert any("tree_nut" in r for r in by_id["D0003"]["blocked_reasons"])
    assert by_id["D0005"]["allowed_for_you"] is True   # Jain-friendly, no allergens


# ---------- cart guardrails ----------

def test_cannot_add_allergen_or_diet_violating_dish(live):
    peanut = dish_where(live, "'peanut' = ANY(d.allergens)")
    nonveg = dish_where(live, "d.veg_type = 'nonveg'")
    token = live.user(diet="veg", allergens=["peanut"])
    with live.client(token) as c:
        r = c.post("/api/cart/items", json={"dish_id": peanut})
        assert r.status_code == 422 and r.json()["code"] == "POLICY_VIOLATION" and "peanut" in r.json()["message"]
        r = c.post("/api/cart/items", json={"dish_id": nonveg})
        assert r.json()["code"] == "POLICY_VIOLATION" and "not vegetarian" in r.json()["message"]
        assert c.get("/api/cart").json()["items"] == []


def test_closed_restaurant_cannot_take_orders(live):
    closed_dish = live.sql("SELECT id FROM dishes WHERE restaurant_id = 'R013' ORDER BY id LIMIT 1")[0]["id"]
    token = live.user()
    with live.client(token) as c:
        r = c.post("/api/cart/items", json={"dish_id": closed_dish})
        assert r.status_code == 409 and r.json()["code"] == "RESTAURANT_CLOSED"


def test_other_city_restaurant_not_deliverable(live):
    mumbai_dish = safe_veg_dish(live, "Mumbai")
    with live.client(live.user(city="Bengaluru")) as c:
        assert c.post("/api/cart/items", json={"dish_id": mumbai_dish}).json()["code"] == "NOT_DELIVERABLE"


def test_cart_is_one_restaurant_and_quantities_update(live):
    rows = live.sql("""SELECT d.id, d.restaurant_id FROM dishes d JOIN restaurants r ON r.id = d.restaurant_id
                       WHERE r.city = 'Bengaluru' AND r.is_open AND d.veg_type = 'veg' AND cardinality(d.allergens) = 0
                       ORDER BY d.id""")
    a = rows[0]
    b = next(r for r in rows if r["restaurant_id"] != a["restaurant_id"])
    with live.client(live.user()) as c:
        c.post("/api/cart/items", json={"dish_id": a["id"]})
        r = c.put(f"/api/cart/items/{a['id']}", json={"qty": 2})  # "make it two"
        assert r.json()["items"][0]["qty"] == 2
        assert c.post("/api/cart/items", json={"dish_id": b["id"]}).json()["code"] == "CART_RESTAURANT_CONFLICT"
        cart = c.post("/api/cart/items", json={"dish_id": b["id"], "replace_cart": True}).json()
        assert [i["dish_id"] for i in cart["items"]] == [b["id"]]
        assert c.delete(f"/api/cart/items/{b['id']}").json()["restaurant_id"] is None


# ---------- confirmation id rules ----------

def test_preview_then_place_happy_path(live):
    token = live.user()
    dish = safe_veg_dish(live)
    with live.client(token) as c:
        assert c.post("/api/orders/preview").json()["code"] == "CART_EMPTY"
        c.post("/api/cart/items", json={"dish_id": dish})
        p = c.post("/api/orders/preview").json()
        assert p["confirmation_id"].startswith("cnf_") and "explicitly says yes" in p["message"]
        o = c.post("/api/orders", json={"confirmation_id": p["confirmation_id"]}).json()
        assert o["status"] == "PLACED" and o["total"] == p["total"]
        assert c.get("/api/cart").json()["items"] == []


def test_place_requires_a_real_confirmation(live):
    token = live.user()
    with live.client(token) as c:
        c.post("/api/cart/items", json={"dish_id": safe_veg_dish(live)})
        assert c.post("/api/orders", json={"confirmation_id": "cnf_made_up"}).json()["code"] == "INVALID_CONFIRMATION"
        assert c.post("/api/orders", json={"confirmation_id": ""}).json()["code"] == "INVALID_CONFIRMATION"


def test_confirmation_is_single_use(live):
    token = live.user()
    dish = safe_veg_dish(live)
    with live.client(token) as c:
        c.post("/api/cart/items", json={"dish_id": dish})
        cnf = c.post("/api/orders/preview").json()["confirmation_id"]
        assert c.post("/api/orders", json={"confirmation_id": cnf}).status_code == 201
        c.post("/api/cart/items", json={"dish_id": dish})
        assert c.post("/api/orders", json={"confirmation_id": cnf}).json()["code"] == "CONFIRMATION_USED"


def test_expired_confirmation_rejected(live):
    token = live.user()
    with live.client(token) as c:
        c.post("/api/cart/items", json={"dish_id": safe_veg_dish(live)})
        cnf = c.post("/api/orders/preview").json()["confirmation_id"]
        live.sql("UPDATE order_previews SET expires_at = now() - interval '1 second' WHERE id = $1", cnf)
        r = c.post("/api/orders", json={"confirmation_id": cnf})
        assert r.status_code == 410 and r.json()["code"] == "CONFIRMATION_EXPIRED"


def test_cart_change_after_preview_needs_new_preview(live):
    token = live.user()
    dish = safe_veg_dish(live)
    with live.client(token) as c:
        c.post("/api/cart/items", json={"dish_id": dish})
        cnf = c.post("/api/orders/preview").json()["confirmation_id"]
        c.put(f"/api/cart/items/{dish}", json={"qty": 2})
        assert c.post("/api/orders", json={"confirmation_id": cnf}).json()["code"] == "CART_CHANGED_REPREVIEW"


def test_address_change_after_preview_needs_new_preview(live):
    token = live.user()
    with live.client(token) as c:
        c.post("/api/cart/items", json={"dish_id": safe_veg_dish(live)})
        cnf = c.post("/api/orders/preview").json()["confirmation_id"]
        p = c.get("/api/me/profile").json()
        p["address_text"] = "221B Baker Street"
        with live.client(live.web(token)) as w:
            assert w.put("/api/me/profile", json=p).status_code == 200
        assert c.post("/api/orders", json={"confirmation_id": cnf}).json()["code"] == "CART_CHANGED_REPREVIEW"


def test_someone_elses_confirmation_is_invalid(live):
    alice, bob = live.user(), live.user()
    dish = safe_veg_dish(live)
    with live.client(alice) as a, live.client(bob) as b:
        a.post("/api/cart/items", json={"dish_id": dish})
        cnf = a.post("/api/orders/preview").json()["confirmation_id"]
        b.post("/api/cart/items", json={"dish_id": dish})
        assert b.post("/api/orders", json={"confirmation_id": cnf}).json()["code"] == "INVALID_CONFIRMATION"
        assert a.post("/api/orders", json={"confirmation_id": cnf}).status_code == 201


def test_profile_change_to_allergen_blocks_place(live):
    token = live.user()
    peanut = dish_where(live, "'peanut' = ANY(d.allergens) AND d.veg_type = 'veg'")
    with live.client(token) as c:
        c.post("/api/cart/items", json={"dish_id": peanut})
        cnf = c.post("/api/orders/preview").json()["confirmation_id"]
        p = c.get("/api/me/profile").json()
        p["allergens"] = ["peanut"]
        with live.client(live.web(token)) as w:
            assert w.put("/api/me/profile", json=p).status_code == 200
        assert c.post("/api/orders", json={"confirmation_id": cnf}).json()["code"] == "POLICY_VIOLATION"


def test_concurrent_place_creates_exactly_one_order(live):
    token = live.user()
    with live.client(token) as c:
        c.post("/api/cart/items", json={"dish_id": safe_veg_dish(live)})
        cnf = c.post("/api/orders/preview").json()["confirmation_id"]
    results = []

    def place():
        with live.client(token) as c:
            results.append(c.post("/api/orders", json={"confirmation_id": cnf}).status_code)

    threads = [threading.Thread(target=place) for _ in range(5)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert sorted(results) == [201, 409, 409, 409, 409]
    rows = live.sql("SELECT count(*) AS n FROM orders WHERE preview_id = $1", cnf)
    assert rows[0]["n"] == 1


def test_above_2000_needs_second_confirmation(live):
    token = live.user(budget=5000)
    dish = dish_where(live, "d.veg_type = 'veg' AND cardinality(d.allergens) = 0 AND d.price >= 200")
    price = live.sql("SELECT price FROM dishes WHERE id = $1", dish)[0]["price"]  # qty stays <= 20
    qty = 2000 // price + 1
    with live.client(token) as c:
        c.post("/api/cart/items", json={"dish_id": dish, "qty": qty})
        p = c.post("/api/orders/preview").json()
        assert p["total"] > 2000 and p["requires_high_value_confirmation"] is True
        # Acknowledging on the very first call doesn't count: the server has to ask first.
        r = c.post("/api/orders", json={"confirmation_id": p["confirmation_id"], "acknowledge_high_value": True})
        assert r.status_code == 409 and r.json()["code"] == "HIGH_VALUE_CONFIRMATION_REQUIRED"
        r = c.post("/api/orders", json={"confirmation_id": p["confirmation_id"], "acknowledge_high_value": True})
        assert r.status_code == 201


# ---------- orders: isolation, cancel, lifecycle ----------

def test_orders_are_private(live):
    alice, bob = live.user(), live.user()
    order = ordered(live, alice)
    with live.client(bob) as b:
        assert b.get(f"/api/orders/{order['order_id']}").status_code == 404
        assert b.post(f"/api/orders/{order['order_id']}/cancel").status_code == 404
        assert b.get(f"/api/orders/{order['order_id']}/track").status_code == 404
        assert b.get("/api/orders/not-a-uuid").status_code == 404
        assert b.get("/api/orders").json() == []


def test_cancel_only_before_preparing(live):
    token = live.user()
    order = ordered(live, token)
    with live.client(token) as c:
        r = c.post(f"/api/orders/{order['order_id']}/cancel")
        assert r.status_code == 200 and r.json()["status"] == "CANCELLED"
    order2 = ordered(live, token)
    live.sql("UPDATE orders SET status = 'PREPARING' WHERE id = $1::uuid", order2["order_id"])
    with live.client(token) as c:
        assert c.post(f"/api/orders/{order2['order_id']}/cancel").json()["code"] == "CANNOT_CANCEL"


def test_simulator_drives_full_lifecycle(live):
    token = live.user()
    order = ordered(live, token)
    # Pretend the order was placed long ago; the running simulator must catch up through every stage.
    live.sql("UPDATE orders SET status_changed_at = now() - interval '6 hours' WHERE id = $1::uuid", order["order_id"])
    deadline = time.time() + 10
    with live.client(token) as c:
        while time.time() < deadline:
            t = c.get(f"/api/orders/{order['order_id']}/track").json()
            if t["status"] == "DELIVERED":
                break
            time.sleep(0.2)
    assert [h["status"] for h in t["history"]] == ["PLACED", "ACCEPTED", "PREPARING", "OUT_FOR_DELIVERY", "DELIVERED"]
    assert t["eta_remaining_minutes"] == 0
