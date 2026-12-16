-- Existing ON stays scheduled, OFF stays dinner and NULL stays unenrolled.
ALTER TABLE tenant ADD COLUMN IF NOT EXISTS force_lunch boolean NOT NULL DEFAULT FALSE;
