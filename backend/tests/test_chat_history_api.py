# Saved chats over real HTTP and Postgres: the list (GET /api/chat), reading one back
# (GET /api/chat/{id}/messages), privacy between users, and ended chats. The model is the scripted one.

import pytest

from app.errors import AppError
from app.genie_agent import GenieSession
from tests.conftest import ScriptedLLM

pytestmark = pytest.mark.usefixtures("live")

REPLY = "Your cart is empty. What would you like?"   # what ScriptedLLM answers


def chat(live, token, message, conversation_id=None) -> str:
    with live.client(token) as c:
        r = c.post("/api/chat", params={"stream": "false"},
                   json={"message": message, "conversation_id": conversation_id})
        assert r.status_code == 200, r.text
        return r.json()["conversation_id"]


def chats(live, token) -> list[dict]:
    with live.client(token) as c:
        r = c.get("/api/chat")
        assert r.status_code == 200, r.text
        return r.json()


def messages(live, token, convo_id):
    with live.client(token) as c:
        return c.get(f"/api/chat/{convo_id}/messages")


def test_chats_are_listed_newest_first_with_a_title(live, scripted):
    token = live.user()
    first = chat(live, token, "what's in my cart?")
    second = chat(live, token, "  a   much longer first message about paneer biryani for the whole office team today  ")
    listed = chats(live, token)
    assert [c["id"] for c in listed] == [second, first]
    assert listed[1]["title"] == "what's in my cart?" and listed[1]["messages"] == 1
    assert listed[0]["title"].startswith("a much longer first message") and listed[0]["title"].endswith("…")
    assert len(listed[0]["title"]) <= 60 and listed[0]["ended"] is False


def test_a_chat_reads_back_in_order(live, scripted):
    token = live.user()
    convo = chat(live, token, "what's in my cart?")
    chat(live, token, "and now?", convo)
    r = messages(live, token, convo)
    assert r.status_code == 200
    body = r.json()
    assert body["id"] == convo and body["ended"] is False
    assert [(m["role"], m["text"]) for m in body["messages"]] == [
        ("user", "what's in my cart?"), ("genie", REPLY), ("user", "and now?"), ("genie", REPLY)]
    assert chats(live, token)[0]["messages"] == 2


def test_chats_are_private(live, scripted):
    alice, bob = live.user(), live.user()
    convo = chat(live, alice, "what's in my cart?")
    assert chats(live, bob) == []
    r = messages(live, bob, convo)
    assert r.status_code == 404 and r.json()["code"] == "NOT_FOUND"
    assert messages(live, alice, "conv_doesnotexist").status_code == 404   # same answer as someone else's


def test_chat_history_needs_a_login(live):
    with live.client() as c:
        assert c.get("/api/chat").status_code == 401
        assert c.get("/api/chat/conv_x/messages").status_code == 401


def test_an_ended_chat_is_listed_and_readable_but_marked_ended(live, scripted):
    token = live.user()
    convo = chat(live, token, "what's in my cart?")
    with live.client(token) as c:
        assert c.delete(f"/api/chat/{convo}").status_code == 204
    assert chats(live, token)[0]["ended"] is True
    body = messages(live, token, convo).json()
    assert body["ended"] is True and body["messages"][0]["text"] == "what's in my cart?"


def test_orders_list_takes_a_limit(live):
    token = live.user()
    with live.client(token) as c:
        assert c.get("/api/orders", params={"limit": 50}).status_code == 200
        assert c.get("/api/orders", params={"limit": 101}).status_code == 422
        assert c.get("/api/orders", params={"limit": 0}).status_code == 422


class FailsOnce:
    """A model whose first call fails like a used-up daily quota, then works like ScriptedLLM."""

    def __init__(self):
        self.inner, self.model, self.failed = ScriptedLLM(delay=0), "flaky", False

    async def chat(self, messages, tools, on_text=None):
        if not self.failed:
            self.failed = True
            raise AppError("LLM_DAILY_LIMIT", "Genie has used up today's free AI quota.", 503)
        return await self.inner.chat(messages, tools, on_text)


# A failed turn keeps the user's message (then the error), in order; the chat carries on afterwards.
def test_a_failed_turn_keeps_the_message_then_the_error(live, scripted):
    scripted.session_factory = lambda token: GenieSession(token, llm=FailsOnce())
    token = live.user()
    with live.client(token) as c:
        r = c.post("/api/chat", params={"stream": "false"}, json={"message": "paneer biryani please"})
    assert r.status_code == 502 and r.json()["code"] == "LLM_DAILY_LIMIT"
    convo = chats(live, token)[0]
    assert convo["title"] == "paneer biryani please"

    chat(live, token, "trying again", convo["id"])
    shown = [(m["role"], m["text"]) for m in messages(live, token, convo["id"]).json()["messages"]]
    assert shown == [("user", "paneer biryani please"), ("error", "Genie has used up today's free AI quota."),
                     ("user", "trying again"), ("genie", REPLY)]
    history = scripted.conversations[convo["id"]].session.history
    assert [m["role"] for m in history][:2] == ["user", "user"]   # no half-finished tool steps left behind
