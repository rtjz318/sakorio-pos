-- Null or any earlier service date means off; no nightly reset job is needed.
ALTER TABLE tenant ADD COLUMN IF NOT EXISTS lunch_stir_fry_day DATE;
