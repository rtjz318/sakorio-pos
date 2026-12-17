-- Keep the original can's product ID, uploaded image and order history.
DO $$
DECLARE
    tea product%ROWTYPE;
    xp integer;
    epson integer;
BEGIN
    PERFORM 1 FROM tenant WHERE id = 3 AND NOT is_demo
        AND lower(btrim(name)) = 'morinaga ramen izakaya' FOR UPDATE;
    IF NOT FOUND THEN RETURN; END IF;

    SELECT p.* INTO tea FROM product p
    WHERE p.tenant_id = 3 AND p.category = 'Drinks' AND p.subcategory = 'Soft Drinks'
      AND (lower(btrim(p.name)) IN ('ayataka green tea', 'ayataka')
           OR (p.id = 321 AND p.name = 'Green Tea'))
    ORDER BY p.id = 321 DESC, p.id LIMIT 1;
    IF FOUND THEN
        UPDATE product SET name = 'Ayataka Green Tea'
            WHERE tenant_id = 3 AND id = tea.id AND name = 'Green Tea';
        UPDATE tenantproduct SET name = 'Ayataka Green Tea'
            WHERE tenant_id = 3 AND product_id = tea.id AND name = 'Green Tea';
        DELETE FROM product_question
        WHERE tenant_id = 3 AND product_id = tea.id AND type = 'choice'
          AND (lower(btrim(label)) = 'temperature'
               OR coalesce(options::jsonb->'choices', options::jsonb) IN
                  ('["Hot","Cold"]'::jsonb, '["Cold","Hot"]'::jsonb));

        INSERT INTO product (tenant_id, name, category, subcategory, price_cents, kitchen_station_id, tax_id)
        SELECT 3, 'Genmaicha (Hot)', 'Drinks', 'Soft Drinks', tea.price_cents, tea.kitchen_station_id, tea.tax_id
        WHERE NOT EXISTS (SELECT 1 FROM product WHERE tenant_id = 3 AND lower(btrim(name)) = 'genmaicha (hot)')
          AND NOT EXISTS (SELECT 1 FROM tenantproduct WHERE tenant_id = 3 AND is_active
                          AND lower(btrim(name)) = 'genmaicha (hot)');
    END IF;

    INSERT INTO product_question (tenant_id, product_id, type, label, options, sort_order, required)
    SELECT 3, p.id, 'choice', 'Noodle size',
           '{"choices": ["Regular","Large","Extra Large"],"multi": false,"prices_cents": {"Regular": 0,"Large": 100,"Extra Large": 200}}',
           0, true
    FROM product p WHERE p.tenant_id = 3 AND lower(btrim(p.category)) IN ('dry noodle menu','dry ramen')
      AND NOT EXISTS (SELECT 1 FROM product_question q
          WHERE q.tenant_id = 3 AND q.product_id = p.id AND q.type = 'choice'
            AND (lower(btrim(q.label)) = 'noodle size' OR coalesce(q.options::jsonb->'choices', q.options::jsonb)
                 = '["Regular","Large","Extra Large"]'::jsonb));

    -- Keep tablet tokens and the physical station bindings intact.
    SELECT min(id) INTO xp FROM kitchen_station WHERE tenant_id = 3
        AND name = 'P2 Xprinter - Ramen & Dry Ramen' HAVING count(*) = 1;
    SELECT min(id) INTO epson FROM kitchen_station WHERE tenant_id = 3
        AND name = 'P1 Epson - Other Food & Drinks' HAVING count(*) = 1;
    IF xp IS NOT NULL AND epson IS NOT NULL THEN
        UPDATE printer_agent SET receives_customer_receipts = (kitchen_station_id = xp)
        WHERE tenant_id = 3 AND active AND kitchen_station_id IN (xp, epson);
    END IF;
END $$;
