-- Each POS product has one category. Keep the original dry-noodle entry intact.
DO $$
BEGIN
    PERFORM 1 FROM tenant WHERE id = 3 AND NOT is_demo
        AND lower(btrim(name)) = 'morinaga ramen izakaya' FOR UPDATE;
    IF NOT FOUND THEN RETURN; END IF;

    INSERT INTO product (tenant_id, name, category, price_cents, kitchen_station_id, image_filename, tax_id)
    SELECT 3, 'Ajitama Egg', 'Ramen', 200, p.kitchen_station_id, p.image_filename, p.tax_id
    FROM product p
    WHERE p.tenant_id = 3 AND p.category = 'Tsukumen & Mazesoba' AND p.name = 'Ajitama Egg'
      AND NOT EXISTS (
          SELECT 1 FROM product WHERE tenant_id = 3 AND category = 'Ramen'
            AND lower(btrim(name)) = 'ajitama egg'
      )
    ORDER BY p.id LIMIT 1;

    -- Full migration replays add a bowl-size question to every Ramen product.
    DELETE FROM product_question q USING product p
    WHERE p.tenant_id = 3 AND q.tenant_id = p.tenant_id AND q.product_id = p.id
      AND p.category = 'Ramen' AND p.name = 'Ajitama Egg'
      AND q.type = 'choice' AND q.label = 'Noodle size';
END $$;
