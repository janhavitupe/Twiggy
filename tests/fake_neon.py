"""A local stand-in for Neon Auth: accounts, sessions, JWTs and its JWKS."""
import time
import uuid

import jwt
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from starlette.applications import Starlette
from starlette.responses import JSONResponse
from starlette.routing import Route

KEY = Ed25519PrivateKey.generate()


def make_jwt(issuer, sub, key=KEY, **changes):
    now = int(time.time())
    claims = {"sub": sub, "iss": issuer, "aud": issuer, "iat": now, "exp": now + 900,
              "role": "authenticated", "banned": False, **changes}
    return jwt.encode(claims, key, "EdDSA", headers={"kid": "k1"})


def fake_neon():
    users, sessions, busy = {}, {}, []
    jwk = {**jwt.algorithms.OKPAlgorithm.to_jwk(KEY.public_key(), as_dict=True),
           "kid": "k1", "alg": "EdDSA"}

    def session(sub):
        response = JSONResponse({"user": {"id": sub}})
        sessions[sid := uuid.uuid4().hex] = sub
        response.set_cookie("sid", sid)
        return response

    async def sign_up(request):
        body = await request.json()
        if body["email"] in users:
            return JSONResponse({"code": "USER_ALREADY_EXISTS_USE_ANOTHER_EMAIL"}, 422)
        if len(body["password"]) < 8:
            return JSONResponse({"code": "PASSWORD_TOO_SHORT"}, 400)
        users[body["email"]] = (body["password"], str(uuid.uuid4()))
        return session(users[body["email"]][1])

    async def sign_in(request):
        body = await request.json()
        if busy:
            busy.pop()
            return JSONResponse({"message": "Too many requests"}, 429, {"X-Retry-After": "0"})
        password, sub = users.get(body["email"], (None, None))
        if password != body["password"]:
            return JSONResponse({"code": "INVALID_EMAIL_OR_PASSWORD"}, 401)
        return session(sub)

    def token(request):
        issuer = f"{request.url.scheme}://{request.url.netloc}"
        return JSONResponse({"token": make_jwt(issuer, sessions[request.cookies["sid"]])})

    app = Starlette(routes=[
        Route("/db/auth/.well-known/jwks.json", lambda request: JSONResponse({"keys": [jwk]})),
        Route("/db/auth/sign-up/email", sign_up, methods=["POST"]),
        Route("/db/auth/sign-in/email", sign_in, methods=["POST"]),
        Route("/db/auth/token", token)])
    app.state.busy = busy  # append to it to make the next sign-in answer 429
    return app
