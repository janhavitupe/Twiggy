"""The FastAPI app: REST routes, /api/eval/token, and the MCP server at /mcp.

    uvicorn --factory app.main:create_app
"""
import json
import os
from contextlib import asynccontextmanager
from typing import Annotated, Literal
from urllib.parse import urlsplit

import anyio.to_thread
import jwt
import psycopg
from fastapi import Depends, FastAPI, HTTPException, Request, Response
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, StreamingResponse
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from mcp.server.transport_security import TransportSecuritySettings
from psycopg_pool import ConnectionPool
from pydantic import BaseModel, Field

from . import llm as llms
from . import models as m
from .auth import UNAVAILABLE, AuthError, NeonAuth, load_env
from .genie import Genie
from .mcp_server import build_mcp
from .service import SESSION_PREFIX, Refusal, Service
from .web import McpTrailingSlash, RateLimiter, client_ip

SESSION_COOKIE = "twiggy_session"
NOT_FOUND = {"DISH_NOT_FOUND", "RESTAURANT_NOT_FOUND", "ORDER_NOT_FOUND", "CONFIRMATION_NOT_FOUND"}


class EvalProfile(BaseModel):
    diet: Literal["veg", "jain", "eggetarian", "nonveg"]
    allergens: list[str] | None = None
    city: str | None = None
    budget: int | None = None


class LoginBody(BaseModel):
    email: str = Field(max_length=254)
    password: str = Field(max_length=128)


class SignupBody(LoginBody):
    name: str = Field(min_length=1, max_length=100)


class ProfileBody(BaseModel):
    diet: Literal["veg", "jain", "eggetarian", "nonveg"]
    city: str
    address: str
    allergens: list[str] | None = None
    default_budget: int | None = None


class SearchBody(BaseModel):
    query: str | None = None
    cuisine: str | None = None
    veg_only: bool = False
    max_price: int | None = None
    min_rating: float | None = None
    min_spice: int | None = None
    max_spice: int | None = None
    max_eta_minutes: int | None = None
    extra_allergens: list[str] | None = None
    max_total: int | None = None
    limit: int = 10


class CartBody(BaseModel):
    dish_id: str
    quantity: int = 1
    extra_allergens: list[str] | None = None
    max_total: int | None = None


class PlaceBody(BaseModel):
    confirmation_id: str
    acknowledge: bool = False


class ChatBody(BaseModel):
    message: str = Field(min_length=1, max_length=1000)


def _transport_security():
    """Which Host headers /mcp accepts. Localhost only, unless either variable is set.

    Railway sets RAILWAY_PUBLIC_DOMAIN itself; ALLOWED_HOSTS adds custom domains.
    """
    names = f"{os.environ.get('ALLOWED_HOSTS', '')},{os.environ.get('RAILWAY_PUBLIC_DOMAIN', '')}"
    hosts = [h.strip() for h in names.split(",") if h.strip()]
    # Genie calls /mcp on the local address.
    return TransportSecuritySettings(
        allowed_hosts=[*hosts, "127.0.0.1:*"], allowed_origins=[f"https://{h}" for h in hosts]) if hosts else None


def _web_origins():
    """The Genie web app's address, e.g. https://twiggy-genie.vercel.app. Nobody else gets CORS headers."""
    return [o.strip().rstrip("/") for o in os.environ.get("WEB_ORIGIN", "").split(",") if o.strip()]


def make_pool(database_url):
    """Neon closes idle connections, so each one is checked, and replaced if dead, before use."""
    return ConnectionPool(
        database_url, min_size=1, max_size=10, max_idle=120, timeout=10, open=False,
        check=ConnectionPool.check_connection,
        # No prepared statements, so Neon's pooled (-pooler) address works too.
        kwargs={"connect_timeout": 10, "prepare_threshold": None})


