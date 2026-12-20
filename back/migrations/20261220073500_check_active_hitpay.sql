ALTER TABLE "order" ADD COLUMN IF NOT EXISTS hitpay_next_check_at timestamptz;
CREATE INDEX IF NOT EXISTS ix_order_hitpay_due ON "order" (hitpay_next_check_at)
    WHERE hitpay_next_check_at IS NOT NULL;

-- Resume only current hosted checkouts, not historical unpaid bills.
UPDATE "order" SET hitpay_next_check_at = now()
WHERE payment_before_prep AND paid_at IS NULL AND prep_released_at IS NULL
  AND deleted_at IS NULL AND status = 'pending'
  AND NOT staff_terminal_checkout AND NOT hitpay_checkout_superseded
  AND hitpay_payment_request_id IS NOT NULL AND hitpay_next_check_at IS NULL
  AND hitpay_checkout_started_at >= now() - interval '15 minutes';
