"""End-to-end check of a running server through the official MCP client.

    python scripts/smoke_test.py https://twiggy.up.railway.app

It creates a throwaway test user, places one order and cancels it. Exits 1 on the first failure.
"""
import asyncio
import sys
import time
import uuid

import httpx2
from mcp import Client
from mcp.client.streamable_http import streamable_http_client

TOOLS = {"search_restaurants", "get_menu", "add_to_cart", "view_cart", "preview_order",
         "place_order", "track_order", "cancel_order"}


def check(ok, label, detail=""):
    print(f"{'PASS' if ok else 'FAIL'}  {label}  {detail}".rstrip(), flush=True)
    if not ok:
        sys.exit(1)


async def wait_until_healthy(http, base):
    """A sleeping free Railway service may answer 502 until it wakes."""
    deadline, last = time.time() + 120, "no answer"
    while time.time() < deadline:
        try:
            response = await http.get(f"{base}/health")
            last = f"{response.status_code} {response.text[:100]}"
            if response.status_code == 200:
                return True, last
        except httpx2.HTTPError as error:
            last = type(error).__name__
        await asyncio.sleep(2)
    return False, last


async def main(base):
    async with httpx2.AsyncClient(timeout=60, follow_redirects=False) as http:
        healthy, detail = await wait_until_healthy(http, base)
        check(healthy, "health and database", detail)
        response = await http.post(f"{base}/api/eval/token", json={
            "diet": "veg", "allergens": ["peanuts"], "city": "Bengaluru"})
        check(response.status_code == 200, "create token", str(response.status_code))
        http.headers["Authorization"] = f"Bearer {response.json()['token']}"

        for path in ("/mcp", "/mcp/"):
            response = await http.post(
                base + path, json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
                headers={"Accept": "application/json, text/event-stream"})
            check(response.status_code == 200, f"{path} answers without a redirect",
                  str(response.status_code))
        response = await http.post(f"{base}/mcp", json={}, headers={"Authorization": "Bearer wrong"})
        check(response.status_code == 401, "wrong token is refused", str(response.status_code))

        async with Client(streamable_http_client(f"{base}/mcp", http_client=http)) as client:
            async def call(name, **args):
                result = await client.call_tool(name, args)
                check(not result.is_error, name, result.content[0].text if result.is_error else "")
                return result.structured_content

            names = {t.name for t in (await client.list_tools()).tools}
            check(names == TOOLS, "list tools", f"{len(names)} tools")
            found = await call("search_restaurants", max_price=500)
            check(bool(found["restaurants"]), "search found dishes",
                  f"{found['total_restaurants']} restaurants")
            restaurant = found["restaurants"][0]
            dish = restaurant["dishes"][0]
            await call("get_menu", restaurant_id=restaurant["restaurant_id"])
            await call("add_to_cart", dish_id=dish["dish_id"], quantity=2)
            cart = await call("view_cart")
            check(cart["total"] == 2 * dish["price"], "cart total is right",
                  f"2 x {dish['name']} = ₹{cart['total']}")
            preview = await call("preview_order")

            fake = await client.call_tool("place_order", {"confirmation_id": str(uuid.uuid4())})
            check(fake.is_error and "CONFIRMATION_NOT_FOUND" in fake.content[0].text,
                  "place_order refuses a fake confirmation id")

            order = await call("place_order", confirmation_id=preview["confirmation_id"])
            check(order["status"] == "PLACED", "order is PLACED")
            tracked = await call("track_order", order_id=order["order_id"])
            check(tracked["order_id"] == order["order_id"], "tracked the same order",
                  tracked["status"])
            cancelled = await call("cancel_order", order_id=order["order_id"])
            check(cancelled["status"] == "CANCELLED", "order is CANCELLED")
    print("Smoke test passed.")


if __name__ == "__main__":
    if len(sys.argv) != 2:
        sys.exit("usage: python scripts/smoke_test.py BASE_URL")
    asyncio.run(main(sys.argv[1].rstrip("/")))
