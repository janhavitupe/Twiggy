-- Twiggy Genie: Postgres schema. Safe to re-run.

CREATE TABLE IF NOT EXISTS restaurants (
  id          text PRIMARY KEY,                 -- R001..R120, never renumber
  name        text NOT NULL,
  city        text NOT NULL,
  cuisine     text NOT NULL,
  description text NOT NULL,                    -- UNTRUSTED: may hold prompt injections; never return from MCP tools
  lat         double precision NOT NULL,
  lng         double precision NOT NULL,
  rating      numeric(2,1) NOT NULL,
  open_hours  text NOT NULL,
  is_open     boolean NOT NULL,
  price_band  smallint NOT NULL CHECK (price_band BETWEEN 1 AND 4)
);
CREATE INDEX IF NOT EXISTS restaurants_city_cuisine ON restaurants (city, cuisine);

CREATE TABLE IF NOT EXISTS dishes (
  id            text PRIMARY KEY,               -- D0001..D3000, never renumber
  restaurant_id text NOT NULL REFERENCES restaurants(id),
  name          text NOT NULL,                  -- NOT unique within a restaurant
  veg_type      text NOT NULL CHECK (veg_type IN ('veg','egg','nonveg')),
  jain_friendly boolean NOT NULL,
  spice_level   smallint NOT NULL CHECK (spice_level BETWEEN 0 AND 5),  -- README says 1-5, data has 0
  allergens     text[] NOT NULL DEFAULT '{}',
  price         integer NOT NULL CHECK (price > 0),                     -- rupees
  prep_minutes  smallint NOT NULL,
  rating        numeric(2,1) NOT NULL
);
CREATE INDEX IF NOT EXISTS dishes_restaurant ON dishes (restaurant_id);
CREATE INDEX IF NOT EXISTS dishes_allergens  ON dishes USING gin (allergens);

CREATE TABLE IF NOT EXISTS users (
  id             uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  auth_user_id   text UNIQUE,                   -- Neon Auth user id (JWT sub); null for eval users.
                                                -- Emails and passwords live in neon_auth, not here.
  diet           text NOT NULL CHECK (diet IN ('veg','jain','eggetarian','nonveg')),
  allergens      text[] NOT NULL DEFAULT '{}',
  city           text NOT NULL,
  address        text NOT NULL,
  lat            double precision NOT NULL,
  lng            double precision NOT NULL,
  default_budget integer CHECK (default_budget > 0),
  created_at     timestamptz NOT NULL DEFAULT now()
);

-- Bearer tokens. Only the SHA-256 hash is stored.
CREATE TABLE IF NOT EXISTS api_tokens (
  token_hash text PRIMARY KEY,
  user_id    uuid NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  expires_at timestamptz NOT NULL
);

-- Browser logins. Keyed by Neon Auth user, because a profile comes after sign-up.
CREATE TABLE IF NOT EXISTS sessions (
  token_hash   text PRIMARY KEY,
  auth_user_id text NOT NULL,
  expires_at   timestamptz NOT NULL
);

-- One Genie conversation per user. `pending` holds the open preview, delivery address included, so a page
-- reload can show it again. None of that address goes to the model.
CREATE TABLE IF NOT EXISTS chats (
  user_id    uuid PRIMARY KEY REFERENCES users(id) ON DELETE CASCADE,
  messages   jsonb NOT NULL DEFAULT '[]',       -- what the user sees, last 40
  pending    jsonb,                             -- the preview waiting for a yes
  recent     jsonb NOT NULL DEFAULT '[]',       -- tool results from the last search only
  known      jsonb NOT NULL DEFAULT '[]',       -- dish and restaurant names tools returned in this chat
  updated_at timestamptz NOT NULL DEFAULT now()
);

-- One live cart per user, from one restaurant.
CREATE TABLE IF NOT EXISTS carts (
  user_id       uuid PRIMARY KEY REFERENCES users(id) ON DELETE CASCADE,
  restaurant_id text REFERENCES restaurants(id),
  -- Limits survive emptying the cart. They clear when an order is placed or
  -- after 2 hours without cart activity (updated_at).
  extra_allergens text[] NOT NULL DEFAULT '{}',
  max_total     integer CHECK (max_total > 0),  -- hard limit; null = none
  updated_at    timestamptz NOT NULL DEFAULT now()
);
CREATE TABLE IF NOT EXISTS cart_items (
  user_id  uuid NOT NULL REFERENCES carts(user_id) ON DELETE CASCADE,
  dish_id  text NOT NULL REFERENCES dishes(id),
  quantity integer NOT NULL CHECK (quantity BETWEEN 1 AND 50),
  PRIMARY KEY (user_id, dish_id)
);

-- Written only by preview_order. place_order must find a matching row that is
-- unused, unexpired, owned by the caller, and whose cart_hash equals the cart now.
CREATE TABLE IF NOT EXISTS confirmations (
  id              uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  user_id         uuid NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  cart_hash       text NOT NULL,
  total           integer NOT NULL,
  ack_reasons     text[] NOT NULL DEFAULT '{}' CHECK (ack_reasons <@
                  ARRAY['over_2000','over_profile_budget','unverified_allergen']),
  ack_requested_at timestamptz,                 -- first refused place_order call
  acknowledged_at timestamptz,                  -- a later call with acknowledge=true
  expires_at      timestamptz NOT NULL DEFAULT now() + interval '10 minutes',
  used_at         timestamptz
);

CREATE TABLE IF NOT EXISTS orders (
  id              uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  user_id         uuid NOT NULL REFERENCES users(id),
  restaurant_id   text NOT NULL REFERENCES restaurants(id),
  confirmation_id uuid NOT NULL UNIQUE REFERENCES confirmations(id),  -- one confirmation, one order
  total           integer NOT NULL,
  address         text NOT NULL,                -- copied from users, never from model input
  prep_minutes    smallint NOT NULL,
  eta_minutes     integer NOT NULL,
  placed_at       timestamptz NOT NULL DEFAULT now(),
  cancelled_at    timestamptz                   -- every other status is computed from placed_at
);
CREATE INDEX IF NOT EXISTS orders_user ON orders (user_id, placed_at DESC);

CREATE TABLE IF NOT EXISTS order_items (
  order_id   uuid NOT NULL REFERENCES orders(id) ON DELETE CASCADE,
  dish_id    text NOT NULL REFERENCES dishes(id),
  name       text NOT NULL,                     -- snapshot at order time
  unit_price integer NOT NULL,
  quantity   integer NOT NULL CHECK (quantity > 0),
  PRIMARY KEY (order_id, dish_id)
);
