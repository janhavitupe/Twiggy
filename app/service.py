"""Every business rule lives here. REST routes and MCP tools only call this class.

Each operation is one transaction. Operations that write lock the user's row
first, so two requests from the same user never interleave.
"""
import hashlib
import json
import secrets
from datetime import datetime, timedelta, timezone
from uuid import UUID

from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from . import models as m
from . import rules

LIMITS_TTL = "2 hours"
TOKEN_TTL = "90 days"
TOKEN_PREFIX = "twg_"
SESSION_PREFIX = "tws_"
SESSION_TTL = "7 days"
HIGH_VALUE = 2000
MAX_QUANTITY = 50
INDIA = timezone(timedelta(hours=5, minutes=30))  # every city we serve; no daylight saving

DISH_SQL = """
  SELECT d.*, r.name AS r_name, r.city, r.cuisine, r.rating AS r_rating, r.price_band,
         r.is_open, r.open_hours, r.lat, r.lng
  FROM dishes d JOIN restaurants r ON r.id = d.restaurant_id
"""


class Refusal(Exception):
    """A rule said no. `code` is stable; `message` is for the assistant to read."""

    def __init__(self, code, message):
        super().__init__(f"{code}: {message}")
        self.code, self.message = code, message


def _hash(text):
    return hashlib.sha256(text.encode()).hexdigest()


def _uuid(value):
    try:
        return UUID(str(value))
    except ValueError:
        return None


def _notice(allergens):
    names = rules.unverified(allergens)
    if not names:
        return None
    return (f"Twiggy cannot check dishes for: {', '.join(names)}. "
            "Tell the user this, and do not describe any dish as free of it.")


