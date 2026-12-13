CREATE TABLE IF NOT EXISTS retired_hitpay_checkout (
    reference varchar PRIMARY KEY,
    order_id integer NOT NULL REFERENCES "order"(id) ON DELETE CASCADE,
    request_id varchar,
    expected_cents integer,
    expected_currency varchar,
    verified_paid_at timestamptz
);
CREATE INDEX IF NOT EXISTS ix_retired_hitpay_checkout_order_id ON retired_hitpay_checkout (order_id);
CREATE INDEX IF NOT EXISTS ix_retired_hitpay_checkout_request_id ON retired_hitpay_checkout (request_id);
