ALTER TABLE retired_hitpay_checkout
    ADD COLUMN IF NOT EXISTS captured_at timestamptz,
    ADD COLUMN IF NOT EXISTS retired_at timestamptz NOT NULL DEFAULT now(),
    ADD COLUMN IF NOT EXISTS next_check_at timestamptz;
CREATE INDEX IF NOT EXISTS ix_retired_hitpay_checkout_next_check_at
    ON retired_hitpay_checkout (next_check_at);

-- Pick up recent cancellations including those where the browser never returned.
-- This schedules verification only: never infer payment from an order or a log.
INSERT INTO retired_hitpay_checkout
    (reference, order_id, request_id, expected_cents, expected_currency, retired_at)
SELECT COALESCE(NULLIF(hitpay_checkout_reference, ''), 'pos-order-' || id),
       id, hitpay_payment_request_id, hitpay_expected_cents, hitpay_expected_currency,
       hitpay_checkout_started_at
FROM "order"
WHERE payment_before_prep AND (status = 'cancelled' OR staff_terminal_checkout)
  AND hitpay_checkout_started_at >= now() - interval '48 hours'
  AND hitpay_payment_request_id IS NOT NULL AND hitpay_expected_cents > 0
  AND hitpay_expected_currency IS NOT NULL
  AND NOT (paid_at IS NOT NULL AND payment_method IS NOT DISTINCT FROM 'hitpay')
ON CONFLICT (reference) DO NOTHING;

UPDATE retired_hitpay_checkout r SET next_check_at = now()
FROM "order" o WHERE o.id = r.order_id AND r.verified_paid_at IS NULL
  AND o.created_at >= (now() AT TIME ZONE 'UTC') - interval '48 hours'
  AND r.next_check_at IS NULL;
