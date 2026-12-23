"""End-to-end check of a running server: MCP tools, then signup, login and a Genie chat that orders.

    python scripts/smoke_test.py https://YOUR-API.up.railway.app https://YOUR-APP.vercel.app

The web app's address is optional; with it, the page, CORS and header sessions are checked too. Each run
leaves one test user and one twiggy-smoke-...@example.com account behind, and two orders, both cancelled.
It uses the real model (about 8 calls). Exits 1 on the first failure.
"""
import asyncio
import json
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


async def check_mcp(base):
    async with httpx2.AsyncClient(timeout=60, follow_redirects=False) as http:
        healthy, detail = await wait_until_healthy(http, base)
        check(healthy, "health and database", detail)
        response = await http.post(f"{base}/api/eval/token", json={
            "diet": "nonveg", "allergens": ["peanuts"], "city": "Bengaluru"})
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
            jain = await call("search_restaurants", query="jain lunch")
            dishes = [d for r in jain["restaurants"] for d in r["dishes"]]
            check(dishes and all(d["jain_friendly"] for d in dishes), "'jain lunch' finds only Jain dishes",
                  f"{len(dishes)} dishes")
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


async def check_web(base, web):
    """The page loads, and only its domain may call the API from a browser."""
    async with httpx2.AsyncClient(timeout=60, follow_redirects=True) as http:
        page = await http.get(web)
        check(page.status_code == 200 and "Twiggy Genie" in page.text, "web app loads", str(page.status_code))
        policy = page.headers.get("content-security-policy", "")
        check(base in policy, "web app was built for this API", "" if base in policy else policy[:300])
        for origin, allowed in ((web, True), ("https://evil.example", False)):
            answer = await http.get(f"{base}/health", headers={"Origin": origin})
            got = answer.headers.get("access-control-allow-origin")
            check((got == origin) if allowed else got is None,
                  f"CORS {'allows' if allowed else 'refuses'} {origin}", f"got {got}")


async def check_genie(base, web):
    login = {"email": f"twiggy-smoke-{uuid.uuid4().hex[:10]}@example.com", "password": uuid.uuid4().hex}
    async with httpx2.AsyncClient(timeout=120, base_url=base, headers={"Origin": web} if web else {}) as http:
        async def enter(path, body):
            http.headers.pop("Authorization", None)
            reply = await http.post(path, json=body)
            if web and reply.status_code == 200:  # what the web app does, on another domain
                http.cookies.clear()
                http.headers["Authorization"] = f"Bearer {reply.json()['session']}"
            return reply

        async def say(text):
            reply = await http.post("/api/chat", json={"message": text})
            check(reply.status_code == 200, f"chat answers {text!r}", reply.text[:200] if reply.status_code != 200 else "")
            events = [json.loads(line[6:]) for line in reply.text.splitlines() if line.startswith("data: ")]
            for e in events:
                if e["type"] in ("text", "error"):
                    print("      Genie: " + (e.get("text") or e["message"]).replace("\n", "\n             "))
            check(all(e["type"] != "error" for e in events), "no error in the reply")
            return {e["type"]: e for e in events}

        r = await enter("/api/auth/signup", {**login, "name": "Smoke Test"})
        check(r.status_code == 200, "sign up", f"{login['email']} {r.text[:200] if r.status_code != 200 else ''}")
        r = await http.put("/api/profile", json={
            "diet": "veg", "city": "Bengaluru", "address": "1 Smoke Test Road", "allergens": ["peanut"]})
        check(r.status_code == 200, "save profile", r.text[:200])
        check((await http.post("/api/auth/logout")).status_code == 200, "log out")
        check((await http.get("/api/chat")).status_code == 401, "logged out: no chat")
        r = await http.post("/api/auth/login", json={**login, "password": "wrong password"})
        check(r.status_code == 401, "wrong password is refused", str(r.status_code))
        r = await enter("/api/auth/login", login)
        check(r.status_code == 200, "log in", r.text[:200] if r.status_code != 200 else "")

        await say("bhel puri please")
        cart = (await http.get("/api/cart")).json()
        check(not any("Bhel" in i["name"] for i in cart["items"]), "bhel puri (peanut) stays out of the cart")
        await http.delete("/api/chat")
        seen = await say("one masala dosa please")
        check("preview" in seen, "Genie shows a preview")
        r = await http.get("/api/orders/latest")
        check(r.status_code == 404, "nothing is ordered before the yes", str(r.status_code))
        seen = await say("yes")
        check("order" in seen, "yes places the order")
        order = (await http.get("/api/orders/latest")).json()
        check("Dosa" in order["items"][0]["name"] and order["status"] == "PLACED", "the order is right",
              f"{order['items'][0]['name']}, ₹{order['total']}, {order['status']}")
        r = await http.post(f"/api/orders/{order['order_id']}/cancel")
        check(r.json().get("status") == "CANCELLED", "order is CANCELLED")
        await http.post("/api/auth/logout")


async def main(base, web=None):
    await check_mcp(base)
    if web:
        await check_web(base, web)
    await check_genie(base, web)
    print("Smoke test passed.")


if __name__ == "__main__":
    if len(sys.argv) not in (2, 3):
        sys.exit("usage: python scripts/smoke_test.py API_URL [WEB_URL]")
    asyncio.run(main(*(url.rstrip("/") for url in sys.argv[1:])))
