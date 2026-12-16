-- NULL = not enrolled; a cashier's explicit OFF must survive migration repairs.
ALTER TABLE tenant ADD COLUMN IF NOT EXISTS lunch_specials_enabled boolean;
UPDATE tenant SET lunch_specials_enabled = TRUE
WHERE id = 3 AND lower(btrim(name)) = 'morinaga ramen izakaya'
  AND NOT is_demo AND lunch_specials_enabled IS NULL;
