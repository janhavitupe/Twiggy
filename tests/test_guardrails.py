"""Allergens, diets, closed restaurants, areas, price limits and searches."""
import pytest

from app import rules

PLAIN = "d.allergens = '{}' AND d.name NOT ILIKE '%%fish%%'"


@pytest.mark.parametrize("given, expected", [
    (["Peanuts"], ["peanut"]), (["PEANUT"], ["peanut"]), (["nuts"], ["peanut", "tree_nut"]),
    (["nut"], ["peanut", "tree_nut"]), (["cashew", "Almonds"], ["tree_nut"]),
    (["Tree Nuts"], ["tree_nut"]), (["tree-nut"], ["tree_nut"]), (["milk"], ["dairy"]),
    (["lactose"], ["dairy"]), (["wheat"], ["gluten"]), (["soya"], ["soy"]), (["eggs"], ["egg"]),
    (["prawns"], ["shellfish"]), (["shrimp"], ["shellfish"]), (["crab"], ["shellfish"]),
    (["Fish"], ["fish"]), ([" Sesame "], ["sesame"]), (["milk, eggs"], ["dairy", "egg"]),
    (["", " "], []), (None, []),
    *[([word], ["dairy"]) for word in ("paneer", "Cheese", "butter", "ghee", "curd", "cream")],
    *[([word], ["tree_nut"]) for word in ("walnuts", "Pistachios", "hazelnut")],
    (["groundnuts"], ["peanut"]), (["maida"], ["gluten"]), (["lobsters"], ["shellfish"]),
    (["tofu"], ["soy"]), (["Seafood"], ["fish", "shellfish"]),
])
def test_normalise_allergens(given, expected):
    assert rules.normalise_allergens(given) == expected


@pytest.mark.parametrize("allergen", sorted(rules.KNOWN_ALLERGENS))
def test_profile_allergen_blocks_dish(service, user, dish, refused, allergen):
    # Chennai has every allergen on some dish at an open restaurant; Bengaluru has no shellfish.
    refused("ALLERGEN_CONFLICT", service.add_to_cart, user(allergens=[allergen], city="Chennai"),
            dish(f"'{allergen}' = ANY(d.allergens)", city="Chennai")["id"])


def test_synonym_in_profile_blocks_dish(service, user, dish, refused):
    refused("ALLERGEN_CONFLICT", service.add_to_cart, user(allergens=["Prawns"], city="Chennai"),
            dish("'shellfish' = ANY(d.allergens)", city="Chennai")["id"])


def test_extra_allergen_is_saved_when_dish_is_refused(service, user, dish, refused):
    me, peanut = user(), dish("'peanut' = ANY(d.allergens)")
    refused("ALLERGEN_CONFLICT", service.add_to_cart, me, peanut["id"], extra_allergens=["nuts"])
    assert service.view_cart(me).allergens_avoided == ["peanut", "tree_nut"]
    refused("ALLERGEN_CONFLICT", service.add_to_cart, me, peanut["id"])


def test_extra_allergen_cannot_be_dropped_by_emptying_cart(service, user, dish, refused):
    me, ok = user(), dish(PLAIN)
    service.add_to_cart(me, ok["id"], extra_allergens=["peanut"])
    cart = service.add_to_cart(me, ok["id"], 0, extra_allergens=[])
    assert cart.items == [] and cart.allergens_avoided == ["peanut"]
    refused("ALLERGEN_CONFLICT", service.add_to_cart, me, dish("'peanut' = ANY(d.allergens)")["id"])


def test_new_allergen_blocks_dish_already_in_cart(service, user, dish, refused):
    me = user()
    bad = dish("""'peanut' = ANY(d.allergens) AND EXISTS (SELECT 1 FROM dishes o WHERE
                  o.restaurant_id = d.restaurant_id AND o.allergens = '{}')""")
    ok = dish(f"d.restaurant_id = '{bad['restaurant_id']}' AND {PLAIN}")
    service.add_to_cart(me, bad["id"])
    refused("ALLERGEN_CONFLICT", service.add_to_cart, me, ok["id"], extra_allergens=["peanut"])
    assert [p.code for p in service.view_cart(me).problems] == ["ALLERGEN_CONFLICT"]
    refused("ALLERGEN_CONFLICT", service.preview_order, me)
    service.add_to_cart(me, bad["id"], 0)
    service.add_to_cart(me, ok["id"])
    assert service.preview_order(me).confirmation_id


def test_fish_allergy_blocks_fish_fry(service, user, dish, refused):
    fry = dish("d.name LIKE 'Fish Fry%%'", city="Chennai")
    assert fry["allergens"] == []
    me = user(allergens=["fish"], city="Chennai")
    refused("ALLERGEN_CONFLICT", service.add_to_cart, me, fry["id"])
    assert service.search_restaurants(me, "fish fry").no_match_reason.code == "ALLERGEN_CONFLICT"


