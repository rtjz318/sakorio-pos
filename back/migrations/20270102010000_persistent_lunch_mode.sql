-- Also repair the column when replaying without the obsolete preview reset.
ALTER TABLE tenant ADD COLUMN IF NOT EXISTS lunch_override_until TIMESTAMPTZ;

-- Keep the mode staff currently see. Never revive an already expired preview.
UPDATE tenant
SET lunch_specials_enabled = CASE WHEN lunch_override_until <= CURRENT_TIMESTAMP
                                  THEN TRUE ELSE lunch_specials_enabled END,
    force_lunch = force_lunch AND lunch_override_until > CURRENT_TIMESTAMP,
    lunch_override_until = NULL
WHERE lunch_override_until IS NOT NULL AND lunch_specials_enabled IS NOT NULL;
