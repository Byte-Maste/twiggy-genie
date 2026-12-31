# Emails (confirm address, reset password) and deletion with retention, over real HTTP, PostgreSQL and SMTP.
# The mail server is a tiny real SMTP server in this file, so the app's own sending code runs.

import asyncio
import re
import secrets
import socketserver
import threading
import time
from email import message_from_bytes, policy

import pytest

from app import retention
from app.config import settings
from tests.test_google_auth import fake_google_keys, google, google_token  # noqa: F401 (fixture)

pytestmark = pytest.mark.usefixtures("live")

PASSWORD = "correct horse battery"


# Just enough SMTP to receive a message.
class Mailbox(socketserver.StreamRequestHandler):
    received: list = []

    def handle(self):
        self.wfile.write(b"220 test\r\n")
        while line := self.rfile.readline():
            command = line[:4].upper()
            if command == b"DATA":
                self.wfile.write(b"354 go\r\n")
                body = b""
                while (part := self.rfile.readline()) != b".\r\n":
                    body += part
                Mailbox.received.append(message_from_bytes(body, policy=policy.default))
            if command == b"QUIT":
                self.wfile.write(b"221 bye\r\n")
                return
            self.wfile.write(b"250 ok\r\n")


@pytest.fixture
def mail(live, monkeypatch):
    server = socketserver.ThreadingTCPServer(("127.0.0.1", 0), Mailbox)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    s = settings()
    monkeypatch.setattr(s, "smtp_host", "127.0.0.1")
    monkeypatch.setattr(s, "smtp_port", server.server_address[1])
    monkeypatch.setattr(s, "smtp_starttls", False)
    monkeypatch.setattr(s, "email_from", "Twiggy Genie <genie@example.com>")
    monkeypatch.setattr(s, "public_url", "https://twiggy.example.com")
    Mailbox.received = []
    yield Mailbox
    server.shutdown()
    server.server_close()


# The secret from the newest link of this kind sent to this address (waits: sending is in the background).
def link_token(mail, to: str, kind: str) -> str:
    deadline = time.time() + 10
    while time.time() < deadline:
        for m in reversed(mail.received):
            found = re.search(rf"https://twiggy\.example\.com/app/#{kind}=([\w-]+)", m.get_content())
            if m["To"] == to and found:
                return found[1]
        time.sleep(0.05)
    raise AssertionError(f"no {kind} email for {to}")


def signup(live) -> tuple[str, str]:
    address = f"a{secrets.token_hex(5)}@example.com"
    with live.client() as c:
        r = c.post("/api/auth/signup", json={"email": address, "password": PASSWORD, "city": "Pune", "diet": "veg"})
    assert r.status_code == 201, r.text
    return address, r.json()["token"]


def login(live, address, password=PASSWORD):
    with live.client() as c:
        return c.post("/api/auth/login", json={"email": address, "password": password})


def post(live, token, path, body=None):
    with live.client(token) as c:
        return c.post(path, json=body)


# Run one pass of the eraser on the server's own event loop, the way main.py runs it (the pool belongs to that loop).
def purge(live) -> int:
    server_loop = live.app.state.agent_pool.tasks[0].get_loop()
    return asyncio.run_coroutine_threadsafe(retention.purge(), server_loop).result(timeout=20)


# ---------- confirm the address ----------

def test_confirming_the_email(live, mail):
    address, token = signup(live)
    secret = link_token(mail, address, "verify")
    with live.client(token) as c:
        assert c.get("/api/me/account").json()["email_verified"] is False
    # Someone else's click must not confirm it: only the account that is signed in can use the link.
    _, other = signup(live)
    assert post(live, other, "/api/auth/verify", {"token": secret}).json()["code"] == "INVALID_LINK"
    assert post(live, None, "/api/auth/verify", {"token": secret}).status_code == 401
    assert post(live, token, "/api/auth/verify", {"token": secret}).status_code == 204
    assert post(live, token, "/api/auth/verify", {"token": secret}).json()["code"] == "INVALID_LINK"   # once
    with live.client(token) as c:
        assert c.get("/api/me/account").json()["email_verified"] is True


def test_linking_google_keeps_a_confirmed_password(live, mail):
    address, token = signup(live)
    assert post(live, token, "/api/auth/verify", {"token": link_token(mail, address, "verify")}).status_code == 204
    assert google(live, google_token(address)).status_code == 200
    assert login(live, address).status_code == 200


def test_unconfirmed_accounts_can_be_refused(live, mail, monkeypatch):
    monkeypatch.setattr(settings(), "require_email_verification", True)
    _, token = signup(live)
    for path, body in [("/api/chat", {"message": "hi"}), ("/api/orders", {"confirmation_id": "cnf_x"}),
                       ("/api/me/tokens", {"label": "x"})]:
        r = post(live, token, path, body)
        assert r.status_code == 403 and r.json()["code"] == "EMAIL_NOT_VERIFIED", path
    # The judges' eval users have no mailbox, so they always count as confirmed.
    assert post(live, live.user(), "/api/orders", {"confirmation_id": "cnf_x"}).json()["code"] == "INVALID_CONFIRMATION"


