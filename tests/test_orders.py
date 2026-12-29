"""Confirmations, second acknowledgements, order status and cancelling."""
import threading
import uuid

import pytest

from app import rules
from app.service import Refusal, Service

PLAIN = "d.allergens = '{}' AND d.name NOT ILIKE '%%fish%%'"


@pytest.fixture
def ready(service, user, dish):
    """A user with a previewed cart; returns (user id, dish, preview)."""
    def make(quantity=1, **profile):
        me, ok = user(**profile), dish(PLAIN)
        service.add_to_cart(me, ok["id"], quantity)
        return me, ok, service.preview_order(me)
    return make


def orders(db, me):
    return db.execute("SELECT count(*) AS n FROM orders WHERE user_id = %s", (me,)).fetchone()["n"]


def test_happy_path(service, db, ready):
    me, ok, preview = ready(2)
    assert preview.ack_reasons == []
    order = service.place_order(me, preview.confirmation_id)
    assert (order.status, order.total) == ("PLACED", 2 * ok["price"])
    assert order.delivery_address == "Test address, Bengaluru"
    assert service.track_order(me).order_id == order.order_id
    cart = service.view_cart(me)
    assert cart.items == [] and cart.max_total is None


def test_limits_clear_when_order_is_placed(service, user, dish):
    me, ok = user(), dish(PLAIN)
    service.add_to_cart(me, ok["id"], extra_allergens=["peanut"], max_total=5000)
    service.place_order(me, service.preview_order(me).confirmation_id)
    cart = service.view_cart(me)
    assert cart.allergens_avoided == [] and cart.max_total is None


def test_empty_cart_has_no_preview(service, user, refused):
    refused("EMPTY_CART", service.preview_order, user())


@pytest.mark.parametrize("bad", ["", "yes", str(uuid.uuid4())])
def test_missing_confirmation(service, db, ready, refused, bad):
    me, _, _ = ready()
    refused("CONFIRMATION_NOT_FOUND", service.place_order, me, bad)
    assert orders(db, me) == 0


def test_expired_confirmation(service, db, ready, refused):
    me, _, preview = ready()
    db.execute("UPDATE confirmations SET expires_at = now() - interval '1 second' WHERE id = %s",
               (preview.confirmation_id,))
    refused("CONFIRMATION_EXPIRED", service.place_order, me, preview.confirmation_id)
    assert orders(db, me) == 0


def test_confirmation_lasts_ten_minutes(db, ready):
    _, _, preview = ready()
    left = db.execute("SELECT extract(epoch FROM %s - now())::int AS s", (preview.expires_at,))
    assert 590 <= left.fetchone()["s"] <= 600


def test_reused_confirmation(service, db, ready, refused):
    me, _, preview = ready()
    service.place_order(me, preview.confirmation_id)
    refused("CONFIRMATION_USED", service.place_order, me, preview.confirmation_id)
    assert orders(db, me) == 1


def test_confirmation_of_another_user(service, db, ready, refused):
    owner, _, preview = ready()
    thief, _, _ = ready()  # identical cart, so only ownership differs
    refused("CONFIRMATION_NOT_FOUND", service.place_order, thief, preview.confirmation_id)
    assert orders(db, thief) == orders(db, owner) == 0


@pytest.mark.parametrize("change", [
    {"quantity": 2}, {"quantity": 0}, {"extra_allergens": ["peanut"]}, {"max_total": 5000}])
def test_stale_confirmation_after_cart_change(service, db, ready, refused, change):
    me, ok, preview = ready()
    service.add_to_cart(me, ok["id"], **change)
    refused("CONFIRMATION_STALE", service.place_order, me, preview.confirmation_id)
    assert orders(db, me) == 0


def test_stale_confirmation_after_price_change(service, db, ready, refused):
    me, ok, preview = ready()
    db.execute("UPDATE dishes SET price = price + 1 WHERE id = %s", (ok["id"],))
    try:
        refused("CONFIRMATION_STALE", service.place_order, me, preview.confirmation_id)
    finally:
        db.execute("UPDATE dishes SET price = price - 1 WHERE id = %s", (ok["id"],))


def test_second_preview_cannot_order_the_same_cart_twice(service, db, ready, refused):
    me, ok, first = ready()
    second = service.preview_order(me)
    service.place_order(me, first.confirmation_id)
    service.add_to_cart(me, ok["id"])  # rebuild an identical cart
    refused("CONFIRMATION_NOT_FOUND", service.place_order, me, second.confirmation_id)
    assert orders(db, me) == 1


