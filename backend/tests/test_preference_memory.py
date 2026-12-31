# Preference memory ("your usual"): counted from past orders, private, re-checked against today's rules,
# available over REST and MCP, and given to Genie.

import asyncio

import pytest
from fastmcp import Client
from fastmcp.client.transports import StreamableHttpTransport

from app.genie_prompt import system_prompt

pytestmark = pytest.mark.usefixtures("live")


def order(live, token, dish_id, qty=1):
    with live.client(token) as c:
        assert c.post("/api/cart/items", json={"dish_id": dish_id, "qty": qty}).status_code == 200, dish_id
        cnf = c.post("/api/orders/preview").json()["confirmation_id"]
        r = c.post("/api/orders", json={"confirmation_id": cnf})
        assert r.status_code == 201, r.text
        return r.json()["order_id"]


def history(live, token):
    with live.client(token) as c:
        r = c.get("/api/orders/history")
        assert r.status_code == 200, r.text
        return r.json()


def test_new_user_has_no_usual(live):
    h = history(live, live.user())
    assert h["usual"] == [] and h["recent_orders"] == [] and "No past orders" in h["note"]


def test_usual_is_the_most_ordered_dish_and_skips_cancelled(live):
    token = live.user(diet="veg")
    order(live, token, "D0001")
    order(live, token, "D0001", qty=2)       # same dish again: counts as 2 orders, not 3 items
    order(live, token, "D0005")
    cancelled = order(live, token, "D0005")
    with live.client(token) as c:
        assert c.post(f"/api/orders/{cancelled}/cancel").status_code == 200
    usual = history(live, token)["usual"]
    assert [(u["dish_id"], u["times_ordered"]) for u in usual] == [("D0001", 2), ("D0005", 1)]
    assert usual[0]["restaurant_name"] == "Chaat Hub 1" and usual[0]["allowed_for_you"] is True


def test_usual_is_private(live):
    alice, bob = live.user(diet="veg"), live.user(diet="veg")
    order(live, alice, "D0001")
    assert history(live, bob)["usual"] == []


def test_usual_is_rechecked_against_todays_rules(live):
    token = live.user(diet="veg")
    order(live, token, "D0001")                  # Mysore Masala Dosa: veg, but not Jain-friendly
    with live.client(token) as c:
        p = c.get("/api/me/profile").json()
        p["diet"] = "jain"
    with live.client(live.web(token)) as w:
        assert w.put("/api/me/profile", json=p).status_code == 200
    u = history(live, token)["usual"][0]
    assert u["dish_id"] == "D0001" and u["allowed_for_you"] is False
    assert any("Jain" in r for r in u["blocked_reasons"])


def test_mcp_tool_returns_the_same_history(live):
    token = live.user(diet="veg")
    order(live, token, "D0001")

    async def go():
        transport = StreamableHttpTransport(f"{live.base_url}/mcp", headers={"Authorization": f"Bearer {token}"})
        async with Client(transport) as client:
            tools = {t.name: t for t in await client.list_tools()}
            result = await client.call_tool("get_order_history", {})
            return tools["get_order_history"], result.structured_content
    tool, data = asyncio.run(go())
    assert tool.output_schema and tool.annotations.read_only_hint is True
    assert data["usual"][0]["dish_id"] == "D0001"


def test_prompt_offers_only_allowed_usual_dishes():
    profile = {"diet": "veg", "allergens": [], "city": "Bengaluru", "default_budget": 500}
    usual = [
        {"dish_id": "D0001", "name": "Mysore Masala Dosa", "restaurant_name": "Chaat Hub 1", "times_ordered": 3,
         "price": 343, "allowed_for_you": True},
        {"dish_id": "D0010", "name": "Lemon Rice", "restaurant_name": "Chaat Hub 1", "times_ordered": 5,
         "price": 286, "allowed_for_you": False},
    ]
    prompt = system_prompt(profile, None, None, usual)
    assert "Mysore Masala Dosa (D0001) from Chaat Hub 1, ordered 3x" in prompt
    assert "Lemon Rice" not in prompt                       # blocked today: never offered
    assert "usual dishes: none yet" in system_prompt(profile, None, None, [])