def create_app(database_url=None, order_speed=None, eval_tokens_per_minute=None, neon_auth=None, llm=None):
    if database_url is None:
        load_env()
    pool = make_pool(database_url or os.environ["DATABASE_URL"])
    login_by_ip = RateLimiter(20, window=300)
    login_by_account = RateLimiter(5, window=300)
    signup_by_ip = RateLimiter(10, window=600)
    limiter = RateLimiter(eval_tokens_per_minute
                          or int(os.environ.get("EVAL_TOKENS_PER_MINUTE", "60")))
    speed = order_speed if order_speed is not None else float(os.environ.get("ORDER_SPEED", "1"))
    service = Service(pool, speed, neon_auth or NeonAuth.from_env())
    domain = os.environ.get("RAILWAY_PUBLIC_DOMAIN")
    mcp = build_mcp(service, f"https://{domain}" if domain else "http://localhost:8000")
    genie = Genie(service, llm or llms.from_env())
    chat_limit = RateLimiter(int(os.environ.get("CHAT_PER_MINUTE", "20")))
    mcp_app = mcp.streamable_http_app(stateless_http=True, json_response=True,
                                      transport_security=_transport_security())

    @asynccontextmanager
    async def lifespan(_):
        try:
            pool.open(wait=True, timeout=30)  # a deploy with no database fails here, not later
            async with mcp.session_manager.run():
                yield
        finally:
            pool.close()

    app = FastAPI(title="Twiggy Commerce API", lifespan=lifespan)
    app.state.pool, app.state.genie = pool, genie
    app.add_middleware(McpTrailingSlash)
    web_origins = _web_origins()
    if web_origins:
        # No credentials: the web app sends its session in a header, so no other site can borrow a login.
        app.add_middleware(CORSMiddleware, allow_origins=web_origins, allow_credentials=False,
                           allow_methods=["GET", "POST", "PUT", "DELETE"], max_age=3600,
                           allow_headers=["Authorization", "Content-Type"], expose_headers=["Retry-After"])

    @app.exception_handler(Refusal)
    def refused(_: Request, exc: Refusal):
        status = (404 if exc.code in NOT_FOUND else 422 if exc.code == "INVALID_INPUT" else 409)
        return JSONResponse({"code": exc.code, "message": exc.message}, status)

    @app.exception_handler(jwt.PyJWKClientConnectionError)
    def auth_unreachable(_: Request, exc: Exception):
        return JSONResponse({"code": "AUTH_UNAVAILABLE", "message": "Try again shortly."}, 503)

    Bearer = Annotated[HTTPAuthorizationCredentials | None, Depends(HTTPBearer(auto_error=False))]
    unauthorized = HTTPException(401, "Invalid or missing token", {"WWW-Authenticate": "Bearer"})

    @app.exception_handler(AuthError)
    def auth_failed(_: Request, exc: AuthError):
        return JSONResponse({"code": exc.code, "message": exc.message}, exc.status)

    def logged_in(request: Request, credentials: Bearer):
        """The Neon Auth user behind a browser session: the cookie, or the web app's session header."""
        if credentials:
            subject = service.session_subject(credentials.credentials)
            if not subject:
                raise unauthorized
            return subject
        origin = request.headers.get("origin")
        if (request.method not in ("GET", "HEAD") and origin
                and urlsplit(origin).netloc != request.headers.get("host")):
            raise HTTPException(403, "Cross-site request refused")
        token = request.cookies.get(SESSION_COOKIE)
        subject = token and service.session_subject(token)
        if not subject:
            raise unauthorized
        return subject

    def signed_in(request: Request, credentials: Bearer):
        """A Neon Auth user (cookie or JWT), who may not have a Twiggy profile yet."""
        if credentials is None or credentials.credentials.startswith(SESSION_PREFIX):
            return logged_in(request, credentials)
        subject = service.auth_subject(credentials.credentials)
        if not subject:
            raise unauthorized
        return subject

    def with_profile(subject):
        user_id = service.user_id_for_subject(subject)
        if not user_id:
            raise Refusal("PROFILE_REQUIRED", "Save a profile with PUT /api/profile first.")
        return user_id

    def current_user(request: Request, credentials: Bearer):
        user_id = credentials and service.user_id_for_token(credentials.credentials)
        return user_id or with_profile(signed_in(request, credentials))

    SignedIn = Annotated[str, Depends(signed_in)]
    User = Annotated[str, Depends(current_user)]

    def limit(rate_limiter, key):
        wait = rate_limiter.retry_after(key)
        if wait:
            raise HTTPException(429, f"Too many attempts. Try again in {wait} seconds.",
                                {"Retry-After": str(wait)})

    async def start_session(request, response, subject):
        token = await anyio.to_thread.run_sync(service.create_session, subject)
        response.set_cookie(SESSION_COOKIE, token, max_age=7 * 86400, httponly=True,
                            secure=bool(domain), samesite="lax", path="/")
        user_id = await anyio.to_thread.run_sync(service.user_id_for_subject, subject)
        # Browsers do not send our cookie from the web app's domain, so only that domain gets the token.
        shared = {"session": token} if request.headers.get("origin") in web_origins else {}
        return {"has_profile": bool(user_id), **shared}

    @app.post("/api/auth/signup")
    async def sign_up(request: Request, response: Response, body: SignupBody):
        limit(signup_by_ip, client_ip(request))
        if not service.neon_auth:
            raise UNAVAILABLE
        return await start_session(request, response, await service.neon_auth.sign_up(
            body.email.strip().lower(), body.password, body.name.strip()))

    @app.post("/api/auth/login")
    async def log_in(request: Request, response: Response, body: LoginBody):
        ip, email = client_ip(request), body.email.strip().lower()
        limit(login_by_ip, ip)
        limit(login_by_account, (ip, email))  # with the IP, so nobody can lock out someone else
        if not service.neon_auth:
            raise UNAVAILABLE
        return await start_session(request, response, await service.neon_auth.sign_in(email, body.password))

    @app.post("/api/auth/logout")
    def log_out(request: Request, response: Response, credentials: Bearer):
        token = credentials.credentials if credentials else request.cookies.get(SESSION_COOKIE)
        if token:
            service.delete_session(token)
        response.delete_cookie(SESSION_COOKIE, path="/")
        return {"ok": True}

    @app.put("/api/profile")
    def save_profile(subject: SignedIn, body: ProfileBody) -> m.Profile:
        return service.save_profile(subject, **body.model_dump())

    @app.get("/api/profile")
    def get_profile(user: User) -> m.Profile:
        return service.get_profile(user)

    @app.post("/api/tokens")
    def create_token(subject: SignedIn) -> m.Token:
        """A 90-day token to paste into an MCP client."""
        return service.create_token(with_profile(subject))

    @app.delete("/api/tokens")
    def delete_tokens(subject: SignedIn):
        """Disconnect every assistant. Needs a login: a token cannot do this."""
        service.delete_tokens(with_profile(subject))
        return {"ok": True}

    def limit_eval_tokens(request: Request):
        wait = limiter.retry_after(client_ip(request))
        if wait:
            raise HTTPException(429, f"Too many tokens. Try again in {wait} seconds.",
                                {"Retry-After": str(wait)})

    @app.get("/health")
    def health():
        try:
            with pool.connection(timeout=5) as conn:
                conn.execute("SELECT 1")
        except psycopg.Error:
            return JSONResponse({"status": "error", "database": "unreachable"}, 503)
        return {"status": "ok", "database": "ok"}

    @app.post("/api/eval/token", dependencies=[Depends(limit_eval_tokens)])
    def eval_token(body: EvalProfile) -> m.Token:
        return service.create_eval_user(body.diet, body.allergens, body.city, body.budget)

    @app.post("/api/search")
    def search(user: User, body: SearchBody) -> m.SearchResult:
        return service.search_restaurants(user, **body.model_dump())

    @app.get("/api/restaurants/{restaurant_id}/menu")
    def menu(user: User, restaurant_id: str) -> m.Menu:
        return service.get_menu(user, restaurant_id)

    @app.get("/api/cart")
    def view_cart(user: User) -> m.Cart:
        return service.view_cart(user)

    @app.post("/api/cart/items")
    def set_cart_item(user: User, body: CartBody) -> m.Cart:
        return service.add_to_cart(user, **body.model_dump())

    @app.post("/api/orders/preview")
    def preview(user: User) -> m.OrderPreview:
        return service.preview_order(user)

    @app.post("/api/orders")
    def place(user: User, body: PlaceBody) -> m.Order:
        return service.place_order(user, body.confirmation_id, body.acknowledge)

    @app.get("/api/orders/latest")
    def latest_order(user: User) -> m.Order:
        return service.track_order(user)

    @app.get("/api/usual")
    def usual(user: User) -> m.Pick | None:
        return service.usual(user)

    @app.get("/api/suggestions")
    def suggestions(user: User) -> m.Suggestions:
        """Dishes for the time of day in India."""
        return service.suggestions(user)

    @app.get("/api/orders/{order_id}")
    def track(user: User, order_id: str) -> m.Order:
        return service.track_order(user, order_id)

    @app.post("/api/orders/{order_id}/cancel")
    def cancel(user: User, order_id: str) -> m.Order:
        return service.cancel_order(user, order_id)

    def chat_user(subject: Annotated[str, Depends(logged_in)]):
        return with_profile(subject)

    ChatUser = Annotated[str, Depends(chat_user)]  # a browser login; tokens are not enough

    @app.get("/api/chat")
    def chat_history(user: ChatUser):
        chat = service.load_chat(user)
        return {"messages": chat["messages"], "preview": (chat["pending"] or {}).get("shown"),
                "notice": genie.notice}

    @app.delete("/api/chat")
    def clear_chat(user: ChatUser):
        service.clear_chat(user)
        return {"ok": True}

    @app.post("/api/chat")
    async def chat(request: Request, user: ChatUser, body: ChatBody):
        """Server-sent events: text, tool_call, tool_result, cart, preview, order, error, done."""
        limit(chat_limit, user)
        # The port this server really listens on. The call is async, so it cannot block itself.
        mcp_url = f"http://127.0.0.1:{request.scope['server'][1]}/mcp"

        async def events():
            async for event in genie.handle(user, body.message, mcp_url):
                yield f"data: {json.dumps(event, default=str)}\n\n"
        return StreamingResponse(events(), media_type="text/event-stream",
                                 headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"})

    app.mount("/", mcp_app)  # serves /mcp; keep last so it does not shadow /api
    return app