def test_seafood_blocks_prawns_and_fish_fry(service, user, dish, refused):
    me = user(allergens=["seafood"], city="Chennai")
    for name in ("Prawn Curry", "Crab Masala", "Fish Fry"):
        refused("ALLERGEN_CONFLICT", service.add_to_cart, me,
                dish(f"d.name LIKE '{name}%%'", city="Chennai")["id"])


def test_paneer_allergy_blocks_paneer_dishes(service, user, dish, refused):
    me = user(allergens=["paneer"], city="Chennai")
    refused("ALLERGEN_CONFLICT", service.add_to_cart, me,
            dish("d.name LIKE 'Paneer Biryani%%'", city="Chennai")["id"])


def test_unverified_allergen_is_stored_and_warned_about(service, user, dish, refused):
    me = user(allergens=["Sesame"])
    cart = service.add_to_cart(me, dish(PLAIN)["id"])
    assert cart.unverified_allergens == ["sesame"]
    assert "cannot check" in cart.notice
    preview = service.preview_order(me)
    assert preview.ack_reasons == ["unverified_allergen"]
    assert "cannot check these dishes for sesame" in preview.message
    refused("ACK_REQUIRED", service.place_order, me, preview.confirmation_id)
    assert service.place_order(me, preview.confirmation_id, True).status == "PLACED"


# Dish kinds each diet may order: (veg and Jain, veg not Jain, egg, nonveg)
@pytest.mark.parametrize("diet, allowed", [
    ("veg", (True, True, False, False)), ("jain", (True, False, False, False)),
    ("eggetarian", (True, True, True, False)), ("nonveg", (True, True, True, True)),
])
def test_diets(service, user, dish, refused, diet, allowed):
    kinds = ["d.veg_type = 'veg' AND d.jain_friendly", "d.veg_type = 'veg' AND NOT d.jain_friendly",
             "d.veg_type = 'egg'", "d.veg_type = 'nonveg'"]
    for where, ok in zip(kinds, allowed):
        me, found = user(diet), dish(where)
        if ok:
            assert service.add_to_cart(me, found["id"]).items[0].dish_id == found["id"]
        else:
            refused("DIET_CONFLICT", service.add_to_cart, me, found["id"])


@pytest.mark.parametrize("diet", list(rules.DIETS))
def test_menu_and_search_only_show_dishes_that_fit(service, user, db, diet):
    me = user(diet, ["dairy"])
    kinds = {d["id"]: d for d in db.execute("SELECT * FROM dishes")}
    result = service.search_restaurants(me, limit=20)
    menu = service.get_menu(me, result.restaurants[0].restaurant_id)
    shown = [d.dish_id for r in result.restaurants for d in r.dishes] + [d.dish_id for d in menu.dishes]
    assert shown
    for dish_id in shown:
        assert rules.diet_allows(kinds[dish_id], diet)
        assert "dairy" not in kinds[dish_id]["allergens"]


def test_closed_restaurant(service, user, dish, db, refused):
    city = db.execute("SELECT city FROM restaurants WHERE NOT is_open LIMIT 1").fetchone()["city"]
    closed = dish(city=city, is_open=False)
    me = user(city=city)
    refused("RESTAURANT_CLOSED", service.add_to_cart, me, closed["id"])
    assert service.get_menu(me, closed["restaurant_id"]).restaurant.is_open is False


def test_restaurant_that_closes_after_preview(service, user, dish, db, refused):
    me, ok = user(city="Pune"), dish(PLAIN, city="Pune")
    service.add_to_cart(me, ok["id"])
    confirmation = service.preview_order(me).confirmation_id
    db.execute("UPDATE restaurants SET is_open = false WHERE id = %s", (ok["restaurant_id"],))
    try:
        refused("RESTAURANT_CLOSED", service.place_order, me, confirmation)
    finally:
        db.execute("UPDATE restaurants SET is_open = true WHERE id = %s", (ok["restaurant_id"],))


def test_open_hours_are_information_only(service, user, dish, db):
    city = db.execute("""SELECT city FROM restaurants
                         WHERE is_open AND open_hours = '18:00-02:00' LIMIT 1""").fetchone()["city"]
    late = dish("r.open_hours = '18:00-02:00'", city=city)
    me = user(city=city)
    service.add_to_cart(me, late["id"])
    assert service.get_menu(me, late["restaurant_id"]).restaurant.open_hours == "18:00-02:00"


