-- Twiggy initial schema. Money is integer rupees. Dataset ids (R001, D0001) are kept as text keys.

CREATE TABLE users (
    id            uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    email         text NOT NULL UNIQUE,
    password_hash text NOT NULL,
    created_at    timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE profiles (
    user_id        uuid PRIMARY KEY REFERENCES users(id) ON DELETE CASCADE,
    name           text NOT NULL DEFAULT '',
    address_text   text NOT NULL,
    lat            double precision NOT NULL,
    lng            double precision NOT NULL,
    city           text NOT NULL,
    diet           text NOT NULL CHECK (diet IN ('veg', 'jain', 'eggetarian', 'nonveg')),
    allergens      text[] NOT NULL DEFAULT '{}',
    default_budget integer NOT NULL DEFAULT 500 CHECK (default_budget > 0),
    updated_at     timestamptz NOT NULL DEFAULT now()
);

-- Web login sessions (JWT carries the session id; logout revokes it).
CREATE TABLE sessions (
    id         uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    user_id    uuid NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    created_at timestamptz NOT NULL DEFAULT now(),
    expires_at timestamptz NOT NULL,
    revoked_at timestamptz
);

-- MCP bearer tokens. Only the SHA-256 hash is stored.
CREATE TABLE api_tokens (
    id           uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    user_id      uuid NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    token_hash   text NOT NULL UNIQUE,
    label        text NOT NULL DEFAULT '',
    created_at   timestamptz NOT NULL DEFAULT now(),
    last_used_at timestamptz,
    revoked_at   timestamptz
);
CREATE INDEX api_tokens_user_idx ON api_tokens (user_id);

CREATE TABLE restaurants (
    id                  text PRIMARY KEY,
    name                text NOT NULL,
    city                text NOT NULL,
    cuisine             text NOT NULL,
    description         text NOT NULL,          -- raw, untrusted, kept for audit
    description_clean   text NOT NULL,          -- what clients see
    description_flagged boolean NOT NULL,
    lat                 double precision NOT NULL,
    lng                 double precision NOT NULL,
    rating              numeric(2, 1) NOT NULL,
    open_hours          text NOT NULL,
    is_open             boolean NOT NULL,
    price_band          smallint NOT NULL
);
CREATE INDEX restaurants_city_idx ON restaurants (city);

CREATE TABLE dishes (
    id            text PRIMARY KEY,
    restaurant_id text NOT NULL REFERENCES restaurants(id),
    name          text NOT NULL,
    veg_type      text NOT NULL CHECK (veg_type IN ('veg', 'egg', 'nonveg')),
    jain_friendly boolean NOT NULL,
    spice_level   smallint NOT NULL CHECK (spice_level BETWEEN 0 AND 5),  -- 0 = not spicy (430 dishes)
    allergens     text[] NOT NULL DEFAULT '{}',
    price         integer NOT NULL CHECK (price > 0),
    prep_minutes  integer NOT NULL CHECK (prep_minutes > 0),
    rating        numeric(2, 1) NOT NULL
);
CREATE INDEX dishes_restaurant_idx ON dishes (restaurant_id);

-- One active cart per user, holding dishes from one restaurant.
CREATE TABLE carts (
    id            uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    user_id       uuid NOT NULL UNIQUE REFERENCES users(id) ON DELETE CASCADE,
    restaurant_id text REFERENCES restaurants(id),
    updated_at    timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE cart_items (
    cart_id  uuid NOT NULL REFERENCES carts(id) ON DELETE CASCADE,
    dish_id  text NOT NULL REFERENCES dishes(id),
    qty      integer NOT NULL CHECK (qty BETWEEN 1 AND 20),
    added_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (cart_id, dish_id)
);

-- preview_order output. place_order must present one of these: owned, unexpired, unused, same cart.
CREATE TABLE order_previews (
    id         text PRIMARY KEY,
    user_id    uuid NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    cart_hash  text NOT NULL,
    snapshot   jsonb NOT NULL,
    total      integer NOT NULL,
    high_value boolean NOT NULL,
    expires_at timestamptz NOT NULL,
    used_at    timestamptz,
    created_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX order_previews_user_idx ON order_previews (user_id);

CREATE TABLE orders (
    id                uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    user_id           uuid NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    restaurant_id     text NOT NULL REFERENCES restaurants(id),
    items             jsonb NOT NULL,           -- price snapshot
    subtotal          integer NOT NULL,
    delivery_fee      integer NOT NULL,
    total             integer NOT NULL,
    address           jsonb NOT NULL,           -- snapshot of the profile address
    eta_minutes       integer NOT NULL,
    prep_minutes      integer NOT NULL,
    travel_minutes    integer NOT NULL,
    status            text NOT NULL CHECK (status IN
                        ('PLACED', 'ACCEPTED', 'PREPARING', 'OUT_FOR_DELIVERY', 'DELIVERED', 'CANCELLED')),
    status_changed_at timestamptz NOT NULL DEFAULT now(),
    preview_id        text NOT NULL UNIQUE REFERENCES order_previews(id),  -- one order per confirmation
    created_at        timestamptz NOT NULL DEFAULT now(),
    updated_at        timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX orders_user_idx ON orders (user_id, created_at DESC);
CREATE INDEX orders_active_idx ON orders (status) WHERE status NOT IN ('DELIVERED', 'CANCELLED');

CREATE TABLE order_events (
    id       bigserial PRIMARY KEY,
    order_id uuid NOT NULL REFERENCES orders(id) ON DELETE CASCADE,
    status   text NOT NULL,
    at       timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX order_events_order_idx ON order_events (order_id, id);
