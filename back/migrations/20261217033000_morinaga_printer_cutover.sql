-- One-time cutover from the two staged Morinaga routes. Keep old tickets for
-- review rather than replaying them when the restaurant tablet first connects.
ALTER TABLE print_job ADD COLUMN IF NOT EXISTS held_for_review BOOLEAN NOT NULL DEFAULT false;

DO $$
DECLARE
    epson integer;
    xp integer;
BEGIN
    PERFORM 1 FROM tenant WHERE id = 3 AND NOT is_demo
        AND lower(btrim(name)) = 'morinaga ramen izakaya' FOR UPDATE;
    IF NOT FOUND THEN RETURN; END IF;
    -- Never repeat the cutover on a migration repair or a second startup.
    IF EXISTS (SELECT 1 FROM kitchen_station WHERE tenant_id = 3 AND name IN
        ('P1 Epson - Other Food & Drinks', 'P2 Xprinter - Ramen & Dry Ramen')) THEN RETURN; END IF;
    SELECT min(id) INTO epson FROM kitchen_station WHERE tenant_id = 3
        AND translate(lower(btrim(name)), '—–', '--') = 'other food & drinks - printer 2'
        HAVING count(*) = 1;
    SELECT min(id) INTO xp FROM kitchen_station WHERE tenant_id = 3
        AND translate(lower(btrim(name)), '—–', '--') = 'ramen - printer 1'
        HAVING count(*) = 1;
    IF epson IS NULL OR xp IS NULL OR EXISTS (
        SELECT 1 FROM print_job WHERE tenant_id = 3 AND status = 'leased'
        AND lease_expires_at > now()
    ) THEN
        RAISE NOTICE 'Morinaga printer cutover deferred: check staged stations or in-flight jobs';
        RETURN;
    END IF;

    UPDATE kitchen_station SET name = 'P1 Epson - Other Food & Drinks', sort_order = 1,
        display_route = 'kitchen' WHERE id = epson AND tenant_id = 3;
    UPDATE kitchen_station SET name = 'P2 Xprinter - Ramen & Dry Ramen', sort_order = 2,
        display_route = 'kitchen' WHERE id = xp AND tenant_id = 3;
    UPDATE product SET kitchen_station_id = CASE WHEN lower(btrim(category)) IN
        ('ramen', 'dry noodle menu', 'dry ramen') THEN xp ELSE epson END
        WHERE tenant_id = 3 AND (available_until IS NULL OR
            available_until >= (now() AT TIME ZONE 'Asia/Singapore')::date);
    UPDATE tenant SET print_restaurant_receipt_copy = true WHERE id = 3;
    -- The staged devices include a ramen test agent with bill access. Retire
    -- old test and staged profiles, never delete the audit trail or sales.
    UPDATE printer_agent SET active = false WHERE tenant_id = 3 AND active
        AND (kitchen_station_id IN (epson, xp) OR kitchen_station_id IS NULL
             OR lower(btrim(name)) IN ('test printer', 'test printing', 'ramen printer test', 'printer 2', 'ramen printing'));
    UPDATE print_job SET held_for_review = true WHERE tenant_id = 3
        AND status IN ('pending','failed','leased')
        AND created_at < LEAST(transaction_timestamp(), TIMESTAMPTZ '2026-12-17 03:10:00+08');
END $$;
