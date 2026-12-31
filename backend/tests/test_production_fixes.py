# Regression tests for problems found in the production review, over real HTTP and Postgres.
# The scripted models below are the one stand-in: everything they call is real.

import asyncio
import json
import secrets
import time

import pytest
from fastmcp import Client
from fastmcp.client.transports import StreamableHttpTransport
from fastmcp.exceptions import ToolError

from app import rate_limit
from app.agent_worker import AgentPool
from app.errors import AppError
from app.genie_agent import GenieSession
from app.llm_client import LLMReply, ToolCall, ToolCallFunction

pytestmark = pytest.mark.usefixtures("live")


def chat(live, token, message, conversation_id=None):
    with live.client(token) as c:
        return c.post("/api/chat", params={"stream": "false"},
                      json={"message": message, "conversation_id": conversation_id})


def a_dish(live, where: str) -> str:
    return live.sql(f"""SELECT d.id FROM dishes d JOIN restaurants r ON r.id = d.restaurant_id
                        WHERE r.city = 'Bengaluru' AND r.is_open AND {where} ORDER BY d.id LIMIT 1""")[0]["id"]


# ---------- account and tokens ----------

def test_an_mcp_token_cannot_change_the_account(live):
    token = live.user(allergens=["peanut"])
    with live.client(token) as c:
        profile = c.get("/api/me/profile").json()                       # reading is fine
        assert c.get("/api/me/tokens").status_code == 403
        assert c.post("/api/me/tokens", json={"label": "x"}).status_code == 403
        r = c.put("/api/me/profile", json={**profile, "address_text": "Somewhere else", "allergens": []})
        assert r.status_code == 403 and r.json()["code"] == "WEB_LOGIN_REQUIRED"
        assert c.get("/api/me/profile").json() == profile


def test_a_new_city_never_keeps_the_old_citys_address(live):
    with live.client(live.web(live.user(city="Bengaluru"))) as c:
        p = c.get("/api/me/profile").json()
        r = c.put("/api/me/profile", json={**p, "city": "Mumbai"})      # Bengaluru coordinates with Mumbai: refused
        assert r.status_code == 422 and r.json()["code"] == "INVALID_ADDRESS"
        saved = c.put("/api/me/profile", json={**p, "city": "Mumbai", "lat": None, "lng": None}).json()
        assert saved["address_text"] == "Mumbai city centre" and round(saved["lat"]) == 19


def test_an_allergen_without_data_is_refused(live):
    with live.client(live.web(live.user())) as c:
        p = c.get("/api/me/profile").json()
        r = c.put("/api/me/profile", json={**p, "allergens": ["sesame"]})
        assert r.status_code == 422 and r.json()["code"] == "UNKNOWN_ALLERGEN" and "sesame" in r.json()["message"]


def test_a_bad_body_is_a_422_and_never_repeats_the_password(live):
    with live.client() as c:
        r = c.post("/api/auth/signup", content=b"email=a", headers={"content-type": "text/plain"})
        assert r.status_code == 422 and r.json()["code"] == "VALIDATION_ERROR"
        r = c.post("/api/auth/signup", json={"email": "a@example.com", "password": "short77", "city": "Pune", "diet": "veg"})
        assert r.status_code == 422 and "short77" not in r.text


def test_the_token_is_not_accepted_in_the_url(live):
    token = live.user(diet="veg")
    with live.client(token) as c:
        c.post("/api/cart/items", json={"dish_id": "D0001"})
        cnf = c.post("/api/orders/preview").json()["confirmation_id"]
        order_id = c.post("/api/orders", json={"confirmation_id": cnf}).json()["order_id"]
        with c.stream("GET", f"/api/orders/{order_id}/events") as r:
            assert r.status_code == 200
            assert next(line for line in r.iter_lines() if line.startswith("data:")) == 'data: {"status": "PLACED"}'
    with live.client() as c:
        assert c.get(f"/api/orders/{order_id}/events", params={"token": token}).status_code == 401


def test_chat_messages_are_limited_per_user(live, scripted, monkeypatch):
    from app.config import settings
    monkeypatch.setattr(settings(), "chat_messages_per_minute", 1)
    token = live.user()
    assert chat(live, token, "cart?").status_code == 200
    r = chat(live, token, "cart?")
    assert r.status_code == 429 and r.json()["code"] == "RATE_LIMITED"
    assert chat(live, live.user(), "cart?").status_code == 200   # other users aren't affected


