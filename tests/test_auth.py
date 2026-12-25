"""Neon Auth tokens, checked against a local stand-in for its JWKS endpoint."""
import time
import uuid

import httpx
import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from app.auth import NeonAuth
from app.main import create_app
from tests.fake_neon import KEY, fake_neon, make_jwt
from tests.server import free_port, serve
from tests.test_http import session

OTHER_KEY = Ed25519PrivateKey.generate()
PROFILE = {"diet": "veg", "city": "Bangalore", "address": "12 MG Road", "allergens": ["Peanuts"],
           "default_budget": 500}


@pytest.fixture(scope="module")
def neon():
    return fake_neon()


@pytest.fixture(scope="module")
def issuer(neon):
    with serve(neon) as url:
        yield url


@pytest.fixture(scope="module")
def url(db_url, issuer):
    with serve(create_app(db_url, neon_auth=NeonAuth(f"{issuer}/db/auth"))) as base:
        yield base


@pytest.fixture
def sign(issuer):
    def make(key=KEY, sub=None, **changes):
        return make_jwt(issuer, sub or str(uuid.uuid4()), key, **changes)
    return make


def api(url, token):
    return httpx.Client(base_url=url, headers={"Authorization": f"Bearer {token}"})


def test_sign_up_to_mcp(url, sign):
    with api(url, sign()) as http:
        assert http.get("/api/profile").json()["code"] == "PROFILE_REQUIRED"
        assert http.post("/api/tokens").json()["code"] == "PROFILE_REQUIRED"
        saved = http.put("/api/profile", json=PROFILE).json()
        assert (saved["city"], saved["allergens"]) == ("Bengaluru", ["peanut"])
        assert http.get("/api/profile").json() == saved
        token = http.post("/api/tokens").json()["token"]

    async def steps(call, client):
        return await call("view_cart")
    assert session(url, token, steps)["allergens_avoided"] == ["peanut"]


def test_same_person_keeps_one_profile(url, sign, db):
    sub = str(uuid.uuid4())
    for diet in ("veg", "jain"):  # two sign-ins
        with api(url, sign(sub=sub)) as http:
            assert http.put("/api/profile", json={**PROFILE, "diet": diet}).status_code == 200
    rows = db.execute("SELECT diet FROM users WHERE auth_user_id = %s", (sub,)).fetchall()
    assert rows == [{"diet": "jain"}]


def test_two_people_are_isolated(url, sign, dish):
    ok = dish("d.allergens = '{}' AND d.veg_type = 'veg'")
    with api(url, sign()) as first, api(url, sign()) as second:
        for http in (first, second):
            http.put("/api/profile", json=PROFILE).raise_for_status()
        first.post("/api/cart/items", json={"dish_id": ok["id"]}).raise_for_status()
        assert second.get("/api/cart").json()["items"] == []


def test_bad_neon_tokens_are_401(url, sign, issuer):
    sub = str(uuid.uuid4())
    with api(url, sign(sub=sub)) as http:
        http.put("/api/profile", json=PROFILE).raise_for_status()
    now = int(time.time())
    bad = {
        "expired": sign(sub=sub, exp=now - 60),
        "wrong key": sign(OTHER_KEY, sub=sub),
        "wrong issuer": sign(sub=sub, iss="https://evil.example"),
        "wrong audience": sign(sub=sub, aud="https://evil.example"),
        "anonymous role": sign(sub=sub, role="anonymous"),
        "banned": sign(sub=sub, banned=True),
        "unsigned": jwt.encode({"sub": sub, "iss": issuer, "aud": issuer, "exp": now + 900,
                                "role": "authenticated"}, None, "none", headers={"kid": "k1"}),
        "garbage": "nope",
    }
    for name, token in bad.items():
        with api(url, token) as http:
            assert http.get("/api/profile").status_code == 401, name
            assert http.put("/api/profile", json=PROFILE).status_code == 401, name


def test_eval_token_cannot_write_a_profile(url):
    token = httpx.post(f"{url}/api/eval/token", json={"diet": "veg"}).json()["token"]
    with api(url, token) as http:
        assert http.get("/api/profile").status_code == 200
        assert http.put("/api/profile", json=PROFILE).status_code == 401


@pytest.mark.parametrize("change", [{"city": "Paris"}, {"address": " "}, {"default_budget": 0}])
def test_invalid_profiles(url, sign, change):
    with api(url, sign()) as http:
        assert http.put("/api/profile", json={**PROFILE, **change}).status_code == 422


