# Google sign-in over real HTTP and Postgres. The one stand-in is Google's signing key: the test makes its own RSA
# key and signs ID tokens with it, so the real checks (signature, audience, issuer, expiry, verified email) all run.

import time
import uuid

import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa

from app import google_auth

pytestmark = pytest.mark.usefixtures("live")

CLIENT_ID = "test-client.apps.googleusercontent.com"
KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)
OTHER_KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)
PROFILE = {"city": "Mumbai", "diet": "veg", "allergens": ["peanut"]}


@pytest.fixture(autouse=True)
def fake_google_keys(monkeypatch):
    monkeypatch.setattr(google_auth, "signing_key", lambda credential: KEY.public_key())


# An ID token like the one Google's button returns. Override any claim to break it.
def google_token(email: str, sub: str | None = None, key=KEY, **claims) -> str:
    now = int(time.time())
    body = {"iss": "https://accounts.google.com", "aud": CLIENT_ID, "sub": sub or uuid.uuid4().hex,
            "email": email, "email_verified": True, "name": "Asha Rao", "iat": now, "exp": now + 600, **claims}
    return jwt.encode(body, key, algorithm="RS256")


def email() -> str:
    return f"g{uuid.uuid4().hex[:10]}@example.com"


def google(live, credential, profile=None):
    with live.client() as c:
        return c.post("/api/auth/google", json={"credential": credential, "profile": profile})


def test_config_gives_the_public_client_id(live):
    with live.client() as c:
        assert c.get("/api/auth/config").json() == {"google_client_id": CLIENT_ID, "password_reset": False}


def test_new_google_user_is_asked_for_a_profile_then_signed_up(live):
    address, sub = email(), "sub-" + uuid.uuid4().hex
    first = google(live, google_token(address, sub))
    assert first.status_code == 409 and first.json()["code"] == "PROFILE_REQUIRED"
    assert first.json()["details"] == {"email": address, "name": "Asha Rao"}

    done = google(live, google_token(address, sub), PROFILE)
    assert done.status_code == 200, done.text
    with live.client(done.json()["token"]) as c:
        p = c.get("/api/me/profile").json()
    assert p["name"] == "Asha Rao" and p["city"] == "Mumbai" and p["allergens"] == ["peanut"]

    # Next time: straight in, same account, no profile needed.
    again = google(live, google_token(address, sub))
    assert again.status_code == 200
    with live.client(again.json()["token"]) as c:
        assert c.get("/api/me/profile").json()["name"] == "Asha Rao"


# Sign-up never verifies the email, so whoever registered it first may be an attacker: linking must lock them out.
def test_google_linking_removes_the_old_password_sessions_and_tokens(live):
    address = email()
    with live.client() as c:
        r = c.post("/api/auth/signup", json={"email": address, "password": "correct horse battery", **PROFILE})
        assert r.status_code == 201
    old_session = r.json()["token"]
    with live.client(old_session) as c:
        old_mcp_token = c.post("/api/me/tokens", json={"label": "old"}).json()["token"]
    signed_in = google(live, google_token(address))
    assert signed_in.status_code == 200
    rows = live.sql("SELECT count(*) AS n, bool_and(google_sub IS NOT NULL) AS linked FROM users WHERE email = $1",
                    address)
    assert rows[0]["n"] == 1 and rows[0]["linked"] is True
    with live.client() as c:
        assert c.post("/api/auth/login", json={"email": address, "password": "correct horse battery"}).status_code == 401
    for token in (old_session, old_mcp_token):
        with live.client(token) as c:
            assert c.get("/api/me/profile").status_code == 401
    with live.client(signed_in.json()["token"]) as c:
        assert c.get("/api/me/profile").status_code == 200


def test_google_only_account_has_no_password_login(live):
    address = email()
    assert google(live, google_token(address), PROFILE).status_code == 200
    with live.client() as c:
        r = c.post("/api/auth/login", json={"email": address, "password": "anything-at-all"})
    assert r.status_code == 401 and r.json()["code"] == "INVALID_CREDENTIALS"


@pytest.mark.parametrize("broken", [
    {"aud": "someone-elses-client.apps.googleusercontent.com"},   # made for another app
    {"iss": "https://evil.example.com"},                            # not from Google
    {"exp": int(time.time()) - 60},                                 # expired
    {"email_verified": False},                                      # unverified email
])
def test_bad_google_tokens_are_refused(live, broken):
    r = google(live, google_token(email(), **broken), PROFILE)
    assert r.status_code == 401 and r.json()["code"] == "INVALID_GOOGLE_TOKEN"


def test_token_signed_by_someone_else_is_refused(live):
    r = google(live, google_token(email(), key=OTHER_KEY), PROFILE)
    assert r.status_code == 401 and r.json()["code"] == "INVALID_GOOGLE_TOKEN"


def test_same_email_from_a_different_google_account_is_refused(live):
    address = email()
    assert google(live, google_token(address, "sub-one"), PROFILE).status_code == 200
    r = google(live, google_token(address, "sub-two"), PROFILE)
    assert r.status_code == 409 and r.json()["code"] == "EMAIL_TAKEN"