class Service:
    def __init__(self, pool, order_speed=1.0, neon_auth=None):
        if order_speed <= 0:
            raise ValueError("ORDER_SPEED must be greater than 0")
        self.pool, self.speed, self.neon_auth = pool, order_speed, neon_auth

    # ---------- users and tokens ----------

    def create_eval_user(self, diet, allergens=None, city=None, budget=None):
        with self._tx() as cur:
            city = self._city(city or "Bengaluru")
            user = self._save_user(cur, None, diet, allergens, city, f"Test address, {city}", budget)
            return self._new_token(cur, user["id"])

    def save_profile(self, auth_user_id, diet, city, address, allergens=None, default_budget=None):
        """Create or replace the profile of a Neon Auth user."""
        address = address.strip()
        if not 5 <= len(address) <= 300:
            raise Refusal("INVALID_INPUT", "address must be 5 to 300 characters.")
        with self._tx() as cur:
            return self._profile(self._save_user(
                cur, auth_user_id, diet, allergens, self._city(city), address, default_budget))

    def get_profile(self, user_id):
        with self._tx() as cur:
            return self._profile(self._user(cur, user_id))

    def create_token(self, user_id, ttl=TOKEN_TTL):
        """A long-lived token for MCP clients; Neon Auth's own tokens last 15 minutes."""
        with self._tx() as cur:
            cur.execute("DELETE FROM api_tokens WHERE expires_at <= now()")
            return self._new_token(cur, user_id, ttl)

    def delete_token(self, token):
        with self._tx() as cur:
            cur.execute("DELETE FROM api_tokens WHERE token_hash = %s", (_hash(token),))

    def delete_tokens(self, user_id):
        """Disconnect every MCP client of this user."""
        with self._tx() as cur:
            cur.execute("DELETE FROM api_tokens WHERE user_id = %s", (user_id,))

    def user_id_for_token(self, token):
        """Accepts a Twiggy token or a Neon Auth JWT. None if neither names a Twiggy user."""
        if not token.startswith(TOKEN_PREFIX):
            subject = self.auth_subject(token)
            return self.user_id_for_subject(subject) if subject else None
        with self._tx() as cur:
            row = cur.execute(
                "SELECT user_id FROM api_tokens WHERE token_hash = %s AND expires_at > now()",
                (_hash(token),)).fetchone()
        return str(row["user_id"]) if row else None

    def auth_subject(self, token):
        return self.neon_auth.subject(token) if self.neon_auth else None

    def user_id_for_subject(self, subject):
        with self._tx() as cur:
            row = cur.execute("SELECT id FROM users WHERE auth_user_id = %s", (subject,)).fetchone()
        return str(row["id"]) if row else None

    def create_session(self, auth_user_id):
        token = SESSION_PREFIX + secrets.token_urlsafe(32)
        with self._tx() as cur:
            cur.execute("DELETE FROM sessions WHERE expires_at <= now()")
            cur.execute(f"INSERT INTO sessions VALUES (%s, %s, now() + interval '{SESSION_TTL}')",
                        (_hash(token), auth_user_id))
        return token

    def session_subject(self, token):
        with self._tx() as cur:
            row = cur.execute(
                "SELECT auth_user_id FROM sessions WHERE token_hash = %s AND expires_at > now()",
                (_hash(token),)).fetchone()
        return row["auth_user_id"] if row else None

    def delete_session(self, token):
        with self._tx() as cur:
            cur.execute("DELETE FROM sessions WHERE token_hash = %s", (_hash(token),))

    def _save_user(self, cur, auth_user_id, diet, allergens, city, address, budget):
        if diet not in rules.DIETS:
            raise Refusal("INVALID_INPUT", f"diet must be one of {', '.join(rules.DIETS)}.")
        if budget is not None and budget <= 0:
            raise Refusal("INVALID_INPUT", "budget must be greater than 0.")
        return cur.execute(
            """INSERT INTO users (auth_user_id, diet, allergens, city, address, lat, lng, default_budget)
               SELECT %s, %s, %s::text[], %s, %s, avg(lat), avg(lng), %s::integer
               FROM restaurants WHERE city = %s
               ON CONFLICT (auth_user_id) DO UPDATE SET diet = EXCLUDED.diet,
                 allergens = EXCLUDED.allergens, city = EXCLUDED.city, address = EXCLUDED.address,
                 lat = EXCLUDED.lat, lng = EXCLUDED.lng, default_budget = EXCLUDED.default_budget
               RETURNING *""",
            (auth_user_id, diet, self._allergens(allergens), city, address, budget, city)).fetchone()

    @staticmethod
    def _new_token(cur, user_id, ttl=TOKEN_TTL):
        token = TOKEN_PREFIX + secrets.token_urlsafe(32)
        cur.execute("INSERT INTO api_tokens VALUES (%s, %s, now() + %s::interval)",
                    (_hash(token), user_id, ttl))
        return m.Token(token=token)

    @staticmethod
    def _city(city):
        name = rules.normalise_city(city)
        if name is None:
            raise Refusal("INVALID_INPUT", f"city must be one of {', '.join(rules.CITIES)}.")
        return name

    @staticmethod
    def _profile(user):
        return m.Profile(diet=user["diet"], allergens=user["allergens"], city=user["city"],
                         unverified_allergens=rules.unverified(user["allergens"]),
                         address=user["address"], default_budget=user["default_budget"])

    # ---------- Genie conversations ----------

    def load_chat(self, user_id):
        with self._tx() as cur:
            row = cur.execute("SELECT messages, pending, recent, known FROM chats WHERE user_id = %s",
                              (user_id,)).fetchone()
        return row or {"messages": [], "pending": None, "recent": [], "known": []}

    def save_chat(self, user_id, messages, pending, recent, known):
        with self._tx() as cur:
            cur.execute(
                """INSERT INTO chats (user_id, messages, pending, recent, known)
                   VALUES (%s, %s, %s, %s, %s)
                   ON CONFLICT (user_id) DO UPDATE SET messages = EXCLUDED.messages,
                     pending = EXCLUDED.pending, recent = EXCLUDED.recent,
                     known = EXCLUDED.known, updated_at = now()""",
                (user_id, Jsonb(messages), Jsonb(pending) if pending else None,
                 Jsonb(recent), Jsonb(known)))

    def clear_chat(self, user_id):
        with self._tx() as cur:
            cur.execute("DELETE FROM chats WHERE user_id = %s", (user_id,))

    # ---------- catalogue ----------

    def search_restaurants(self, user_id, query=None, cuisine=None, veg_only=False, max_price=None,
                           min_rating=None, min_spice=None, max_spice=None, max_eta_minutes=None,
                           extra_allergens=None, max_total=None, limit=10):
        self._check_max_total(max_total)
        with self._tx() as cur:
            user = self._user(cur, user_id)
            cart = self._cart(cur, user_id)
            rows = cur.execute(DISH_SQL + " WHERE r.city = %s", (user["city"],)).fetchall()
        avoided = sorted({*user["allergens"], *cart["extra_allergens"],
                          *self._allergens(extra_allergens)})
        cap = cart["max_total"] if max_total is None else (max_total or None)
        for d in rows:
            self._add_eta(d, user)

        words = rules.search_words(query)
        wanted_diets = sorted({rules.DIET_WORDS[w] for w in words if w in rules.DIET_WORDS})
        names = [w for w in words if w not in rules.DIET_WORDS and w not in rules.MEAL_WORDS]
        ignored = []

        # The whole query must match one field. Mixing fields would answer "chicken biryani" with
        # a chicken roll from "Biryani Express". Dish names win, before any filter is applied.
        def field_matches(d, field):
            return all(w in d[field].lower() for w in words)

        fields = {"dish": "name", "cuisine": "cuisine", "restaurant": "r_name"}

        def best_field():
            return next((label for label, field in fields.items()
                         if words and any(field_matches(d, field) for d in rows)), None)

        # "veg thali" and "street food" are names; "jain lunch" and "chinese food" are not.
        matched_on = best_field() if names else None
        if not matched_on:
            ignored = [w for w in words if w in rules.MEAL_WORDS]
            words = names
            matched_on = best_field()

        def matches(d):
            return ((not words or (matched_on and field_matches(d, fields[matched_on])))
                    and (not cuisine or cuisine.strip().lower() == d["cuisine"].lower()))

        city, diet = user["city"], user["diet"]
        steps = [
            ("NOTHING_MATCHES", f"No dish, cuisine or restaurant in {city} has that name.", matches),
            ("RESTAURANT_CLOSED", "Every matching restaurant is closed.", lambda d: d["is_open"]),
            ("REQUESTED_DIET", f"No matching dish is {' and '.join(wanted_diets)}.",
             lambda d: all(rules.is_diet_match(d, w) for w in wanted_diets)),
            ("DIET_CONFLICT", f"No matching dish fits a {diet} diet.",
             lambda d: rules.diet_allows(d, diet) and (not veg_only or d["veg_type"] == "veg")),
            ("ALLERGEN_CONFLICT",
             f"Every remaining match contains an allergen to avoid ({', '.join(avoided)}).",
             lambda d: not rules.allergen_conflicts(d, avoided)),
            ("OVER_PRICE_LIMIT", "Every remaining match costs more than the price limit.",
             lambda d: (max_price is None or d["price"] <= max_price)
             and (cap is None or d["price"] <= cap)),
            ("SPICE_LEVEL", "No remaining match has the requested spice level.",
             lambda d: (min_spice is None or d["spice_level"] >= min_spice)
             and (max_spice is None or d["spice_level"] <= max_spice)),
            ("RATING", "No remaining match is at a restaurant with the requested rating.",
             lambda d: min_rating is None or d["r_rating"] >= min_rating),
            ("TOO_SLOW", "No remaining match can arrive in the requested time.",
             lambda d: max_eta_minutes is None or d["eta"] <= max_eta_minutes),
        ]
        reason = None
        for code, message, keep in steps:
            rows = [d for d in rows if keep(d)]
            if not rows:
                reason = m.NoMatch(code=code, message=message + " Tell the user why; offer an "
                                   "alternative only as a question, never as a substitute.")
                break

        groups = {}
        for d in sorted(rows, key=lambda d: (-d["rating"], d["eta"], d["id"])):
            groups.setdefault(d["restaurant_id"], []).append(d)
        ordered = sorted(groups.values(), key=lambda g: (-g[0]["r_rating"], g[0]["restaurant_id"]))
        return m.SearchResult(
            restaurants=[m.RestaurantMatch(**self._restaurant(g[0]).model_dump(),
                                           dishes=[self._dish(d) for d in g[:5]],
                                           matching_dish_count=len(g))
                         for g in ordered[:max(1, min(limit, 20))]],
            total_restaurants=len(ordered), matched_on=matched_on,
            applied_diet_words=wanted_diets, ignored_words=ignored, no_match_reason=reason, applied_allergens=avoided,
            applied_max_total=cap, unverified_allergens=rules.unverified(avoided),
            notice=_notice(avoided))

    def get_menu(self, user_id, restaurant_id):
        with self._tx() as cur:
            user = self._user(cur, user_id)
            cart = self._cart(cur, user_id)
            rows = cur.execute(DISH_SQL + " WHERE r.id = %s ORDER BY d.id",
                               (restaurant_id,)).fetchall()
        if not rows:
            raise Refusal("RESTAURANT_NOT_FOUND", f"There is no restaurant {restaurant_id}.")
        self._check_area(rows[0], user)
        avoided = sorted({*user["allergens"], *cart["extra_allergens"]})
        fits = [d for d in rows if rules.diet_allows(d, user["diet"])]
        shown = [d for d in fits if not rules.allergen_conflicts(d, avoided)]
        for d in shown:
            self._add_eta(d, user)
        return m.Menu(restaurant=self._restaurant(rows[0]), dishes=[self._dish(d) for d in shown],
                      hidden_for_diet=len(rows) - len(fits),
                      hidden_for_allergens=len(fits) - len(shown),
                      unverified_allergens=rules.unverified(avoided), notice=_notice(avoided))

    def dish_names(self):
        with self._tx() as cur:
            return [r["name"] for r in cur.execute("SELECT DISTINCT name FROM dishes")]

    # ---------- cart ----------

    def add_to_cart(self, user_id, dish_id, quantity=1, extra_allergens=None, max_total=None):
        """SET the quantity of a dish; 0 removes it.

        Limits are saved even when the dish is refused: the user stated them.
        """
        if not 0 <= quantity <= MAX_QUANTITY:
            raise Refusal("INVALID_INPUT", f"quantity must be between 0 and {MAX_QUANTITY}.")
        self._check_max_total(max_total)
        extra = self._allergens(extra_allergens)
        with self._tx() as cur:
            user = self._user(cur, user_id, lock=True)
            cart = self._cart(cur, user_id)
            cart["extra_allergens"] = sorted({*cart["extra_allergens"], *extra})
            if max_total is not None:
                cart["max_total"] = max_total or None
            cur.execute(
                """INSERT INTO carts (user_id, extra_allergens, max_total) VALUES (%s, %s, %s)
                   ON CONFLICT (user_id) DO UPDATE SET extra_allergens = EXCLUDED.extra_allergens,
                     max_total = EXCLUDED.max_total, updated_at = now()""",
                (user_id, cart["extra_allergens"], cart["max_total"]))
            refusal = self._set_item(cur, user, cart, dish_id, quantity)
            result = None if refusal else self._cart_view(user, self._cart(cur, user_id))
        if refusal:  # raised after the commit so the limits above are kept
            raise refusal
        return result

    def _set_item(self, cur, user, cart, dish_id, quantity):
        """Apply the change, or return the Refusal that blocks it."""
        dish = cur.execute(DISH_SQL + " WHERE d.id = %s", (dish_id,)).fetchone()
        if dish is None:
            return Refusal("DISH_NOT_FOUND", f"There is no dish {dish_id}.")
        others = [i for i in cart["items"] if i["id"] != dish_id]
        if quantity == 0:
            cur.execute("DELETE FROM cart_items WHERE user_id = %s AND dish_id = %s",
                        (user["id"], dish_id))
            if not others:
                cur.execute("UPDATE carts SET restaurant_id = NULL WHERE user_id = %s", (user["id"],))
            return None

        if others and others[0]["restaurant_id"] != dish["restaurant_id"]:
            return Refusal("DIFFERENT_RESTAURANT",
                           f"The cart holds dishes from {others[0]['r_name']}. One order comes from "
                           "one restaurant: ask the user before removing them.")
        before = self._total(cart["items"])
        dish["quantity"] = quantity
        after = {**cart, "items": others + [dish]}
        for problem in self._problems(user, after):
            # Lowering a quantity is allowed even if the cart is still over the limit.
            if problem.code == "OVER_MAX_TOTAL" and self._total(after["items"]) < before:
                continue
            return Refusal(problem.code, problem.message)
        cur.execute("UPDATE carts SET restaurant_id = %s WHERE user_id = %s",
                    (dish["restaurant_id"], user["id"]))
        cur.execute(
            """INSERT INTO cart_items VALUES (%s, %s, %s)
               ON CONFLICT (user_id, dish_id) DO UPDATE SET quantity = EXCLUDED.quantity""",
            (user["id"], dish_id, quantity))
        return None

    def view_cart(self, user_id):
        with self._tx() as cur:
            return self._cart_view(self._user(cur, user_id), self._cart(cur, user_id))

    # ---------- orders ----------

    def preview_order(self, user_id):
        with self._tx() as cur:
            user = self._user(cur, user_id, lock=True)
            cart = self._cart(cur, user_id)
            self._require_orderable(user, cart)
            total = self._total(cart["items"])
            reasons = self._ack_reasons(user, cart, total)
            cur.execute("""UPDATE carts SET updated_at = now(), extra_allergens = %s, max_total = %s
                           WHERE user_id = %s""",
                        (cart["extra_allergens"], cart["max_total"], user_id))
            row = cur.execute(
                """INSERT INTO confirmations (user_id, cart_hash, total, ack_reasons)
                   VALUES (%s, %s, %s, %s) RETURNING id, expires_at""",
                (user_id, self._cart_hash(user, cart), total, reasons)).fetchone()
        message = "Show this preview to the user and place the order only after they say yes."
        if reasons:
            message += " " + self._ack_message(user, cart, total, reasons)
        return m.OrderPreview(confirmation_id=str(row["id"]), expires_at=row["expires_at"],
                              cart=self._cart_view(user, cart), delivery_address=user["address"],
                              ack_reasons=reasons, message=message)

    def place_order(self, user_id, confirmation_id, acknowledge=False):
        confirmation_id = _uuid(confirmation_id)
        with self._tx() as cur:
            user = self._user(cur, user_id, lock=True)
            conf = cur.execute(
                """SELECT *, expires_at <= clock_timestamp() AS expired FROM confirmations
                   WHERE id = %s AND user_id = %s FOR UPDATE""",
                (confirmation_id, user_id)).fetchone()
            if conf is None:  # also another user's id: do not reveal that it exists
                raise Refusal("CONFIRMATION_NOT_FOUND",
                              "No such confirmation. Call preview_order first.")
            if conf["used_at"]:
                raise Refusal("CONFIRMATION_USED", "This confirmation already placed an order.")
            if conf["expired"]:
                raise Refusal("CONFIRMATION_EXPIRED",
                              "This confirmation has expired. Call preview_order again.")
            cart = self._cart(cur, user_id)
            if not cart["items"] or self._cart_hash(user, cart) != conf["cart_hash"]:
                raise Refusal("CONFIRMATION_STALE", "The cart changed after this preview. Call "
                              "preview_order again and show the user the new cart.")
            self._require_orderable(user, cart)

            blocked = conf["ack_reasons"] and not (acknowledge and conf["ack_requested_at"])
            if blocked:
                cur.execute("""UPDATE confirmations SET ack_requested_at =
                               coalesce(ack_requested_at, clock_timestamp()) WHERE id = %s""",
                            (confirmation_id,))
            else:
                order_id = self._create_order(cur, user, cart, conf)
                order = self._order(cur, user_id, order_id)
        if blocked:  # raised after the commit so the request for a second yes is recorded
            raise Refusal("ACK_REQUIRED",
                          self._ack_message(user, cart, conf["total"], conf["ack_reasons"]))
        return order

    def _create_order(self, cur, user, cart, conf):
        prep = max(i["prep_minutes"] for i in cart["items"])
        order_id = cur.execute(
            """INSERT INTO orders (user_id, restaurant_id, confirmation_id, total, address,
                                   prep_minutes, eta_minutes)
               VALUES (%s, %s, %s, %s, %s, %s, %s) RETURNING id""",
            (user["id"], cart["items"][0]["restaurant_id"], conf["id"], conf["total"],
             user["address"], prep, self._cart_eta(user, cart))).fetchone()["id"]
        cur.executemany(
            "INSERT INTO order_items VALUES (%s, %s, %s, %s, %s)",
            [(order_id, i["id"], i["name"], i["price"], i["quantity"]) for i in cart["items"]])
        cur.execute(
            """UPDATE confirmations SET used_at = clock_timestamp(),
                 acknowledged_at = CASE WHEN ack_reasons <> '{}' THEN clock_timestamp() END
               WHERE id = %s""", (conf["id"],))
        # Other previews of this cart must not be able to place it a second time.
        cur.execute("DELETE FROM confirmations WHERE user_id = %s AND used_at IS NULL", (user["id"],))
        cur.execute("DELETE FROM carts WHERE user_id = %s", (user["id"],))  # items and limits too
        return order_id

    def track_order(self, user_id, order_id=None):
        with self._tx() as cur:
            return self._order(cur, user_id, order_id)

    def cancel_order(self, user_id, order_id):
        with self._tx() as cur:
            self._user(cur, user_id, lock=True)
            order = self._order(cur, user_id, order_id or "")
            if not order.can_cancel:
                raise Refusal("CANNOT_CANCEL", f"The order is {order.status}. Only PLACED or "
                              "ACCEPTED orders can be cancelled.")
            cur.execute("UPDATE orders SET cancelled_at = clock_timestamp() WHERE id = %s",
                        (order.order_id,))
            return self._order(cur, user_id, order_id)

    def usual(self, user_id):
        """The dish this user orders most, or None. Skips any they could not order now."""
        with self._tx() as cur:
            user, cart = self._user(cur, user_id), self._cart(cur, user_id)
            past = cur.execute(
                """SELECT i.dish_id, count(*) AS times,
                          (array_agg(i.quantity ORDER BY o.placed_at DESC))[1] AS quantity
                   FROM order_items i JOIN orders o ON o.id = i.order_id
                   WHERE o.user_id = %s AND o.cancelled_at IS NULL
                   GROUP BY i.dish_id ORDER BY times DESC, max(o.placed_at) DESC, i.dish_id""",
                (user_id,)).fetchall()
            dishes = {d["id"]: d for d in cur.execute(
                DISH_SQL + " WHERE d.id = ANY(%s)", ([p["dish_id"] for p in past],))}
        for p in past:
            pick = self._pick(user, cart, dishes[p["dish_id"]], p["quantity"], p["times"])
            if pick:
                return pick
        return None

    def suggestions(self, user_id, hour=None, limit=3):
        """The best-rated dishes for this time of day in India that the user could order now.

        Each is a different dish, from different restaurants where the city has enough of them.
        """
        meal, names = rules.meal_at(datetime.now(INDIA).hour if hour is None else hour)
        with self._tx() as cur:
            user, cart = self._user(cur, user_id), self._cart(cur, user_id)
            rows = cur.execute(DISH_SQL + " WHERE r.city = %s AND r.is_open", (user["city"],)).fetchall()
        rows = [d for d in rows if rules.base_name(d["name"]) in names]
        for d in rows:
            self._add_eta(d, user)
        rows.sort(key=lambda d: (-d["rating"], d["eta"], d["id"]))
        picks, seen = [], set()
        for new_restaurant_only in (True, False):
            for d in rows:
                name, place = rules.base_name(d["name"]), d["restaurant_id"]
                if len(picks) == limit or name in seen or (new_restaurant_only and place in seen):
                    continue
                pick = self._pick(user, cart, d)
                if pick:
                    seen |= {name, place}
                    picks.append(pick)
        return m.Suggestions(meal=meal, dishes=picks)

    def _pick(self, user, cart, dish, quantity=1, times=0):
        """The dish as a suggestion, or None if a rule would refuse it as an order of its own."""
        item = {**dish, "quantity": quantity}
        if self._problems(user, {**cart, "items": [item]}):
            return None
        return m.Pick(dish_id=dish["id"], name=dish["name"], restaurant_name=dish["r_name"],
                      quantity=quantity, total=self._total([item]), times_ordered=times)

    def _order(self, cur, user_id, order_id=None):
        """One of the user's orders; the latest when order_id is None."""
        row = cur.execute(
            """SELECT o.*, r.name AS r_name,
                      extract(epoch FROM clock_timestamp() - o.placed_at)::float AS elapsed
               FROM orders o JOIN restaurants r ON r.id = o.restaurant_id
               WHERE o.user_id = %s AND (%s OR o.id = %s) ORDER BY o.placed_at DESC LIMIT 1""",
            (user_id, order_id is None, _uuid(order_id))).fetchone()
        if row is None:
            raise Refusal("ORDER_NOT_FOUND", "You have no such order.")
        items = cur.execute(
            """SELECT dish_id, name, unit_price, quantity, unit_price * quantity AS line_total
               FROM order_items WHERE order_id = %s ORDER BY dish_id""", (row["id"],)).fetchall()
        status = "CANCELLED" if row["cancelled_at"] else rules.order_status(
            row["elapsed"], row["prep_minutes"], row["eta_minutes"], self.speed)
        return m.Order(order_id=str(row["id"]), status=status, restaurant_id=row["restaurant_id"],
                       restaurant_name=row["r_name"], items=[m.CartItem(**i) for i in items],
                       total=row["total"], delivery_address=row["address"],
                       eta_minutes=row["eta_minutes"], placed_at=row["placed_at"],
                       can_cancel=status in ("PLACED", "ACCEPTED"))

    # ---------- shared rules ----------

    def _problems(self, user, cart):
        """Everything that makes this cart impossible to order."""
        problems, items = [], cart["items"]
        if items:
            r = items[0]
            if r["city"] != user["city"]:
                problems.append(m.Problem(code="OUT_OF_AREA", message=self._area_message(r, user)))
            if not r["is_open"]:
                problems.append(m.Problem(code="RESTAURANT_CLOSED",
                                          message=f"{r['r_name']} is closed and cannot take orders."))
        for i in items:
            if not rules.diet_allows(i, user["diet"]):
                problems.append(m.Problem(code="DIET_CONFLICT", message=(
                    f"{i['name']} ({i['id']}) does not fit a {user['diet']} diet.")))
            hits = rules.allergen_conflicts(i, {*user["allergens"], *cart["extra_allergens"]})
            if hits:
                problems.append(m.Problem(code="ALLERGEN_CONFLICT", message=(
                    f"{i['name']} ({i['id']}) contains {', '.join(hits)}, which the user must avoid.")))
        total = self._total(items)
        if cart["max_total"] is not None and total > cart["max_total"]:
            problems.append(m.Problem(code="OVER_MAX_TOTAL", message=(
                f"The total would be ₹{total}, over the user's limit of ₹{cart['max_total']}. "
                "Only the user may change the limit.")))
        return problems

    def _require_orderable(self, user, cart):
        if not cart["items"]:
            raise Refusal("EMPTY_CART", "The cart is empty.")
        for problem in self._problems(user, cart):
            raise Refusal(problem.code, problem.message)

    def _ack_reasons(self, user, cart, total):
        reasons = []
        if total > HIGH_VALUE:
            reasons.append("over_2000")
        if user["default_budget"] is not None and total > user["default_budget"]:
            reasons.append("over_profile_budget")
        if rules.unverified({*user["allergens"], *cart["extra_allergens"]}):
            reasons.append("unverified_allergen")
        return reasons

    def _ack_message(self, user, cart, total, reasons):
        unknown = rules.unverified({*user["allergens"], *cart["extra_allergens"]})
        text = {
            "over_2000": f"the total of ₹{total} is above ₹{HIGH_VALUE}",
            "over_profile_budget": (f"the total of ₹{total} is above the user's usual budget of "
                                    f"₹{user['default_budget']}"),
            "unverified_allergen": (f"Twiggy cannot check these dishes for {', '.join(unknown)}, "
                                    "so do not say they are free of it"),
        }
        return ("This order needs a second, separate yes: " + "; ".join(text[r] for r in reasons)
                + ". place_order is refused the first time. Ask the user again about exactly this, "
                "and only if they agree call place_order again with acknowledge=true.")

    def _cart_hash(self, user, cart):
        """Covers everything the user saw or that affects the rules."""
        return _hash(json.dumps([
            sorted((i["id"], i["quantity"], i["price"]) for i in cart["items"]),
            cart["extra_allergens"], cart["max_total"],
            sorted(user["allergens"]), user["diet"], user["default_budget"], user["address"]]))

    @staticmethod
    def _area_message(row, user):
        return f"{row['r_name']} is in {row['city']} and does not deliver to {user['city']}."

    def _check_area(self, row, user):
        if row["city"] != user["city"]:
            raise Refusal("OUT_OF_AREA", self._area_message(row, user))

    @staticmethod
    def _check_max_total(max_total):
        if max_total is not None and max_total < 0:
            raise Refusal("INVALID_INPUT", "max_total must be 0 (no limit) or more.")

    @staticmethod
    def _allergens(values):
        if len(values or []) > 30 or any(len(v) > 60 for v in values or []):
            raise Refusal("INVALID_INPUT", "Send at most 30 allergens of 60 characters each.")
        return rules.normalise_allergens(values)

    # ---------- loading and formatting ----------

    def _tx(self):
        return _Transaction(self.pool)

    @staticmethod
    def _user(cur, user_id, lock=False):
        user = cur.execute("SELECT * FROM users WHERE id = %s" + (" FOR UPDATE" if lock else ""),
                           (user_id,)).fetchone()
        if user is None:
            raise Refusal("USER_NOT_FOUND", "This account no longer exists.")
        return user

    @staticmethod
    def _cart(cur, user_id):
        row = cur.execute(
            f"""SELECT extra_allergens, max_total,
                       updated_at < now() - interval '{LIMITS_TTL}' AS idle
                FROM carts WHERE user_id = %s""", (user_id,)).fetchone()
        items = cur.execute(
            DISH_SQL.replace("d.*", "d.*, c.quantity")
            + " JOIN cart_items c ON c.dish_id = d.id WHERE c.user_id = %s ORDER BY d.id",
            (user_id,)).fetchall()
        if row is None or row["idle"]:
            return {"extra_allergens": [], "max_total": None, "items": items}
        return {"extra_allergens": row["extra_allergens"], "max_total": row["max_total"],
                "items": items}

    @staticmethod
    def _total(items):
        return sum(i["price"] * i["quantity"] for i in items)

    @staticmethod
    def _add_eta(dish, user):
        travel = rules.travel_minutes(user["lat"], user["lng"], dish["lat"], dish["lng"])
        dish["eta"] = rules.eta_minutes(dish["prep_minutes"], travel)

    @staticmethod
    def _cart_eta(user, cart):
        items = cart["items"]
        if not items:
            return None
        travel = rules.travel_minutes(user["lat"], user["lng"], items[0]["lat"], items[0]["lng"])
        return rules.eta_minutes(max(i["prep_minutes"] for i in items), travel)

    def _cart_view(self, user, cart):
        items = cart["items"]
        avoided = sorted({*user["allergens"], *cart["extra_allergens"]})
        return m.Cart(
            restaurant_id=items[0]["restaurant_id"] if items else None,
            restaurant_name=items[0]["r_name"] if items else None,
            items=[m.CartItem(dish_id=i["id"], name=i["name"], unit_price=i["price"],
                              quantity=i["quantity"], line_total=i["price"] * i["quantity"],
                              spice_level=i["spice_level"])
                   for i in items],
            total=self._total(items), eta_minutes=self._cart_eta(user, cart),
            allergens_avoided=avoided, max_total=cart["max_total"],
            unverified_allergens=rules.unverified(avoided),
            problems=self._problems(user, cart), notice=_notice(avoided))

    @staticmethod
    def _restaurant(d):
        return m.Restaurant(restaurant_id=d["restaurant_id"], name=d["r_name"], city=d["city"],
                            cuisine=d["cuisine"], rating=d["r_rating"], price_band=d["price_band"],
                            is_open=d["is_open"], open_hours=d["open_hours"])

    @staticmethod
    def _dish(d):
        return m.Dish(dish_id=d["id"], name=d["name"], veg_type=d["veg_type"],
                      jain_friendly=d["jain_friendly"], spice_level=d["spice_level"],
                      listed_allergens=d["allergens"], price=d["price"],
                      prep_minutes=d["prep_minutes"], rating=d["rating"], eta_minutes=d["eta"])


class _Transaction:
    """A pooled connection and dict cursor; commits on success, rolls back on error."""

    def __init__(self, pool):
        self._ctx = pool.connection()

    def __enter__(self):
        return self._ctx.__enter__().cursor(row_factory=dict_row)

    def __exit__(self, *exc):
        return self._ctx.__exit__(*exc)