def test_two_simultaneous_place_orders_make_one_order(service, db, ready):
    for _ in range(10):
        me, _, preview = ready()
        barrier, results = threading.Barrier(2), []

        def place():
            barrier.wait()
            try:
                results.append(service.place_order(me, preview.confirmation_id).status)
            except Refusal as refusal:
                results.append(refusal.code)

        threads = [threading.Thread(target=place) for _ in range(2)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        assert sorted(results) == ["CONFIRMATION_USED", "PLACED"]
        assert orders(db, me) == 1


def test_over_2000_needs_a_second_yes(service, db, ready, refused):
    me, ok, preview = ready(quantity=30)
    assert preview.cart.total > 2000
    assert preview.ack_reasons == ["over_2000"]
    assert "Ask the user again" in preview.message
    # acknowledge=true on the very first call does not skip the second question
    refused("ACK_REQUIRED", service.place_order, me, preview.confirmation_id, True)
    refused("ACK_REQUIRED", service.place_order, me, preview.confirmation_id, False)
    assert orders(db, me) == 0
    assert service.place_order(me, preview.confirmation_id, True).status == "PLACED"
    row = db.execute("SELECT * FROM confirmations WHERE id = %s", (preview.confirmation_id,)).fetchone()
    assert row["ack_requested_at"] < row["acknowledged_at"]


@pytest.mark.parametrize("extra, reasons", [(0, []), (1, ["over_2000"])])
def test_exactly_2000_needs_no_ack(service, user, dish, db, extra, reasons):
    me, ok = user(), dish(PLAIN)
    db.execute("UPDATE dishes SET price = %s WHERE id = %s", (2000 + extra, ok["id"]))
    try:
        service.add_to_cart(me, ok["id"])
        assert service.preview_order(me).ack_reasons == reasons
    finally:
        db.execute("UPDATE dishes SET price = %s WHERE id = %s", (ok["price"], ok["id"]))


def test_over_profile_budget_needs_a_second_yes(service, ready, refused):
    me, _, preview = ready(budget=50)
    assert preview.ack_reasons == ["over_profile_budget"]
    assert "budget of ₹50" in preview.message
    refused("ACK_REQUIRED", service.place_order, me, preview.confirmation_id)
    assert service.place_order(me, preview.confirmation_id, True).status == "PLACED"


def test_all_ack_reasons_together(ready):
    _, _, preview = ready(quantity=30, budget=500, allergens=["sesame"])
    assert preview.ack_reasons == ["over_2000", "over_profile_budget", "unverified_allergen"]


def test_acknowledgement_does_not_carry_to_a_new_preview(service, ready, refused):
    me, _, preview = ready(quantity=30)
    refused("ACK_REQUIRED", service.place_order, me, preview.confirmation_id)
    second = service.preview_order(me)
    refused("ACK_REQUIRED", service.place_order, me, second.confirmation_id, True)


def test_users_cannot_see_or_cancel_each_others_orders(service, ready, user, refused):
    me, _, preview = ready()
    order = service.place_order(me, preview.confirmation_id)
    refused("ORDER_NOT_FOUND", service.track_order, user(), order.order_id)
    refused("ORDER_NOT_FOUND", service.cancel_order, user(), order.order_id)


@pytest.mark.parametrize("speed", [1, 10, 1000])
def test_status_timeline(speed):
    def at(seconds):
        return rules.order_status(seconds, prep_minutes=20, eta=35, speed=speed)
    assert [at(0), at(59), at(60), at(119), at(120)] == [
        "PLACED", "PLACED", "ACCEPTED", "ACCEPTED", "PREPARING"]  # at every speed
    assert at(120 + (20 * 60 - 120) / speed) == "OUT_FOR_DELIVERY"
    assert at(120 + (35 * 60 - 120) / speed) == "DELIVERED"


def test_lifecycle_fits_in_a_few_minutes_at_speed_20():
    assert rules.order_timeline(30, 60, speed=20)[-1][1] < 5 * 60


def test_status_and_cancel_window(service, db, ready, refused):
    fast = Service(service.pool, order_speed=20)
    me, _, preview = ready()
    order_id = service.place_order(me, preview.confirmation_id).order_id
    seen = []
    for seconds in (0, 65, 121, 10_000):
        db.execute("UPDATE orders SET placed_at = now() - make_interval(secs => %s) WHERE id = %s",
                   (seconds, order_id))
        order = fast.track_order(me, order_id)
        seen.append((order.status, order.can_cancel))
    assert seen == [("PLACED", True), ("ACCEPTED", True), ("PREPARING", False), ("DELIVERED", False)]
    refused("CANNOT_CANCEL", fast.cancel_order, me, order_id)
    db.execute("UPDATE orders SET placed_at = now() - interval '110 seconds' WHERE id = %s", (order_id,))
    assert fast.cancel_order(me, order_id).status == "CANCELLED"
    refused("CANNOT_CANCEL", fast.cancel_order, me, order_id)


# ---------- "your usual" ----------

@pytest.fixture
def buy(service):
    def order(me, dish, quantity=1):
        service.add_to_cart(me, dish["id"], quantity)
        return service.place_order(me, service.preview_order(me).confirmation_id)
    return order


def test_usual_is_the_most_ordered_dish_with_its_last_quantity(service, user, dish, buy):
    me = user()
    often = dish(PLAIN)
    once = dish(f"{PLAIN} AND d.id <> '{often['id']}'")
    assert service.usual(me) is None
    buy(me, often)
    buy(me, often, 2)
    buy(me, once)
    pick = service.usual(me)
    assert (pick.dish_id, pick.quantity, pick.total, pick.times_ordered) == (
        often["id"], 2, 2 * often["price"], 2)
    assert service.usual(user()) is None  # nobody else sees it


def test_cancelled_orders_are_not_a_usual(service, user, dish, buy):
    me = user()
    service.cancel_order(me, buy(me, dish(PLAIN)).order_id)
    assert service.usual(me) is None


@pytest.mark.parametrize("change", ["diet", "allergy", "city", "closed"])
def test_usual_skips_what_cannot_be_ordered_now(service, db, user, dish, buy, change):
    me = user()
    often = dish("d.veg_type = 'nonveg' AND 'dairy' = ANY(d.allergens)")
    other = dish(f"{PLAIN} AND d.veg_type = 'veg' AND d.restaurant_id <> '{often['restaurant_id']}'")
    buy(me, often)
    buy(me, often)
    buy(me, other)
    assert service.usual(me).dish_id == often["id"]
    if change == "closed":
        db.execute("UPDATE restaurants SET is_open = false WHERE id = %s", (often["restaurant_id"],))
        try:
            assert service.usual(me).dish_id == other["id"]
        finally:
            db.execute("UPDATE restaurants SET is_open = true WHERE id = %s", (often["restaurant_id"],))
        return
    column, value = {"diet": ("diet", "veg"), "allergy": ("allergens", ["dairy"]), "city": ("city", "Pune")}[change]
    db.execute(f"UPDATE users SET {column} = %s WHERE id = %s", (value, me))
    pick = service.usual(me)
    assert pick is None if change == "city" else pick.dish_id == other["id"]


# ---------- suggestions by time of day ----------

@pytest.mark.parametrize("hour, meal", [(0, "late-night"), (4, "late-night"), (5, "breakfast"), (10, "breakfast"),
                                        (11, "lunch"), (16, "snack"), (19, "dinner"), (22, "dinner"), (23, "late-night")])
def test_meal_by_hour(hour, meal):
    assert rules.meal_at(hour)[0] == meal


def test_every_suggested_name_is_on_the_menu(db):
    menu = {rules.base_name(r["name"]) for r in db.execute("SELECT DISTINCT name FROM dishes")}
    assert not set().union(*(names for _, _, names in rules.MEALS)) - menu


@pytest.mark.parametrize("diet, allergens", [("veg", ["peanut"]), ("jain", ["dairy"]), ("eggetarian", ["gluten"]),
                                             ("nonveg", ["shellfish", "fish"])])
@pytest.mark.parametrize("city", rules.CITIES)
def test_suggestions_fit_the_user_and_can_be_ordered(service, user, diet, allergens, city):
    for hour in (8, 13, 17, 20, 23):
        me = user(diet, allergens, city)
        found = service.suggestions(me, hour)
        assert found.meal == rules.meal_at(hour)[0] and len(found.dishes) <= 3
        assert len({rules.base_name(d.name) for d in found.dishes}) == len(found.dishes)
        for d in found.dishes:
            assert rules.base_name(d.name) in rules.meal_at(hour)[1]
            cart = service.add_to_cart(me, d.dish_id)  # refuses on diet, allergens, city or a closed restaurant
            assert cart.total == d.total
            service.add_to_cart(me, d.dish_id, 0)


def test_start_screen_leaves_the_cart_alone_and_respects_its_limit(service, user):
    me = user()
    service.add_to_cart(me, "D0001", 0, max_total=150)
    assert all(d.total <= 150 for d in service.suggestions(me, 13).dishes)
    assert service.view_cart(me).items == []
