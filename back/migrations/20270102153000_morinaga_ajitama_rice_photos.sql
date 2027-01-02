-- A separate order line lets customers choose extra eggs independently of bowl toppings.
DO $$
BEGIN
    PERFORM 1 FROM tenant WHERE id = 3 AND NOT is_demo
        AND lower(btrim(name)) = 'morinaga ramen izakaya' FOR UPDATE;
    IF NOT FOUND THEN RETURN; END IF;

    INSERT INTO product (tenant_id, name, category, price_cents, kitchen_station_id, image_filename)
    SELECT 3, 'Ajitama Egg', 'Tsukumen & Mazesoba', 200,
        (SELECT id FROM kitchen_station WHERE tenant_id = 3
         AND name = 'P2 Xprinter - Ramen & Dry Ramen' ORDER BY id LIMIT 1),
        (SELECT image_filename FROM product WHERE tenant_id = 3
         AND name = 'A11 Boiled Seasoned Egg' AND category = 'Quick Bites' ORDER BY id LIMIT 1)
    WHERE NOT EXISTS (SELECT 1 FROM product WHERE tenant_id = 3 AND lower(btrim(name)) = 'ajitama egg');

    UPDATE product AS rice SET image_filename = half.image_filename
    FROM product AS half
    WHERE rice.tenant_id = 3 AND half.tenant_id = rice.tenant_id
      AND rice.category = 'Rice Category' AND half.category = rice.category
      AND rice.name = 'Rice' AND half.name = 'Half Rice'
      AND nullif(rice.image_filename, '') IS NULL AND nullif(half.image_filename, '') IS NOT NULL;
END $$;
