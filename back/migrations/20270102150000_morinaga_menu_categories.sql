-- Preserve dish IDs, modifiers, photos, availability and existing order references.
DO $$
DECLARE
    food_station integer;
    portion record;
    existing_id integer;
BEGIN
    PERFORM 1 FROM tenant WHERE id = 3 AND NOT is_demo
        AND lower(btrim(name)) = 'morinaga ramen izakaya' FOR UPDATE;
    IF NOT FOUND THEN RETURN; END IF;

    UPDATE product SET category = 'Tsukumen & Mazesoba'
    WHERE tenant_id = 3 AND lower(btrim(category)) IN ('dry noodle menu', 'dry noodle', 'dry ramen');
    UPDATE product SET category = 'Quick Bites'
    WHERE tenant_id = 3 AND lower(btrim(category)) = 'ready quick bites';

    SELECT id INTO food_station FROM kitchen_station
    WHERE tenant_id = 3 AND name = 'P1 Epson - Other Food & Drinks' ORDER BY id LIMIT 1;
    FOR portion IN SELECT * FROM (VALUES ('Rice', 300), ('Half Rice', 150)) AS portions(name, cents)
    LOOP
        -- The December menu hid plain Rice. Restore it once, without reviving
        -- unrelated fried rice or overriding subsequent staff edits on a replay.
        SELECT id INTO existing_id FROM product
        WHERE tenant_id = 3 AND lower(btrim(name)) = lower(portion.name)
        ORDER BY (category = 'Rice Category') DESC NULLS LAST, id LIMIT 1;
        IF existing_id IS NULL THEN
            INSERT INTO product (tenant_id, name, category, price_cents, kitchen_station_id)
            VALUES (3, portion.name, 'Rice Category', portion.cents, food_station);
        ELSE
            UPDATE product SET category = 'Rice Category', name = portion.name, subcategory = NULL,
                price_cents = portion.cents, available_from = NULL, available_until = NULL,
                kitchen_station_id = coalesce(food_station, kitchen_station_id)
            WHERE tenant_id = 3 AND id = existing_id AND category IS DISTINCT FROM 'Rice Category';
        END IF;
    END LOOP;
END $$;
