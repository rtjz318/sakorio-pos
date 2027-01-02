-- Keep the original QR tickets for refunds and reporting, linked to a single cashier tender.
ALTER TABLE "order" ADD COLUMN IF NOT EXISTS counter_payment_group varchar(36);
CREATE INDEX IF NOT EXISTS ix_order_counter_payment_group ON "order" (counter_payment_group)
    WHERE counter_payment_group IS NOT NULL;
