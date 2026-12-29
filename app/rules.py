"""Pure rules: allergens, diets, cities, ETA and order status. No database access."""
import math
import re

KNOWN_ALLERGENS = {"dairy", "gluten", "soy", "peanut", "tree_nut", "egg", "shellfish"}

# Only mappings the project owner approved. Anything else is stored as unverified.
SYNONYMS = {
    "nut": {"peanut", "tree_nut"},
    "groundnut": {"peanut"},
    **dict.fromkeys(["cashew", "almond", "walnut", "pistachio", "hazelnut"], {"tree_nut"}),
    **dict.fromkeys(["milk", "lactose", "paneer", "cheese", "butter", "ghee", "curd", "cream"],
                    {"dairy"}),
    **dict.fromkeys(["wheat", "maida"], {"gluten"}),
    **dict.fromkeys(["soya", "tofu"], {"soy"}),
    **dict.fromkeys(["prawn", "shrimp", "crab", "lobster"], {"shellfish"}),
    "seafood": {"shellfish", "fish"},
    "fish": {"fish"},  # not in the dataset; see dish_allergens
}

DIETS = {
    "veg": {"veg"},
    "jain": {"veg"},
    "eggetarian": {"veg", "egg"},
    "nonveg": {"veg", "egg", "nonveg"},
}

CITIES = ("Bengaluru", "Chennai", "Delhi", "Hyderabad", "Mumbai", "Pune")
CITY_ALIASES = {"bangalore": "Bengaluru", "bombay": "Mumbai", "new delhi": "Delhi"}

# Words in a search that are not part of any name. Meal words are skipped; diet words become filters,
# so "jain lunch" finds Jain dishes for every user, whatever their profile says.
MEAL_WORDS = {"lunch", "dinner", "breakfast", "snack", "meal", "food", "dish", "order"}
DIET_WORDS = {"veg": "veg", "vegetarian": "veg", "jain": "jain", "nonveg": "nonveg"}

# (first hour, meal, dishes people eat then). Hours before the first row belong to the last one.
MEALS = [
    (5, "breakfast", {"Idli Sambar", "Medu Vada", "Rava Upma", "Masala Dosa", "Mysore Masala Dosa", "Aloo Paratha",
                      "Chole Bhature", "Vada Pav"}),
    (11, "lunch", {"Veg Thali", "Lemon Rice", "Chole Bhature", "Millet Khichdi", "Quinoa Salad", "Veg Dum Biryani",
                   "Paneer Biryani", "Egg Biryani", "Hyderabadi Chicken Biryani", "Grilled Chicken Bowl", "Fish Fry",
                   "Dal Makhani", "Paneer Tikka Salad", "Masala Dosa", "Schezwan Fried Rice"}),
    (16, "snack", {"Vada Pav", "Pav Bhaji", "Bhel Puri", "Pani Puri", "Dabeli", "Sprouts Chaat", "Medu Vada",
                   "Chicken Kathi Roll", "Idli Sambar", "Veg Manchurian"}),
    (19, "dinner", {"Dal Makhani", "Paneer Butter Masala", "Kadai Paneer", "Butter Chicken", "Rogan Josh",
                    "Veg Hakka Noodles", "Chettinad Chicken", "Prawn Curry", "Millet Khichdi", "Egg Fried Rice",
                    "Veg Thali", "Veg Dum Biryani", "Mutton Biryani", "Masala Dosa", "Paneer Tikka Salad"}),
    (23, "late-night", {"Pav Bhaji", "Veg Hakka Noodles", "Egg Fried Rice", "Schezwan Fried Rice", "Fruit Custard",
                        "Chicken Kathi Roll", "Chocolate Brownie", "Gulab Jamun", "Vada Pav", "Masala Dosa",
                        "Sprouts Chaat", "Idli Sambar", "Rasmalai"}),
]

TRAVEL_KMPH = 20
ACCEPTED_AFTER_S = 60
PREPARING_AFTER_S = 120  # real seconds at every speed, so cancelling stays possible


def normalise_allergens(values):
    """Return sorted canonical names. Unknown names are kept, never dropped."""
    found = set()
    for value in values or []:
        for part in value.split(","):
            key = re.sub(r"[\s_-]+", "_", part.strip().lower())
            if not key:
                continue
            singular = key[:-1] if key.endswith("s") else key
            for candidate in (key, singular):
                if candidate in KNOWN_ALLERGENS:
                    found.add(candidate)
                    break
                if candidate in SYNONYMS:
                    found |= SYNONYMS[candidate]
                    break
            else:
                found.add(key.replace("_", " "))
    return sorted(found)


def unverified(allergens):
    """Allergens the dataset does not list, so no dish can be cleared of them."""
    return sorted(set(allergens) - KNOWN_ALLERGENS)


def dish_allergens(dish):
    found = set(dish["allergens"])
    if "fish" in dish["name"].lower():  # Fish Fry lists no allergens
        found.add("fish")
    return found


def allergen_conflicts(dish, allergens):
    return sorted(dish_allergens(dish) & set(allergens))


def diet_allows(dish, diet):
    return dish["veg_type"] in DIETS[diet] and (diet != "jain" or dish["jain_friendly"])


def search_words(query):
    """Split a search into lower-case words, with simple plurals removed and "non veg" kept whole."""
    text = re.sub(r"\bnon[\s-]*veg(?:etarian)?\b", "nonveg", (query or "").lower())
    return [w[:-1] if len(w) > 3 and w.endswith("s") else w for w in text.replace("-", " ").split()]


def is_diet_match(dish, wanted):
    """Whether a dish is what someone means by asking for veg, jain or nonveg food."""
    if wanted == "nonveg":
        return dish["veg_type"] == "nonveg"
    return diet_allows(dish, wanted)


def base_name(name):
    """"Masala Dosa (Large)" is a Masala Dosa."""
    return name.split(" (")[0]


def meal_at(hour):
    """The (meal, dish names) for an hour from 0 to 23."""
    return next(((meal, names) for start, meal, names in reversed(MEALS) if hour >= start), MEALS[-1][1:])


def normalise_city(city):
    """Return the canonical city, or None if Twiggy does not serve it."""
    key = " ".join(city.lower().split())
    return CITY_ALIASES.get(key) or next((c for c in CITIES if c.lower() == key), None)


def travel_minutes(lat1, lng1, lat2, lng2):
    p1, p2 = math.radians(lat1), math.radians(lat2)
    a = (math.sin((p2 - p1) / 2) ** 2
         + math.cos(p1) * math.cos(p2) * math.sin(math.radians(lng2 - lng1) / 2) ** 2)
    km = 2 * 6371 * math.asin(math.sqrt(a))
    return km / TRAVEL_KMPH * 60


def eta_minutes(prep_minutes, travel):
    return math.ceil(prep_minutes + travel)


def order_timeline(prep_minutes, eta, speed):
    """Seconds after placing at which each status starts.

    At speed 1 the order arrives at its ETA. Higher speeds shorten only what
    follows the first two minutes.
    """
    def scaled(minutes):
        return PREPARING_AFTER_S + max(0, minutes * 60 - PREPARING_AFTER_S) / speed

    return [("PLACED", 0), ("ACCEPTED", ACCEPTED_AFTER_S), ("PREPARING", PREPARING_AFTER_S),
            ("OUT_FOR_DELIVERY", scaled(prep_minutes)), ("DELIVERED", scaled(eta))]


def order_status(elapsed_s, prep_minutes, eta, speed):
    status = "PLACED"
    for name, starts in order_timeline(prep_minutes, eta, speed):
        if elapsed_s >= starts:
            status = name
    return status
