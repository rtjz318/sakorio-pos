-- NULL for ordinary orders. Keep every submitted round key until the bill is retired,
-- so even a late network retry cannot send an earlier round to the kitchen twice.
ALTER TABLE "order" ADD COLUMN IF NOT EXISTS staff_hold_rounds jsonb;