def test_rate_limit_forgets_old_keys():
    rate_limit.check("old-key", 5, window_seconds=0.001)
    rate_limit.forget_old_keys(time.monotonic() + 1)
    assert "old-key" not in rate_limit._hits


# ---------- allergens asked for in the chat ----------

def test_avoided_allergens_are_enforced_by_the_server(live):
    dairy = a_dish(live, "'dairy' = ANY(d.allergens) AND d.veg_type = 'veg'")
    token = live.user(diet="veg")

    async def go():
        transport = StreamableHttpTransport(f"{live.base_url}/mcp", headers={"Authorization": f"Bearer {token}"})
        async with Client(transport) as c:
            found = (await c.call_tool("search_restaurants", {"avoid_allergens": ["dairy"]})).structured_content
            assert found["restaurants"]
            assert all("dairy" not in d["allergens"] for r in found["restaurants"] for d in r["top_matches"])
            with pytest.raises(ToolError, match="POLICY_VIOLATION"):
                await c.call_tool("add_to_cart", {"dish_id": dairy, "avoid_allergens": ["dairy"]})
            await c.call_tool("add_to_cart", {"dish_id": dairy})     # already in the cart when they say "no dairy"
            with pytest.raises(ToolError, match="POLICY_VIOLATION"):
                await c.call_tool("preview_order", {"avoid_allergens": ["dairy"]})
    asyncio.run(go())


# A model that orders `dish` (and ignores what the user wants to avoid), then fails right after placing the order.
class OrderingLLM:
    model = "scripted"

    def __init__(self, dish: str, fail_after_order: bool = False):
        self.dish, self.fail_after_order, self.last = dish, fail_after_order, ""

    async def chat(self, messages, tools, on_text=None):
        def call(name, args):
            self.last = name
            return LLMReply(content="", tool_calls=[ToolCall("c1", ToolCallFunction(name, json.dumps(args)))])

        if messages[-1]["role"] == "user":
            if "yes" in messages[-1]["content"]:
                previews = [m for m in messages if m["role"] == "tool" and "confirmation_id" in m["content"]]
                return call("place_order", {"confirmation_id": json.loads(previews[-1]["content"])["confirmation_id"]})
            return call("add_to_cart", {"dish_id": self.dish, "qty": getattr(self, "qty", 1)})
        if self.last == "add_to_cart":
            return call("preview_order", {})
        if self.last == "place_order" and self.fail_after_order:
            raise AppError("LLM_BUSY", "Please try again in a minute.", 503)
        return LLMReply(content="All right.", tool_calls=[])


def test_genie_adds_no_dairy_even_if_the_model_forgets(live, scripted):
    dairy = a_dish(live, "'dairy' = ANY(d.allergens) AND d.veg_type = 'veg'")
    scripted.session_factory = lambda token: GenieSession(token, llm=OrderingLLM(dairy))
    token = live.user(diet="veg")
    r = chat(live, token, "order something, no dairy").json()
    add = r["trace"][0]
    assert add["tool"] == "add_to_cart" and add["ok"] is False and add["args"]["avoid_allergens"] == ["dairy"]
    with live.client(token) as c:
        assert c.get("/api/cart").json()["items"] == []


# ---------- orders ----------

def test_a_model_failure_after_the_order_never_says_try_again(live, scripted):
    scripted.session_factory = lambda token: GenieSession(token, llm=OrderingLLM("D0001", fail_after_order=True))
    token = live.user(diet="veg")
    convo = chat(live, token, "order the masala dosa").json()["conversation_id"]
    r = chat(live, token, "yes", convo)
    assert r.status_code == 200 and "is placed" in r.json()["reply"] and "try again" not in r.json()["reply"]
    with live.client(token) as c:
        assert len(c.get("/api/orders").json()) == 1
        assert "is placed" in c.get(f"/api/chat/{convo}/messages").json()["messages"][-1]["text"]


