"""The agent worker pool over real HTTP: many users at once, isolation, backpressure, cleanup.

The LLM is the one stub here (a scripted model that calls view_cart then answers). Everything else
is real: the pool, /api/chat, Genie, the MCP client and server, Postgres.
"""

import json
import threading
import time
from types import SimpleNamespace

import httpx
import pytest

from app.genie_agent import GenieSession
from app.llm_client import LLMReply
from tests.conftest import ScriptedLLM  # the scripted model (shared with other chat tests)

pytestmark = pytest.mark.usefixtures("live")


def chat(live, token, message, conversation_id=None):
    with live.client(token) as c:
        return c.post("/api/chat", params={"stream": "false"},
                      json={"message": message, "conversation_id": conversation_id})


def test_chat_json_turn_and_conversation_reuse(live, scripted):
    token = live.user(diet="veg")
    r = chat(live, token, "what's in my cart?")
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["reply"].startswith("Your cart is empty")
    assert [s["tool"] for s in body["trace"]] == ["view_cart"]
    convo_id = body["conversation_id"]
    session = scripted.conversations[convo_id].session
    mcp_session = session.mcp.client
    r2 = chat(live, token, "and now?", convo_id)
    assert r2.status_code == 200 and r2.json()["conversation_id"] == convo_id
    assert session.mcp.client is mcp_session  # same MCP connection across turns


def test_chat_streams_events(live, scripted):
    token = live.user()
    events = []
    with httpx.stream("POST", f"{live.base_url}/api/chat", json={"message": "cart?"},
                      headers={"Authorization": f"Bearer {token}"}, timeout=30) as r:
        event = None
        for line in r.iter_lines():
            if line.startswith("event:"):
                event = line.split(":", 1)[1].strip()
            elif line.startswith("data:") and event:
                events.append((event, json.loads(line.split(":", 1)[1])))
    kinds = [e for e, _ in events]
    assert kinds[0] == "conversation" and kinds[-1] == "done"
    assert "tool_call" in kinds and "tool_result" in kinds
    # The reply text arrives in pieces, before the final "done" event, and adds up to the reply.
    tokens = [data["text"] for kind, data in events if kind == "token"]
    assert len(tokens) == 3 and kinds.index("token") < kinds.index("done")
    assert "".join(tokens) == events[-1][1]["reply"]


def test_many_users_concurrently_capped_by_workers(live, scripted):
    tokens = [live.user() for _ in range(5)]
    results = []

    def one(token):
        results.append(chat(live, token, "cart?").status_code)

    threads = [threading.Thread(target=one, args=(t,)) for t in tokens]
    started = time.time()
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert results == [200] * 5
    assert scripted.peak_turns <= 2 and ScriptedLLM.peak_calls <= 2  # agent_workers=2 in tests
    assert scripted.peak_turns == 2                                  # ...and both workers were used
    assert time.time() - started < 5 * 2 * 0.4                      # faster than one-at-a-time