def test_unreachable_neon_auth_is_503(db_url, sign):
    dead = NeonAuth(f"http://127.0.0.1:{free_port()}/db/auth")
    with serve(create_app(db_url, neon_auth=dead)) as url, api(url, sign()) as http:
        assert http.get("/api/profile").status_code == 503


# ---------- signup, login and the browser session ----------

PASSWORD = "correct horse"


@pytest.fixture
def account(url, monkeypatch):
    """Sign up a new person from their own IP address; returns (client, email)."""
    monkeypatch.setenv("RAILWAY_ENVIRONMENT_NAME", "test")  # so X-Real-IP is read
    clients = []

    def make(profile=PROFILE):
        ip = f"10.{uuid.uuid4().int % 250}.{uuid.uuid4().int % 250}.{uuid.uuid4().int % 250}"
        http = httpx.Client(base_url=url, headers={"X-Real-IP": ip}, timeout=20)
        clients.append(http)
        email = f"{uuid.uuid4().hex}@example.com"
        reply = http.post("/api/auth/signup", json={"email": email, "password": PASSWORD, "name": "Asha"})
        assert (reply.status_code, reply.json()) == (200, {"has_profile": False}), reply.text
        if profile:
            http.put("/api/profile", json=profile).raise_for_status()
        return http, email
    yield make
    for http in clients:
        http.close()


def test_signup_login_edit_profile_logout(account, db):
    http, email = account(profile=None)
    assert http.get("/api/profile").json()["code"] == "PROFILE_REQUIRED"
    http.put("/api/profile", json=PROFILE).raise_for_status()
    edited = {**PROFILE, "diet": "jain", "allergens": ["milk"], "address": "7 Park Street",
              "default_budget": 800, "city": "Pune"}
    http.put("/api/profile", json=edited).raise_for_status()
    http.post("/api/auth/logout")
    assert http.get("/api/profile").status_code == 401
    reply = http.post("/api/auth/login", json={"email": email.upper(), "password": PASSWORD})
    assert reply.json() == {"has_profile": True}
    profile = http.get("/api/profile").json()
    assert (profile["diet"], profile["allergens"], profile["address"], profile["default_budget"],
            profile["city"]) == ("jain", ["dairy"], "7 Park Street", 800, "Pune")


def test_logout_ends_a_copied_session(account):
    http, _ = account()
    copied = dict(http.cookies)
    http.post("/api/auth/logout")
    assert httpx.get(f"{http.base_url}/api/profile", cookies=copied).status_code == 401


def test_session_cookie_is_httponly_and_hashed(account, db):
    http, email = account()
    header = http.post("/api/auth/login", json={"email": email, "password": PASSWORD}).headers["set-cookie"]
    assert "HttpOnly" in header and "SameSite=lax" in header
    stored = [r["token_hash"] for r in db.execute("SELECT token_hash FROM sessions")]
    assert http.cookies["twiggy_session"] not in stored


def test_passwords_and_emails_never_reach_our_tables(account, db):
    _, email = account()
    for table in ("users", "sessions", "api_tokens"):
        text = str(db.execute(f"SELECT * FROM {table}").fetchall())
        assert email not in text and PASSWORD not in text and "Asha" not in text


def test_login_errors(account):
    http, email = account()
    wrong = http.post("/api/auth/login", json={"email": email, "password": "wrong password"})
    unknown = http.post("/api/auth/login", json={"email": "nobody@example.com", "password": PASSWORD})
    assert wrong.status_code == unknown.status_code == 401
    assert wrong.json() == unknown.json()  # does not reveal which emails exist
    signup = {"email": email, "password": PASSWORD, "name": "B"}
    assert http.post("/api/auth/signup", json=signup).json()["code"] == "EMAIL_TAKEN"
    short = http.post("/api/auth/signup", json={**signup, "email": "n@example.com", "password": "short"})
    assert short.status_code == 422


def test_login_is_rate_limited_per_account_and_ip(account):
    http, email = account()
    body = {"email": email, "password": "wrong password"}
    codes = [http.post("/api/auth/login", json=body).status_code for _ in range(6)]
    assert codes == [401] * 5 + [429]
    # Even the right password must wait here, but the owner can still log in from elsewhere.
    right = {"email": email, "password": PASSWORD}
    assert http.post("/api/auth/login", json=right).status_code == 429
    elsewhere = httpx.post(f"{http.base_url}/api/auth/login", json=right,
                           headers={"X-Real-IP": "192.0.2.77"})
    assert elsewhere.status_code == 200


