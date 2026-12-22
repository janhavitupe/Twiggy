"""Neon Auth tokens, checked against a local stand-in for its JWKS endpoint."""
import time
import uuid

import httpx
import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from starlette.applications import Starlette
from starlette.responses import JSONResponse
from starlette.routing import Route

from app.auth import NeonAuth
from app.main import create_app
from tests.server import free_port, serve
from tests.test_http import session

KEY, OTHER_KEY = Ed25519PrivateKey.generate(), Ed25519PrivateKey.generate()
PROFILE = {"diet": "veg", "city": "Bangalore", "address": "12 MG Road", "allergens": ["Peanuts"],
           "default_budget": 500}


@pytest.fixture(scope="module")
def issuer():
    jwk = {**jwt.algorithms.OKPAlgorithm.to_jwk(KEY.public_key(), as_dict=True),
           "kid": "k1", "alg": "EdDSA"}
    app = Starlette(routes=[Route("/db/auth/.well-known/jwks.json",
                                  lambda request: JSONResponse({"keys": [jwk]}))])
    with serve(app) as url:
        yield url


@pytest.fixture(scope="module")
def url(db_url, issuer):
    with serve(create_app(db_url, neon_auth=NeonAuth(f"{issuer}/db/auth"))) as base:
        yield base


@pytest.fixture
def sign(issuer):
    def make(key=KEY, sub=None, **changes):
        now = int(time.time())
        claims = {"sub": sub or str(uuid.uuid4()), "iss": issuer, "aud": issuer, "iat": now,
                  "exp": now + 900, "role": "authenticated", "banned": False, **changes}
        return jwt.encode(claims, key, "EdDSA", headers={"kid": "k1"})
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
