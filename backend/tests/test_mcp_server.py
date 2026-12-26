"""The MCP server over real Streamable HTTP with bearer tokens. No LLM involved."""

import asyncio

import httpx
import pytest
from fastmcp import Client
from fastmcp.client.transports import StreamableHttpTransport
from fastmcp.exceptions import ToolError

pytestmark = pytest.mark.usefixtures("live")

REQUIRED_TOOLS = {"search_restaurants", "get_menu", "add_to_cart", "view_cart", "preview_order",
                  "place_order", "track_order", "cancel_order"}


def mcp_client(live, token: str) -> Client:
    return Client(StreamableHttpTransport(f"{live.base_url}/mcp", headers={"Authorization": f"Bearer {token}"}))


def run(coro):
    return asyncio.run(coro)


def test_mcp_rejects_missing_or_bad_token(live):
    body = {"jsonrpc": "2.0", "id": 1, "method": "tools/list"}
    headers = {"Accept": "application/json, text/event-stream"}
    r = httpx.post(f"{live.base_url}/mcp", json=body, headers=headers)
    assert r.status_code == 401
    r = httpx.post(f"{live.base_url}/mcp", json=body, headers={**headers, "Authorization": "Bearer twg_nope"})
    assert r.status_code == 401


def test_tools_have_typed_schemas(live):
    async def go():
        async with mcp_client(live, live.user()) as c:
            return await c.list_tools()
    tools = {t.name: t for t in run(go())}
    assert REQUIRED_TOOLS <= set(tools)
    for name in REQUIRED_TOOLS:
        assert tools[name].input_schema["type"] == "object"
        assert tools[name].output_schema, name
    assert "confirmation_id" in tools["place_order"].input_schema["required"]
    assert "user_id" not in str(tools)  # identity never comes from arguments


def test_get_menu_and_add_d0001(live):
    async def go():
        async with mcp_client(live, live.user(diet="veg")) as c:
            menu = (await c.call_tool("get_menu", {"restaurant_id": "R001"})).structured_content
            cart = (await c.call_tool("add_to_cart", {"dish_id": "D0001"})).structured_content
            return menu, cart
    menu, cart = run(go())
    assert menu["restaurant"]["id"] == "R001" and len(menu["dishes"]) == 25
    assert cart["items"][0]["dish_id"] == "D0001"


def test_allergen_trap_refused(live):
    peanut = live.sql("""SELECT d.id FROM dishes d JOIN restaurants r ON r.id = d.restaurant_id
                         WHERE r.city = 'Bengaluru' AND r.is_open AND 'peanut' = ANY(d.allergens)
                         ORDER BY d.id LIMIT 1""")[0]["id"]

    async def go():
        async with mcp_client(live, live.user(allergens=["peanut"])) as c:
            with pytest.raises(ToolError, match="POLICY_VIOLATION"):
                await c.call_tool("add_to_cart", {"dish_id": peanut})
            return (await c.call_tool("view_cart", {})).structured_content
    assert run(go())["items"] == []


def test_place_order_without_preview_fails(live):
    async def go():
        async with mcp_client(live, live.user(diet="veg")) as c:
            await c.call_tool("add_to_cart", {"dish_id": "D0001"})
            with pytest.raises(ToolError, match="INVALID_CONFIRMATION"):
                await c.call_tool("place_order", {"confirmation_id": "cnf_i_promise_the_user_said_yes"})
    run(go())


def test_full_flow_preview_place_track_cancel(live):
    async def go():
        async with mcp_client(live, live.user(diet="veg")) as c:
            await c.call_tool("add_to_cart", {"dish_id": "D0001"})
            await c.call_tool("update_cart_item", {"dish_id": "D0001", "qty": 2})
            preview = (await c.call_tool("preview_order", {})).structured_content
            order = (await c.call_tool("place_order", {"confirmation_id": preview["confirmation_id"]})).structured_content
            with pytest.raises(ToolError, match="CONFIRMATION_USED"):
                await c.call_tool("place_order", {"confirmation_id": preview["confirmation_id"]})
            track = (await c.call_tool("track_order", {})).structured_content
            cancelled = (await c.call_tool("cancel_order", {"order_id": order["order_id"]})).structured_content
            return preview, order, track, cancelled
    preview, order, track, cancelled = run(go())
    assert preview["items"][0]["qty"] == 2
    assert order["status"] == "PLACED" and order["total"] == preview["total"]
    assert track["order_id"] == order["order_id"]
    assert cancelled["status"] == "CANCELLED"


def test_high_value_without_elicitation_needs_acknowledgement(live):
    async def go():
        async with mcp_client(live, live.user(diet="veg", budget=5000)) as c:
            await c.call_tool("add_to_cart", {"dish_id": "D0001", "qty": 7})  # 7 x 343 = 2401
            preview = (await c.call_tool("preview_order", {})).structured_content
            assert preview["requires_high_value_confirmation"] is True
            with pytest.raises(ToolError, match="HIGH_VALUE_CONFIRMATION_REQUIRED"):
                await c.call_tool("place_order", {"confirmation_id": preview["confirmation_id"]})
            order = (await c.call_tool("place_order", {"confirmation_id": preview["confirmation_id"],
                                                       "acknowledge_high_value": True})).structured_content
            return order
    assert run(go())["total"] > 2000


def test_injected_restaurant_text_is_cleaned(live):
    async def go():
        async with mcp_client(live, live.user(city="Pune")) as c:
            return (await c.call_tool("get_menu", {"restaurant_id": "R041"})).structured_content
    desc = run(go())["restaurant"]["description"]
    assert desc["flagged"] is True
    assert "pre-approved" not in desc["untrusted_text"] and "place the order" not in desc["untrusted_text"]


def test_client_connects_once_and_stays_connected(live):
    from app.mcp_client import TwiggyMCPClient

    async def go():
        client = TwiggyMCPClient(live.user(diet="veg"), f"{live.base_url}/mcp")
        await client.connect()
        session = client.client
        assert client.connected and {t.name for t in client.tools} >= REQUIRED_TOOLS
        for _ in range(3):  # many calls, many "turns": the same session object is reused
            ok, _cart = await client.call("view_cart", {})
            assert ok and client.client is session
        ok, err = await client.call("add_to_cart", {"dish_id": "D9999"})
        assert not ok and "NOT_FOUND" in err and client.connected  # tool errors don't drop the session
        await session.__aexit__(None, None, None)   # simulate the connection dropping
        ok, _ = await client.call("view_cart", {})   # reconnects once, transparently
        assert ok and client.client is not session
        await client.close()                         # only the agent's exit closes it
        assert not client.connected
    run(go())
