"""Neon Auth: sign people up and in, and verify its access tokens (Ed25519 JWTs, 15 minutes).

Neon Auth stores the salted password hashes. Twiggy passes passwords through and never keeps them.
"""
import asyncio
import os
from pathlib import Path
from urllib.parse import urlsplit

import httpx2
import jwt
from dotenv import load_dotenv


def load_env():
    """Read the .env.local that `neon deploy` writes. Variables already set win."""
    load_dotenv(Path(__file__).parent.parent / ".env.local")


class AuthError(Exception):
    def __init__(self, status, code, message):
        super().__init__(message)
        self.status, self.code, self.message = status, code, message


UNAVAILABLE = AuthError(503, "AUTH_UNAVAILABLE", "Sign-in is unavailable. Try again shortly.")


class NeonAuth:
    def __init__(self, base_url, jwks_url=None):
        parts = urlsplit(base_url)
        self.base_url = base_url
        self.origin = f"{parts.scheme}://{parts.netloc}"  # Neon uses this as iss and aud
        self.keys = jwt.PyJWKClient(jwks_url or f"{base_url}/.well-known/jwks.json", timeout=10)

    @classmethod
    def from_env(cls):
        base = os.environ.get("NEON_AUTH_BASE_URL")
        return cls(base, os.environ.get("NEON_AUTH_JWKS_URL")) if base else None

    def subject(self, token):
        """The Neon Auth user id, or None if the token is not a signed-in user's."""
        try:
            claims = jwt.decode(
                token, self.keys.get_signing_key_from_jwt(token).key, algorithms=["EdDSA"],
                issuer=self.origin, audience=self.origin, leeway=10,
                options={"require": ["exp", "iss", "aud", "sub"]})
        except jwt.PyJWKClientConnectionError:
            raise  # Neon Auth is unreachable: that is not the caller's fault
        except jwt.PyJWTError:
            return None
        # Neon signs anonymous Data API tokens with the same key.
        if claims.get("role") != "authenticated" or claims.get("banned"):
            return None
        return claims["sub"]

    async def sign_up(self, email, password, name):
        return await self._enter("/sign-up/email", {"email": email, "password": password, "name": name})

    async def sign_in(self, email, password):
        return await self._enter("/sign-in/email", {"email": email, "password": password})

    async def _enter(self, path, body):
        """Sign up or in, and return the Neon Auth user id."""
        # Neon Auth only answers trusted origins; localhost is trusted by default.
        origin = os.environ.get("NEON_AUTH_ORIGIN", "http://localhost:3000")
        try:
            async with httpx2.AsyncClient(timeout=15, headers={"Origin": origin}) as http:
                response = await http.post(self.base_url + path, json=body)
                if response.status_code == 429:
                    # Neon allows 3 calls per 10 seconds per IP, and every user shares this server's IP.
                    wait = response.headers.get("X-Retry-After", "10")
                    await asyncio.sleep(min(int(wait) if wait.isdigit() else 10, 10) + 0.5)
                    response = await http.post(self.base_url + path, json=body)
                self._raise_for(response)
                token = (await http.get(f"{self.base_url}/token")).json()["token"]
        except (httpx2.HTTPError, KeyError, ValueError) as error:
            raise UNAVAILABLE from error
        subject = await asyncio.to_thread(self.subject, token)
        if subject is None:
            raise UNAVAILABLE
        return subject

    @staticmethod
    def _raise_for(response):
        if response.status_code == 200:
            return
        if response.status_code == 429:
            raise AuthError(429, "RATE_LIMITED", "Too many sign-ins right now. Try again in a minute.")
        if response.status_code == 401:
            raise AuthError(401, "WRONG_LOGIN", "Wrong email or password.")
        code = response.json().get("code", "")
        if code.startswith("USER_ALREADY_EXISTS"):
            raise AuthError(409, "EMAIL_TAKEN", "An account with this email already exists.")
        if response.status_code in (400, 422):
            raise AuthError(422, "INVALID_INPUT", "Use a valid email and a password of 8 to 128 characters.")
        raise UNAVAILABLE
