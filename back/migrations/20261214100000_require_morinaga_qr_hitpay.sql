ALTER TABLE tenant ADD COLUMN IF NOT EXISTS require_payment_before_prep boolean NOT NULL DEFAULT false;
ALTER TABLE "order" ADD COLUMN IF NOT EXISTS requires_hitpay boolean NOT NULL DEFAULT false;

-- Scope the new policy to Morinaga. Do not rewrite orders already placed.
UPDATE tenant SET require_payment_before_prep = TRUE
WHERE id = 3 AND lower(btrim(name)) = 'morinaga ramen izakaya' AND NOT is_demo;
