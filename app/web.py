"""HTTP plumbing for running behind Render's proxy: client IP, rate limit, /mcp/ path."""
import math
import os
import threading
import time
from collections import deque


def client_ip(request):
    """The caller's address, for rate limiting only.

    Forwarding headers are trusted only on Render (which sets RENDER), because anyone can send them.
    Cloudflare sets CF-Connecting-IP itself. The first X-Forwarded-For entry can be forged, so it is
    only a fallback.
    """
    if os.environ.get("RENDER"):
        forwarded = request.headers.get("x-forwarded-for", "").split(",")[0].strip()
        ip = request.headers.get("cf-connecting-ip", "").strip() or forwarded
        if ip:
            return ip
    return request.client.host if request.client else "unknown"


class RateLimiter:
    """At most `limit` calls per key in any `window` seconds. In memory, so one process only."""

    def __init__(self, limit, window=60.0, clock=time.monotonic):
        self.limit, self.window, self.clock = limit, window, clock
        self.calls, self.lock, self.next_sweep = {}, threading.Lock(), 0.0

    def retry_after(self, key):
        """Record a call. Returns 0 if allowed, else whole seconds to wait."""
        now = self.clock()
        with self.lock:
            if now >= self.next_sweep:  # forget callers with no recent calls
                self.calls = {k: c for k, c in self.calls.items() if c[-1] > now - self.window}
                self.next_sweep = now + self.window
            calls = self.calls.setdefault(key, deque())
            while calls and calls[0] <= now - self.window:
                calls.popleft()
            if len(calls) >= self.limit:
                return math.ceil(calls[0] + self.window - now)
            calls.append(now)
            return 0


class McpTrailingSlash:
    """Serve /mcp/ as /mcp. A redirect could drop the Authorization header or fall back to http."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] == "http" and scope["path"] == "/mcp/":
            scope = {**scope, "path": "/mcp", "raw_path": b"/mcp"}
        await self.app(scope, receive, send)
