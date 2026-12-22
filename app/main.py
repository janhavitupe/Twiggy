"""The FastAPI app: REST routes, /api/eval/token, and the MCP server at /mcp.

    uvicorn --factory app.main:create_app
"""
import os
from contextlib import asynccontextmanager
from typing import Annotated, Literal

from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from mcp.server.transport_security import TransportSecuritySettings
from psycopg_pool import ConnectionPool
from pydantic import BaseModel

from . import models as m
from .mcp_server import build_mcp
from .service import Refusal, Service

NOT_FOUND = {"DISH_NOT_FOUND", "RESTAURANT_NOT_FOUND", "ORDER_NOT_FOUND", "CONFIRMATION_NOT_FOUND"}


class EvalProfile(BaseModel):
    diet: Literal["veg", "jain", "eggetarian", "nonveg"]
    allergens: list[str] | None = None
    city: str | None = None
    budget: int | None = None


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


def _transport_security():
    """Localhost only by default; set ALLOWED_HOSTS=twiggy.example.com when deployed."""
    hosts = [h.strip() for h in os.environ.get("ALLOWED_HOSTS", "").split(",") if h.strip()]
    return TransportSecuritySettings(
        allowed_hosts=hosts, allowed_origins=[f"https://{h}" for h in hosts]) if hosts else None


def create_app(database_url=None, order_speed=None):
    pool = ConnectionPool(database_url or os.environ["DATABASE_URL"], min_size=1, max_size=10,
                          open=False)
    speed = order_speed if order_speed is not None else float(os.environ.get("ORDER_SPEED", "1"))
    service = Service(pool, speed)
    mcp = build_mcp(service, os.environ.get("PUBLIC_URL", "http://localhost:8000"))
    mcp_app = mcp.streamable_http_app(stateless_http=True, json_response=True,
                                      transport_security=_transport_security())

    @asynccontextmanager
    async def lifespan(_):
        pool.open()
        try:
            async with mcp.session_manager.run():
                yield
        finally:
            pool.close()

    app = FastAPI(title="Twiggy Commerce API", lifespan=lifespan)

    @app.exception_handler(Refusal)
    def refused(_: Request, exc: Refusal):
        status = (404 if exc.code in NOT_FOUND else 422 if exc.code == "INVALID_INPUT" else 409)
        return JSONResponse({"code": exc.code, "message": exc.message}, status)

    def current_user(credentials: Annotated[HTTPAuthorizationCredentials | None,
                                            Depends(HTTPBearer(auto_error=False))]):
        user_id = credentials and service.user_id_for_token(credentials.credentials)
        if not user_id:
            raise HTTPException(401, "Invalid or missing token", {"WWW-Authenticate": "Bearer"})
        return user_id

    User = Annotated[str, Depends(current_user)]

    @app.post("/api/eval/token")
    def eval_token(body: EvalProfile) -> m.EvalToken:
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

    @app.get("/api/orders/{order_id}")
    def track(user: User, order_id: str) -> m.Order:
        return service.track_order(user, order_id)

    @app.post("/api/orders/{order_id}/cancel")
    def cancel(user: User, order_id: str) -> m.Order:
        return service.cancel_order(user, order_id)

    app.mount("/", mcp_app)  # serves /mcp; keep last so it does not shadow /api
    return app
