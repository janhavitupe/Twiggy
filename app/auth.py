"""Verify Neon Auth access tokens (JWTs signed with Ed25519, valid for 15 minutes)."""
import os
from pathlib import Path
from urllib.parse import urlsplit

import jwt
from dotenv import load_dotenv


def load_env():
    """Read the .env.local that `neon deploy` writes. Variables already set win."""
    load_dotenv(Path(__file__).parent.parent / ".env.local")


class NeonAuth:
    def __init__(self, base_url, jwks_url=None):
        parts = urlsplit(base_url)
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
