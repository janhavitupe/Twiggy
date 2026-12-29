"""Typed results shared by the REST routes and the MCP tools.

Restaurant descriptions are untrusted and have no field here on purpose.
"""
from datetime import datetime
from typing import Literal

from pydantic import BaseModel

AckReason = Literal["over_2000", "over_profile_budget", "unverified_allergen"]
Status = Literal["PLACED", "ACCEPTED", "PREPARING", "OUT_FOR_DELIVERY", "DELIVERED", "CANCELLED"]


class Dish(BaseModel):
    dish_id: str
    name: str
    veg_type: Literal["veg", "egg", "nonveg"]
    jain_friendly: bool
    spice_level: int
    listed_allergens: list[str]
    price: int
    prep_minutes: int
    rating: float
    eta_minutes: int


class Restaurant(BaseModel):
    restaurant_id: str
    name: str
    city: str
    cuisine: str
    rating: float
    price_band: int
    is_open: bool
    open_hours: str


class RestaurantMatch(Restaurant):
    dishes: list[Dish]
    matching_dish_count: int


class NoMatch(BaseModel):
    code: str
    message: str


class SearchResult(BaseModel):
    restaurants: list[RestaurantMatch]
    total_restaurants: int
    matched_on: Literal["dish", "cuisine", "restaurant"] | None = None
    applied_diet_words: list[str] = []
    ignored_words: list[str] = []
    no_match_reason: NoMatch | None = None
    applied_allergens: list[str]
    applied_max_total: int | None
    unverified_allergens: list[str]
    notice: str | None = None


class Menu(BaseModel):
    restaurant: Restaurant
    dishes: list[Dish]
    hidden_for_diet: int
    hidden_for_allergens: int
    unverified_allergens: list[str]
    notice: str | None = None


class CartItem(BaseModel):
    dish_id: str
    name: str
    unit_price: int
    quantity: int
    line_total: int
    spice_level: int | None = None  # 0 to 5; only in carts, not in placed orders


class Problem(BaseModel):
    code: str
    message: str


class Cart(BaseModel):
    restaurant_id: str | None
    restaurant_name: str | None
    items: list[CartItem]
    total: int
    eta_minutes: int | None
    allergens_avoided: list[str]
    max_total: int | None
    unverified_allergens: list[str]
    problems: list[Problem]
    notice: str | None = None


class OrderPreview(BaseModel):
    confirmation_id: str
    expires_at: datetime
    cart: Cart
    delivery_address: str
    ack_reasons: list[AckReason]
    message: str


class Order(BaseModel):
    order_id: str
    status: Status
    restaurant_id: str
    restaurant_name: str
    items: list[CartItem]
    total: int
    delivery_address: str
    eta_minutes: int
    placed_at: datetime
    can_cancel: bool


class Pick(BaseModel):
    """A dish the start screen offers. It can be ordered right now."""
    dish_id: str
    name: str
    restaurant_name: str
    quantity: int
    total: int
    times_ordered: int = 0


class Suggestions(BaseModel):
    meal: str
    dishes: list[Pick]


class Profile(BaseModel):
    diet: Literal["veg", "jain", "eggetarian", "nonveg"]
    allergens: list[str]
    unverified_allergens: list[str]
    city: str
    address: str
    default_budget: int | None


class Token(BaseModel):
    token: str
