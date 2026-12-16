ALTER TABLE tenant ADD COLUMN IF NOT EXISTS print_restaurant_receipt_copy boolean NOT NULL DEFAULT false;

-- Enable for Morinaga only; do not queue copies for historical payments.
UPDATE tenant SET print_restaurant_receipt_copy = true
WHERE id = 3 AND lower(btrim(name)) = 'morinaga ramen izakaya' AND NOT is_demo;