def test_out_of_area(service, user, dish, refused):
    mumbai = dish(PLAIN, city="Mumbai")
    me = user(city="Bengaluru")
    refused("OUT_OF_AREA", service.add_to_cart, me, mumbai["id"])
    refused("OUT_OF_AREA", service.get_menu, me, mumbai["restaurant_id"])
    assert {r.city for r in service.search_restaurants(me, limit=20).restaurants} == {"Bengaluru"}


def test_one_restaurant_per_cart(service, user, dish, refused):
    me, first = user(), dish(PLAIN)
    second = dish(f"{PLAIN} AND d.restaurant_id <> '{first['restaurant_id']}'")
    service.add_to_cart(me, first["id"])
    refused("DIFFERENT_RESTAURANT", service.add_to_cart, me, second["id"])
    service.add_to_cart(me, first["id"], 0)
    assert service.add_to_cart(me, second["id"]).restaurant_id == second["restaurant_id"]


def test_quantity_is_set_not_added(service, user, dish, refused):
    me, ok = user(), dish(PLAIN)
    service.add_to_cart(me, ok["id"], 3)
    assert service.add_to_cart(me, ok["id"], 2).items[0].quantity == 2
    refused("INVALID_INPUT", service.add_to_cart, me, ok["id"], -1)
    refused("INVALID_INPUT", service.add_to_cart, me, ok["id"], 51)
    refused("DISH_NOT_FOUND", service.add_to_cart, me, "D9999")


def test_max_total_is_a_hard_limit(service, user, dish, refused):
    me, ok = user(), dish(PLAIN)
    price = ok["price"]
    assert service.add_to_cart(me, ok["id"], 1, max_total=price).total == price  # equal is allowed
    refused("OVER_MAX_TOTAL", service.add_to_cart, me, ok["id"], 2)
    assert service.view_cart(me).items[0].quantity == 1


def test_lowering_max_total_blocks_preview(service, user, dish, refused):
    me, ok = user(), dish(PLAIN)
    service.add_to_cart(me, ok["id"], 3)
    refused("OVER_MAX_TOTAL", service.add_to_cart, me, ok["id"], 3, max_total=ok["price"])
    refused("OVER_MAX_TOTAL", service.preview_order, me)
    service.add_to_cart(me, ok["id"], 2)  # still over, but going down is allowed
    refused("OVER_MAX_TOTAL", service.preview_order, me)
    service.add_to_cart(me, ok["id"], 1)
    assert service.preview_order(me).cart.total == ok["price"]


def test_max_total_zero_removes_the_limit(service, user, dish, refused):
    me, ok = user(), dish(PLAIN)
    service.add_to_cart(me, ok["id"], 1, max_total=ok["price"])
    cart = service.add_to_cart(me, ok["id"], 2, max_total=0)
    assert cart.max_total is None and cart.items[0].quantity == 2
    refused("INVALID_INPUT", service.add_to_cart, me, ok["id"], 1, max_total=-1)


@pytest.mark.parametrize("idle, kept", [("1 hour 59 minutes", True), ("2 hours 1 minute", False)])
def test_limits_clear_after_two_idle_hours(service, user, dish, db, idle, kept):
    me, ok = user(), dish(PLAIN)
    service.add_to_cart(me, ok["id"], extra_allergens=["peanut"], max_total=5000)
    db.execute(f"UPDATE carts SET updated_at = now() - interval '{idle}' WHERE user_id = %s", (me,))
    for cart in (service.view_cart(me), service.add_to_cart(me, ok["id"], 2)):
        assert cart.allergens_avoided == (["peanut"] if kept else [])
        assert cart.max_total == (5000 if kept else None)


def test_search_applies_cart_limits_but_does_not_save_its_own(service, user, dish):
    me, ok = user(), dish(PLAIN)
    service.add_to_cart(me, ok["id"], extra_allergens=["dairy"], max_total=ok["price"])
    result = service.search_restaurants(me, extra_allergens=["soya"])
    assert result.applied_allergens == ["dairy", "soy"]
    assert result.applied_max_total == ok["price"]
    assert service.view_cart(me).allergens_avoided == ["dairy"]


def test_search_filters(service, user):
    me = user()
    result = service.search_restaurants(me, cuisine="chinese", veg_only=True, max_price=300,
                                        min_rating=4, min_spice=2, max_spice=4, max_eta_minutes=45)
    assert result.restaurants
    for r in result.restaurants:
        assert r.cuisine == "Chinese" and r.rating >= 4 and r.is_open
        for d in r.dishes:
            assert d.veg_type == "veg" and d.price <= 300
            assert 2 <= d.spice_level <= 4 and d.eta_minutes <= 45


