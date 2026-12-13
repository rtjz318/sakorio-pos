ALTER TABLE "order"
    ADD COLUMN IF NOT EXISTS payment_before_prep boolean NOT NULL DEFAULT false,
    ADD COLUMN IF NOT EXISTS prep_released_at timestamptz,
    ADD COLUMN IF NOT EXISTS hitpay_checkout_started_at timestamptz,
    ADD COLUMN IF NOT EXISTS hitpay_checkout_url text,
    ADD COLUMN IF NOT EXISTS hitpay_expected_cents integer,
    ADD COLUMN IF NOT EXISTS hitpay_expected_currency varchar,
    ADD COLUMN IF NOT EXISTS hitpay_charge_id varchar;