# ---------- forgotten password ----------

def test_password_reset(live, mail):
    address, token = signup(live)
    assert post(live, None, "/api/auth/forgot", {"email": address}).status_code == 204
    secret = link_token(mail, address, "reset")
    assert post(live, None, "/api/auth/reset", {"token": secret, "password": "a brand new one"}).status_code == 204
    assert post(live, None, "/api/auth/reset", {"token": secret, "password": "once more"}).json()["code"] == "INVALID_LINK"
    assert login(live, address).status_code == 401
    assert login(live, address, "a brand new one").status_code == 200
    with live.client(token) as c:   # everyone who was signed in is signed out
        assert c.get("/api/me/profile").status_code == 401


def test_reset_links_expire_and_do_not_reveal_accounts(live, mail):
    assert post(live, None, "/api/auth/forgot", {"email": f"no{secrets.token_hex(4)}@example.com"}).status_code == 204
    address, _ = signup(live)
    post(live, None, "/api/auth/forgot", {"email": address})
    secret = link_token(mail, address, "reset")
    live.sql("""UPDATE email_links SET expires_at = now() - interval '1 second'
                WHERE user_id = (SELECT id FROM users WHERE email = $1)""", address)
    assert post(live, None, "/api/auth/reset", {"token": secret, "password": "a brand new one"}).status_code == 400
    assert login(live, address).status_code == 200


def test_without_a_mail_server_reset_says_so(live):
    r = post(live, None, "/api/auth/forgot", {"email": "someone@example.com"})
    assert r.status_code == 503 and r.json()["code"] == "EMAIL_DISABLED"


# ---------- deleting ----------

def delete(live, token, password=PASSWORD):
    return post(live, token, "/api/me/account/delete", {"confirm": "DELETE", "password": password})


def test_a_deleted_account_comes_back_when_signing_in(live):
    address, token = signup(live)
    assert delete(live, token, "wrong password").json()["code"] == "WRONG_PASSWORD"
    assert delete(live, live.user()).status_code == 403        # never with an MCP token
    assert delete(live, token).status_code == 204
    with live.client(token) as c:
        assert c.get("/api/me/profile").status_code == 401
    assert login(live, address).json()["restored"] is True
    assert login(live, address).json()["restored"] is False


def test_data_is_kept_30_days_then_erased_with_the_orders(live, scripted):
    api_token = live.user(diet="veg")
    with live.client(api_token) as c:
        c.post("/api/cart/items", json={"dish_id": "D0001"})
        cnf = c.post("/api/orders/preview").json()["confirmation_id"]
        order_id = c.post("/api/orders", json={"confirmation_id": cnf}).json()["order_id"]
        c.post("/api/chat", params={"stream": "false"}, json={"message": "cart?"})
    user_id = live.sql("SELECT user_id FROM orders WHERE id = $1::text::uuid", order_id)[0]["user_id"]
    live.sql("UPDATE users SET deletion_requested_at = now() - interval '29 days' WHERE id = $1", user_id)
    purge(live)
    assert live.sql("SELECT 1 FROM orders WHERE user_id = $1", user_id)
    live.sql("UPDATE users SET deletion_requested_at = now() - interval '31 days' WHERE id = $1", user_id)
    assert purge(live) >= 1
    assert not live.sql("SELECT 1 FROM users WHERE id = $1", user_id)
    for table in ("orders", "order_previews", "profiles", "conversations", "carts", "api_tokens"):
        assert not live.sql(f"SELECT 1 FROM {table} WHERE user_id = $1", user_id), table


def test_a_deleted_chat_disappears_now_and_is_erased_later(live, scripted):
    alice, bob = live.user(), live.user()
    with live.client(alice) as a, live.client(bob) as b:
        convo = a.post("/api/chat", params={"stream": "false"}, json={"message": "cart?"}).json()["conversation_id"]
        assert b.delete(f"/api/chat/{convo}/messages").status_code == 404
        assert a.delete(f"/api/chat/{convo}/messages").status_code == 204
        assert a.get("/api/chat").json() == [] and a.get(f"/api/chat/{convo}/messages").status_code == 404
        assert a.post("/api/chat", json={"message": "hi", "conversation_id": convo}).status_code == 404
    purge(live)
    assert live.sql("SELECT 1 FROM conversations WHERE id = $1", convo)
    live.sql("UPDATE conversations SET deleted_at = now() - interval '31 days' WHERE id = $1", convo)
    purge(live)
    assert not live.sql("SELECT 1 FROM conversations WHERE id = $1", convo)
    assert not live.sql("SELECT 1 FROM chat_messages WHERE conversation_id = $1", convo)