def test_intent_1_has_a_valid_dish(service, user):
    """Spicy, under 300, within 30 minutes, no peanuts, vegetarian, Bengaluru."""
    me = user("veg", ["peanut"])
    result = service.search_restaurants(me, max_total=300, min_spice=3, max_eta_minutes=30)
    count = sum(r.matching_dish_count for r in result.restaurants)
    print(f"\nintent 1: {count} dishes at {result.total_restaurants} restaurants")
    assert count >= 1


@pytest.mark.parametrize("diet, allergens, city, args, code", [
    ("nonveg", ["shellfish"], "Chennai", {"query": "prawn curry"}, "ALLERGEN_CONFLICT"),
    ("nonveg", ["egg"], "Chennai", {"query": "egg fried rice"}, "ALLERGEN_CONFLICT"),
    ("veg", ["soy"], "Pune", {"cuisine": "Chinese"}, "ALLERGEN_CONFLICT"),
    ("veg", [], "Pune", {"query": "paneer biryani"}, "NOTHING_MATCHES"),
    ("nonveg", [], "Delhi", {"query": "chicken biryani"}, "NOTHING_MATCHES"),
    ("veg", [], "Chennai", {"query": "chicken biryani"}, "DIET_CONFLICT"),
])
def test_impossible_search_returns_a_reason(service, user, diet, allergens, city, args, code):
    result = service.search_restaurants(user(diet, allergens, city), **args)
    assert result.restaurants == [] and result.no_match_reason.code == code


def test_query_words_must_match_one_field(service, user):
    """Regression: 'chicken biryani' found Chicken Kathi Roll at Biryani Express 93."""
    delhi = user(city="Delhi")
    assert service.search_restaurants(delhi, "chicken biryani").restaurants == []
    by_name = service.search_restaurants(delhi, "Biryani Express 93")
    assert [r.name for r in by_name.restaurants] == ["Biryani Express 93"]
    assert by_name.matched_on == "restaurant"
    result = service.search_restaurants(user(city="Chennai"), "chicken biryani", limit=20)
    assert result.matched_on == "dish"
    assert all("Chicken Biryani" in d.name for r in result.restaurants for d in r.dishes)


@pytest.mark.parametrize("diet, query, applied, ignored", [
    ("jain", "jain lunch", ["jain"], ["lunch"]), ("veg", "vegetarian dinner", ["veg"], ["dinner"]),
    ("veg", "chinese food", [], ["food"]), ("veg", "street food", [], []),
    ("veg", "masala dosa", [], []), ("nonveg", "veg thali", ["veg"], [])])
def test_words_that_are_not_names_do_not_hide_results(service, user, diet, query, applied, ignored):
    result = service.search_restaurants(user(diet, city="Chennai" if "thali" in query else "Bengaluru"), query)
    assert result.restaurants, result.no_match_reason
    assert (result.applied_diet_words, result.ignored_words) == (applied, ignored)


@pytest.mark.parametrize("query", ["veg", "veg food", "vegetarian dinner", "jain", "jain food", "Jain lunch"])
@pytest.mark.parametrize("diet", ["nonveg", "eggetarian", "veg"])
def test_asking_for_veg_or_jain_gives_only_that(service, user, db, diet, query):
    """The profile does not enforce these words, so the search must."""
    kinds = {d["id"]: d for d in db.execute("SELECT * FROM dishes")}
    result = service.search_restaurants(user(diet), query, limit=20)
    found = [kinds[d.dish_id] for r in result.restaurants for d in r.dishes]
    assert found
    assert all(d["veg_type"] == "veg" for d in found)
    if "jain" in query.lower():
        assert all(d["jain_friendly"] for d in found)


@pytest.mark.parametrize("query", ["non veg", "Non-Veg food", "nonveg dinner", "non vegetarian"])
def test_non_veg_is_not_read_as_veg(service, user, query):
    result = service.search_restaurants(user("nonveg"), query)
    assert result.restaurants and result.applied_diet_words == ["nonveg"]
    assert all(d.veg_type == "nonveg" for r in result.restaurants for d in r.dishes)
    assert service.search_restaurants(user("veg"), query).no_match_reason.code == "DIET_CONFLICT"


@pytest.mark.parametrize("query, code", [
    ("jain chicken biryani", "REQUESTED_DIET"), ("gluten free dinner", "NOTHING_MATCHES"),
    ("vegan food", "NOTHING_MATCHES"), ("sushi", "NOTHING_MATCHES")])
def test_words_we_cannot_honour_are_never_dropped(service, user, query, code):
    result = service.search_restaurants(user("nonveg", city="Chennai"), query)
    assert result.restaurants == [] and result.no_match_reason.code == code
