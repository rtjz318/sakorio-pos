ALTER TABLE tenant ADD COLUMN IF NOT EXISTS lunch_override_until TIMESTAMPTZ;

-- Retire the old unbounded Morinaga preview once, without undoing timed overrides.
UPDATE tenant SET force_lunch = FALSE, lunch_specials_enabled = TRUE
WHERE id = 3 AND lower(trim(name)) = 'morinaga ramen izakaya' AND NOT is_demo
  AND lunch_override_until IS NULL AND (force_lunch OR lunch_specials_enabled = FALSE);