def test_login_retries_when_neon_is_busy(account, neon):
    http, email = account()
    neon.state.busy.append(1)
    assert http.post("/api/auth/login", json={"email": email, "password": PASSWORD}).status_code == 200


def test_cross_site_requests_are_refused(account):
    http, _ = account()
    evil = http.put("/api/profile", json=PROFILE, headers={"Origin": "https://evil.example"})
    assert evil.status_code == 403
    same = str(http.base_url).rstrip("/")
    assert http.put("/api/profile", json=PROFILE, headers={"Origin": same}).status_code == 200


def test_logged_in_users_cannot_see_each_others_carts_or_orders(account, dish):
    ok = dish("d.allergens = '{}' AND d.veg_type = 'veg'")
    (first, _), (second, _) = account(), account()
    first.post("/api/cart/items", json={"dish_id": ok["id"]}).raise_for_status()
    assert second.get("/api/cart").json()["items"] == []
    cid = first.post("/api/orders/preview").json()["confirmation_id"]
    assert second.post("/api/orders", json={"confirmation_id": cid}).status_code == 404
    order = first.post("/api/orders", json={"confirmation_id": cid}).json()["order_id"]
    assert second.get(f"/api/orders/{order}").status_code == 404
    assert second.post(f"/api/orders/{order}/cancel").status_code == 404
    assert first.get(f"/api/orders/{order}").status_code == 200


# ---------- the web app on its own domain ----------

WEB = "https://genie.example"


@pytest.fixture
def web(db_url, issuer, monkeypatch):
    monkeypatch.setenv("WEB_ORIGIN", f"{WEB}/")
    with serve(create_app(db_url, neon_auth=NeonAuth(f"{issuer}/db/auth"))) as base:
        with httpx.Client(base_url=base, headers={"Origin": WEB}, timeout=20) as http:
            yield http


def test_cors_allows_only_the_web_app(web, url):
    ask = {"Access-Control-Request-Method": "PUT", "Access-Control-Request-Headers": "authorization,content-type"}
    allowed = web.options("/api/profile", headers=ask)
    assert allowed.status_code == 200 and allowed.headers["access-control-allow-origin"] == WEB
    assert "access-control-allow-credentials" not in allowed.headers
    for other in ("https://evil.example", "https://genie.example.evil.example", "http://genie.example", "null"):
        for reply in (web.options("/api/profile", headers={**ask, "Origin": other}),
                      web.get("/health", headers={"Origin": other})):
            assert "access-control-allow-origin" not in reply.headers, other
    assert "access-control-allow-origin" not in httpx.get(f"{url}/health", headers={"Origin": WEB}).headers


def test_web_app_session_travels_in_a_header(web):
    body = {"email": f"{uuid.uuid4().hex}@example.com", "password": PASSWORD, "name": "Asha"}
    session = web.post("/api/auth/signup", json=body).json()["session"]
    web.cookies.clear()
    assert web.get("/api/profile").status_code == 401
    web.headers["Authorization"] = f"Bearer {session}"
    web.put("/api/profile", json=PROFILE).raise_for_status()
    assert web.get("/api/chat").json()["messages"] == []
    assert web.get("/api/orders/latest").status_code == 404
    token = web.post("/api/tokens").json()["token"]
    assert web.get("/api/chat", headers={"Authorization": f"Bearer {token}"}).status_code == 401
    web.post("/api/auth/logout").raise_for_status()
    assert web.get("/api/profile").status_code == web.get("/api/chat").status_code == 401


def test_session_is_not_in_the_body_for_other_origins(web):
    body = {"email": f"{uuid.uuid4().hex}@example.com", "password": PASSWORD, "name": "Asha"}
    assert "session" not in web.post("/api/auth/signup", json=body, headers={"Origin": "https://evil.example"}).json()


def test_disconnecting_assistants_ends_only_my_tokens(account):
    (me, _), (other, _) = account(), account()
    mine = [me.post("/api/tokens").json()["token"] for _ in range(2)]
    theirs = other.post("/api/tokens").json()["token"]

    def works(token):
        return httpx.get(f"{me.base_url}/api/cart", headers={"Authorization": f"Bearer {token}"}).status_code
    assert [works(t) for t in (*mine, theirs)] == [200, 200, 200]
    refused = httpx.delete(f"{me.base_url}/api/tokens", headers={"Authorization": f"Bearer {mine[0]}"})
    assert refused.status_code == 401
    me.delete("/api/tokens").raise_for_status()
    assert [works(t) for t in (*mine, theirs)] == [401, 401, 200]
    assert me.get("/api/chat").status_code == 200  # the browser login is separate
