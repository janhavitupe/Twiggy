"""What changes behind Render and Neon: hosts, paths, restarts, dead connections, rate limits."""
import asyncio

import httpx
import httpx2
import psycopg
import pytest
from mcp import Client
from mcp.client.streamable_http import streamable_http_client
from psycopg_pool import ConnectionPool

from app.main import create_app, make_pool
from app.web import RateLimiter
from tests.server import free_port, serve

HOST = "twiggy-test.onrender.com"
LIST_TOOLS = {"jsonrpc": "2.0", "id": 1, "method": "tools/list"}


def new_token(url, **headers):
    return httpx.post(f"{url}/api/eval/token", json={"diet": "veg"}, headers=headers)


def list_tools(url, path, token, **headers):
    return httpx.post(url + path, json=LIST_TOOLS, follow_redirects=False, headers={
        "Authorization": f"Bearer {token}", "Accept": "application/json, text/event-stream", **headers})


@pytest.mark.parametrize("variable", ["RENDER_EXTERNAL_HOSTNAME", "ALLOWED_HOSTS"])
def test_mcp_on_a_public_hostname(db_url, monkeypatch, variable):
    monkeypatch.setenv(variable, HOST)
    with serve(create_app(db_url)) as url:
        token = new_token(url).json()["token"]
        for path in ("/mcp", "/mcp/"):
            good = list_tools(url, path, token, Host=HOST, **{"X-Forwarded-Proto": "https"})
            assert good.status_code == 200, good.text  # not a redirect
            assert len(good.json()["result"]["tools"]) == 8
            assert list_tools(url, path, token, Host="evil.example").status_code == 421
            assert list_tools(url, path, "wrong", Host=HOST).status_code == 401


def test_client_survives_a_server_restart(db_url):
    port = free_port()

    async def run(token):
        async with httpx2.AsyncClient(headers={"Authorization": f"Bearer {token}"}) as http:
            async with Client(streamable_http_client(f"http://127.0.0.1:{port}/mcp",
                                                     http_client=http)) as client:
                assert not (await client.call_tool("view_cart", {})).is_error
                await asyncio.to_thread(first.__exit__, None, None, None)
                second = serve(create_app(db_url), port)
                await asyncio.to_thread(second.__enter__)
                try:
                    assert not (await client.call_tool("view_cart", {})).is_error
                finally:
                    await asyncio.to_thread(second.__exit__, None, None, None)

    first = serve(create_app(db_url), port)
    asyncio.run(run(new_token(first.__enter__()).json()["token"]))


def kill_connections(db, pool_pids):
    for pid in pool_pids:
        db.execute("SELECT pg_terminate_backend(%s, 5000)", (pid,))


def fill(pool):
    """Open three connections, return them all to the pool, and give their process ids."""
    conns = [pool.getconn() for _ in range(3)]
    pids = [c.info.backend_pid for c in conns]
    for c in conns:
        pool.putconn(c)
    return pids


def test_pool_replaces_connections_the_server_closed(db_url, db):
    # Control: without the check, a dead connection reaches the caller.
    with ConnectionPool(db_url, min_size=1, max_size=5) as plain:
        kill_connections(db, fill(plain))
        with pytest.raises(psycopg.OperationalError), plain.connection() as conn:
            conn.execute("SELECT 1")
    with make_pool(db_url) as pool:
        dead = fill(pool)
        kill_connections(db, dead)
        for _ in range(5):
            with pool.connection() as conn:
                assert conn.execute("SELECT 1").fetchone() == (1,)
                assert conn.info.backend_pid not in dead


def test_health(db_url):
    app = create_app(db_url)
    with serve(app) as url:
        ok = httpx.get(f"{url}/health")
        assert (ok.status_code, ok.json()) == (200, {"status": "ok", "database": "ok"})
        app.state.pool.close()
        down = httpx.get(f"{url}/health")
        assert (down.status_code, down.json()["database"]) == (503, "unreachable")


def test_rate_limit_is_per_client_on_render(db_url, monkeypatch):
    monkeypatch.setenv("RENDER", "true")
    with serve(create_app(db_url, eval_tokens_per_minute=3)) as url:
        # A forged X-Forwarded-For does not give a client a fresh allowance.
        first = [new_token(url, **{"CF-Connecting-IP": "203.0.113.1",
                                   "X-Forwarded-For": f"10.0.0.{i}, 203.0.113.1"}) for i in range(4)]
        assert [r.status_code for r in first] == [200, 200, 200, 429]
        assert 1 <= int(first[-1].headers["Retry-After"]) <= 60
        assert new_token(url, **{"CF-Connecting-IP": "203.0.113.2"}).status_code == 200
        fallback = [new_token(url, **{"X-Forwarded-For": "203.0.113.3, 10.0.0.1"}) for _ in range(4)]
        assert [r.status_code for r in fallback] == [200, 200, 200, 429]


def test_proxy_headers_are_ignored_outside_render(db_url, monkeypatch):
    monkeypatch.delenv("RENDER", raising=False)
    with serve(create_app(db_url, eval_tokens_per_minute=2)) as url:
        codes = [new_token(url, **{"CF-Connecting-IP": f"203.0.113.{i}"}).status_code
                 for i in range(3)]
    assert codes == [200, 200, 429]


def test_default_limit_is_60_per_minute():
    now = [0.0]
    limiter = RateLimiter(60, clock=lambda: now[0])
    assert [limiter.retry_after("a") for _ in range(60)] == [0] * 60
    assert limiter.retry_after("a") == 60
    now[0] = 61
    assert limiter.retry_after("b") == 0
    assert list(limiter.calls) == ["b"]  # idle callers are forgotten
    assert limiter.retry_after("a") == 0
