# Logging: each user's actions and failures are logged (to stderr, via logging), and secrets never are.

import asyncio
import logging

import pytest
from fastmcp import Client
from fastmcp.client.transports import StreamableHttpTransport

from app.logging_config import clip, mask_email, short_id

pytestmark = pytest.mark.usefixtures("live")


class Collect(logging.Handler):
    def __init__(self):
        super().__init__()
        self.lines: list[str] = []

    def emit(self, record):
        self.lines.append(f"{record.name} {record.levelname} {record.getMessage()}")


@pytest.fixture
def logs():
    handler = Collect()
    logger = logging.getLogger("twiggy")
    logger.addHandler(handler)
    yield handler.lines
    logger.removeHandler(handler)


def wait_for(lines, *needles, seconds=5.0):
    import time
    deadline = time.time() + seconds
    while time.time() < deadline:
        found = [l for l in lines if all(n in l for n in needles)]
        if found:
            return found
        time.sleep(0.05)
    return []


def test_helpers_hide_personal_details():
    assert short_id("12345678-aaaa-bbbb") == "12345678"
    assert mask_email("krishna@example.com") == "k***@example.com"
    assert clip("a\nb" * 200).endswith("…") and "\n" not in clip("a\nb")


def test_user_actions_and_failures_are_logged_without_secrets(live, logs):
    token = live.user(diet="veg", allergens=["peanut"])
    with live.client(token) as c:
        user = c.get("/api/me/profile")  # identifies the user in later lines
        assert user.status_code == 200
        peanut = live.sql("""SELECT d.id FROM dishes d JOIN restaurants r ON r.id = d.restaurant_id
                             WHERE r.city = 'Bengaluru' AND r.is_open AND 'peanut' = ANY(d.allergens)
                             ORDER BY d.id LIMIT 1""")[0]["id"]
        assert c.post("/api/cart/items", json={"dish_id": peanut}).json()["code"] == "POLICY_VIOLATION"
        c.post("/api/cart/items", json={"dish_id": "D0001"})
        cnf = c.post("/api/orders/preview").json()["confirmation_id"]
        assert c.post("/api/orders", json={"confirmation_id": cnf}).status_code == 201
        assert c.post("/api/orders", json={"confirmation_id": cnf}).json()["code"] == "CONFIRMATION_USED"

    async def mcp_calls():
        transport = StreamableHttpTransport(f"{live.base_url}/mcp", headers={"Authorization": f"Bearer {token}"})
        async with Client(transport) as client:
            await client.call_tool("get_menu", {"restaurant_id": "R001"})
            await client.call_tool("add_to_cart", {"dish_id": peanut}, raise_on_error=False)
    asyncio.run(mcp_calls())

    assert wait_for(logs, "twiggy.auth", "eval token issued")
    assert wait_for(logs, "twiggy.api", "POLICY_VIOLATION", "/api/cart/items")         # REST refusal, with the user
    assert wait_for(logs, "twiggy.orders", "ORDER PLACED")
    assert wait_for(logs, "twiggy.orders", "REJECTED", "already used")
    assert wait_for(logs, "twiggy.mcp", "tool=get_menu ok")
    assert wait_for(logs, "twiggy.mcp", "tool=add_to_cart FAILED code=POLICY_VIOLATION")

    everything = "\n".join(logs)
    assert token not in everything and "twg_" not in everything     # bearer tokens are never logged
    assert "user=-" not in "\n".join(l for l in logs if "POLICY_VIOLATION" in l)  # refusals name the user