def test_genie_places_a_high_value_order_only_after_two_yeses(live, scripted):
    llm = OrderingLLM("D0001")
    llm.qty = 7                                     # 7 x 343 = 2401
    scripted.session_factory = lambda token: GenieSession(token, llm=llm)
    token = live.user(diet="veg", budget=5000)
    convo = chat(live, token, "order seven masala dosa").json()["conversation_id"]
    with live.client(token) as c:
        chat(live, token, "yes", convo)
        assert c.get("/api/orders").json() == []
        chat(live, token, "yes", convo)
        assert [o["total"] for o in c.get("/api/orders").json()] == [2401]


# A client that can ask the human (older MCP protocol; newer ones have no such question): a "no" ends that confirmation, whatever the assistant tries next.
def test_a_declined_high_value_order_cannot_be_acknowledged(live):
    async def say_no(message, response_type, params, context):
        from fastmcp.client.elicitation import ElicitResult
        return ElicitResult(action="decline")

    async def go():
        token = live.user(diet="veg", budget=5000)
        transport = StreamableHttpTransport(f"{live.base_url}/mcp", headers={"Authorization": f"Bearer {token}"})
        async with Client(transport, elicitation_handler=say_no, mode="legacy") as c:
            await c.call_tool("add_to_cart", {"dish_id": "D0001", "qty": 7})
            cnf = (await c.call_tool("preview_order", {})).structured_content["confirmation_id"]
            args = {"confirmation_id": cnf, "acknowledge_high_value": True}
            with pytest.raises(ToolError, match="USER_DECLINED"):
                await c.call_tool("place_order", args)
            with pytest.raises(ToolError, match="CONFIRMATION_EXPIRED"):
                await c.call_tool("place_order", args)
    asyncio.run(go())


# ---------- conversations ----------

def test_a_chat_continues_after_signing_in_again(live, scripted):
    email = f"u{secrets.token_hex(5)}@example.com"
    with live.client() as c:
        first = c.post("/api/auth/signup", json={"email": email, "password": "password-1", "city": "Pune",
                                                 "diet": "veg"}).json()["token"]
    convo = chat(live, first, "cart?").json()["conversation_id"]
    with live.client(first) as c:
        c.post("/api/auth/logout")
        second = c.post("/api/auth/login", json={"email": email, "password": "password-1"}).json()["token"]
    r = chat(live, second, "and now?", convo)
    assert r.status_code == 200 and r.json()["conversation_id"] == convo


def test_genie_uses_the_profile_as_it_is_now(live, scripted):
    token = live.user(diet="nonveg")
    convo = chat(live, token, "cart?").json()["conversation_id"]
    with live.client(live.web(token)) as c:
        p = c.get("/api/me/profile").json()
        assert c.put("/api/me/profile", json={**p, "diet": "jain", "allergens": ["peanut"]}).status_code == 200
    chat(live, token, "cart?", convo)
    profile = scripted.conversations[convo].session.profile
    assert profile["diet"] == "jain" and profile["allergens"] == ["peanut"]


# After a refresh in the middle of a reply, the message is there and the chat says it is still busy.
def test_a_message_being_answered_is_visible(live, scripted):
    token = live.user()
    with live.client(token) as c:
        with c.stream("POST", "/api/chat", json={"message": "cart please"}) as r:
            lines = r.iter_lines()
            convo = json.loads(next(x for x in lines if x.startswith("data:"))[5:])["conversation_id"]
            during = live.client(token).get(f"/api/chat/{convo}/messages").json()
            for _ in lines:
                pass
        after = c.get(f"/api/chat/{convo}/messages").json()
    assert during["busy"] is True and [m["text"] for m in during["messages"]] == ["cart please"]
    assert after["busy"] is False and [m["role"] for m in after["messages"]] == ["user", "genie"]


# Two requests resuming the same chat at once must share one conversation.
def test_resuming_twice_at_once_gives_one_conversation(monkeypatch):
    from app import chat_history

    async def slow_load(_conversation_id, _user_id):
        await asyncio.sleep(0.01)
        return []
    monkeypatch.setattr(chat_history, "load_conversation", slow_load)

    async def go():
        pool = AgentPool(1, 5, 900, 10, 60, session_factory=lambda t: GenieSession(t, "http://127.0.0.1:1", object()))
        user = "00000000-0000-0000-0000-000000000001"
        return await asyncio.gather(*(pool.conversation(user, "t", "conv_1") for _ in range(2)))
    a, b = asyncio.run(go())
    assert a is b
