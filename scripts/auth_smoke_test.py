"""End-to-end check of Neon Auth with a running server.

    python scripts/auth_smoke_test.py http://localhost:8000

Reads NEON_AUTH_BASE_URL from the environment or .env.local. It signs up a throwaway
twiggy-smoke-...@example.com user, which stays in Neon Auth until you delete it.
"""
import asyncio
import os
import sys
import uuid
from pathlib import Path

import httpx2
from mcp import Client
from mcp.client.streamable_http import streamable_http_client

sys.path.insert(0, str(Path(__file__).parent.parent))
from app.auth import load_env  # noqa: E402
from scripts.smoke_test import check  # noqa: E402


async def main(base):
    load_env()
    auth = os.environ["NEON_AUTH_BASE_URL"]
    email, password = f"twiggy-smoke-{uuid.uuid4().hex[:10]}@example.com", uuid.uuid4().hex
    login = {"email": email, "password": password}
    # Neon Auth only accepts trusted origins; localhost is trusted by default.
    async with (httpx2.AsyncClient(timeout=30, headers={"Origin": "http://localhost:3000"}) as neon,
                httpx2.AsyncClient(timeout=30, base_url=base) as api):
        async def use_new_jwt():
            token = (await neon.get(f"{auth}/token")).json()["token"]
            api.headers["Authorization"] = f"Bearer {token}"

        r = await neon.post(f"{auth}/sign-up/email", json={**login, "name": "Smoke"})
        check(r.status_code == 200, "sign up", email)
        await use_new_jwt()
        r = await api.get("/api/cart")
        check(r.status_code == 409 and r.json()["code"] == "PROFILE_REQUIRED", "profile is required")
        r = await api.put("/api/profile", json={
            "diet": "veg", "city": "Bengaluru", "address": "12 MG Road", "allergens": ["peanuts"]})
        check(r.status_code == 200, "save profile", r.text)

        r = await neon.post(f"{auth}/sign-out", json={})
        check(r.status_code == 200, "sign out")
        check((await neon.get(f"{auth}/token")).status_code == 401, "signed out: no new token")
        r = await neon.post(f"{auth}/sign-in/email", json={**login, "password": "wrong-password"})
        check(r.status_code == 401, "wrong password is refused")
        r = await neon.post(f"{auth}/sign-in/email", json=login)
        check(r.status_code == 200, "sign in again")
        await use_new_jwt()
        r = await api.get("/api/profile")
        check(r.status_code == 200 and r.json()["allergens"] == ["peanut"], "profile was kept")

        anonymous = (await neon.get(f"{auth}/token/anonymous")).json()["token"]
        for name, headers in (("no token", {"Authorization": ""}),
                              ("anonymous Neon token", {"Authorization": f"Bearer {anonymous}"})):
            r = await api.get("/api/profile", headers=headers)
            check(r.status_code == 401, f"{name} is refused")

        token = (await api.post("/api/tokens")).json()["token"]
        async with httpx2.AsyncClient(headers={"Authorization": f"Bearer {token}"}) as http:
            async with Client(streamable_http_client(f"{base}/mcp", http_client=http)) as client:
                found = (await client.call_tool("search_restaurants", {})).structured_content
                check(found["applied_allergens"] == ["peanut"], "MCP uses this user's profile")
                dish = found["restaurants"][0]["dishes"][0]
                await client.call_tool("add_to_cart", {"dish_id": dish["dish_id"]})
                preview = (await client.call_tool("preview_order", {})).structured_content
                check(preview["delivery_address"] == "12 MG Road", "preview has their address")
                order = (await client.call_tool("place_order", {
                    "confirmation_id": preview["confirmation_id"]})).structured_content
                check(order["status"] == "PLACED", "order placed over MCP")
                r = await api.post(f"/api/orders/{order['order_id']}/cancel")
                check(r.json()["status"] == "CANCELLED", "same user cancels it over REST")
    print("Auth smoke test passed.")


if __name__ == "__main__":
    if len(sys.argv) != 2:
        sys.exit("usage: python scripts/auth_smoke_test.py BASE_URL")
    asyncio.run(main(sys.argv[1].rstrip("/")))