def test_conversations_are_private_and_one_turn_at_a_time(live, scripted):
    alice, bob = live.user(), live.user()
    convo_id = chat(live, alice, "hi cart").json()["conversation_id"]
    assert chat(live, bob, "hijack", convo_id).json()["code"] == "NOT_FOUND"

    statuses = []

    def send():
        statuses.append(chat(live, alice, "cart please", convo_id).status_code)

    threads = [threading.Thread(target=send) for _ in range(2)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert sorted(statuses) == [200, 409]  # the second message while busy is CONVERSATION_BUSY


def test_queue_full_answers_busy(live, scripted):
    tokens = [live.user() for _ in range(12)]  # 2 workers + queue of 6 -> some must be refused
    statuses = []

    def one(token):
        statuses.append(chat(live, token, "cart?").status_code)

    threads = [threading.Thread(target=one, args=(t,)) for t in tokens]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert 503 in statuses and 200 in statuses
    assert set(statuses) <= {200, 503}


def test_end_and_idle_reaper_close_the_mcp_client(live, scripted):
    token = live.user()
    convo_id = chat(live, token, "cart?").json()["conversation_id"]
    session = scripted.conversations[convo_id].session
    assert session.mcp.connected
    with live.client(token) as c:
        assert c.delete(f"/api/chat/{convo_id}").status_code == 204
    assert convo_id not in scripted.conversations and not session.mcp.connected
    assert chat(live, token, "again", convo_id).json()["code"] == "NOT_FOUND"

    convo_id = chat(live, token, "cart?").json()["conversation_id"]
    session = scripted.conversations[convo_id].session
    scripted.conversations[convo_id].last_used -= 10_000   # pretend it went idle long ago
    deadline = time.time() + 40
    while convo_id in scripted.conversations and time.time() < deadline:
        time.sleep(0.2)
    assert convo_id not in scripted.conversations and not session.mcp.connected


def wait_until_dropped(pool, convo_id, seconds=15):
    deadline = time.time() + seconds
    while convo_id in pool.conversations and time.time() < deadline:
        time.sleep(0.2)
    return convo_id not in pool.conversations


def test_conversation_resumes_from_postgres(live, scripted):
    alice, bob = live.user(), live.user()
    convo_id = chat(live, alice, "what's in my cart?").json()["conversation_id"]

    # Drop it from memory (the idle reaper; a restart would do the same).
    scripted.conversations[convo_id].last_used -= 10_000
    assert wait_until_dropped(scripted, convo_id)

    # Another user still can't use it, even though it now has to come from Postgres.
    assert chat(live, bob, "hi", convo_id).json()["code"] == "NOT_FOUND"

    # The owner continues where they left off: the earlier messages are back in Genie's history.
    r = chat(live, alice, "and now?", convo_id)
    assert r.status_code == 200 and r.json()["conversation_id"] == convo_id
    history = scripted.conversations[convo_id].session.history
    assert history[0] == {"role": "user", "content": "what's in my cart?"}
    roles = [row["role"] for row in live.sql(
        "SELECT role FROM chat_messages WHERE conversation_id = $1 ORDER BY id", convo_id)]
    assert roles.count("user") == 2 and roles[0] == "user"

    # An ended chat can't be resumed.
    with live.client(alice) as c:
        assert c.delete(f"/api/chat/{convo_id}").status_code == 204
    assert chat(live, alice, "again", convo_id).json()["code"] == "NOT_FOUND"


def test_per_user_conversation_cap(live, scripted):
    token = live.user()
    ids = [chat(live, token, "cart?").json()["conversation_id"] for _ in range(4)]  # cap is 3
    in_memory = [i for i in ids if i in scripted.conversations]
    assert in_memory == ids[1:]       # the oldest idle one was closed to make room
    r = chat(live, token, "back to the first one", ids[0])
    assert r.status_code == 200       # ...but it can still be resumed
    assert ids[1] not in scripted.conversations


def test_genie_knows_the_users_usual(live, scripted):
    token = live.user(diet="veg")
    with live.client(token) as c:
        c.post("/api/cart/items", json={"dish_id": "D0001"})
        cnf = c.post("/api/orders/preview").json()["confirmation_id"]
        assert c.post("/api/orders", json={"confirmation_id": cnf}).status_code == 201
    convo_id = chat(live, token, "what's in my cart?").json()["conversation_id"]
    usual = scripted.conversations[convo_id].session.usual
    assert [u["dish_id"] for u in usual] == ["D0001"] and usual[0]["allowed_for_you"] is True


class EagerAdder(ScriptedLLM):
    """A model that always tries to put D0001 in the cart, whatever the user said."""

    async def chat(self, messages, tools, on_text=None):
        if messages[-1]["role"] == "user" and tools:
            args = '{"dish_id": "D0001", "qty": 3}'
            call = SimpleNamespace(id="call_1", function=SimpleNamespace(name="add_to_cart", arguments=args),
                                   model_dump=lambda: {"id": "call_1", "type": "function",
                                                       "function": {"name": "add_to_cart", "arguments": args}})
            return LLMReply(content="", tool_calls=[call], prompt_tokens=10, completion_tokens=5)
        return LLMReply(content="Here are some options.", tool_calls=[], prompt_tokens=10, completion_tokens=5)


# The guard in code: a filter ("rate should be above 1000") never changes the cart, a real request does.
def test_cart_changes_only_when_the_user_asks(live, scripted):
    scripted.session_factory = lambda token: GenieSession(token, llm=EagerAdder(delay=0))
    token = live.user(diet="veg")
    convo = chat(live, token, "show me masala dosa options").json()["conversation_id"]
    chat(live, token, "rate should be above 1000", convo)
    with live.client(token) as c:
        assert c.get("/api/cart").json()["items"] == []
    chat(live, token, "add the masala dosa", convo)
    with live.client(token) as c:
        assert [i["dish_id"] for i in c.get("/api/cart").json()["items"]] == ["D0001"]


class Searcher(ScriptedLLM):
    """A model that searches for dosa, then answers in one sentence."""

    async def chat(self, messages, tools, on_text=None):
        if messages[-1]["role"] == "user" and tools:
            args = '{"dish_query": "dosa"}'
            call = SimpleNamespace(id="call_1", function=SimpleNamespace(name="search_restaurants", arguments=args),
                                   model_dump=lambda: {"id": "call_1", "type": "function",
                                                       "function": {"name": "search_restaurants", "arguments": args}})
            return LLMReply(content="", tool_calls=[call], prompt_tokens=10, completion_tokens=5)
        return LLMReply(content="Here are some dosa places.", tool_calls=[], prompt_tokens=10, completion_tokens=5)


# The web app gets the search results as data (for restaurant cards), already filtered for this user.
def test_search_results_are_streamed_for_cards(live, scripted):
    scripted.session_factory = lambda token: GenieSession(token, llm=Searcher(delay=0))
    token = live.user(diet="veg", city="Bengaluru")
    events = []
    with httpx.stream("POST", f"{live.base_url}/api/chat", json={"message": "show me dosa places"},
                      headers={"Authorization": f"Bearer {token}"}, timeout=30) as r:
        event = None
        for line in r.iter_lines():
            if line.startswith("event:"):
                event = line.split(":", 1)[1].strip()
            elif line.startswith("data:") and event:
                events.append((event, json.loads(line.split(":", 1)[1])))
    results = [data for kind, data in events if kind == "results"]
    assert len(results) == 1 and results[0]["tool"] == "search_restaurants"
    restaurants = results[0]["data"]["restaurants"]
    assert restaurants and all(r["city"] == "Bengaluru" for r in restaurants)
    assert all(d["veg_type"] == "veg" for r in restaurants for d in r["top_matches"])   # filtered for a veg user
