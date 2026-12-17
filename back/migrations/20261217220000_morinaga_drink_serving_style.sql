-- Use product questions shared by the QR menu, staff POS and printed tickets.
DO $$
DECLARE
    drink_id integer;
    styles jsonb := '{"choices": ["On The Rock", "Soda", "Water"], "multi": false}';
BEGIN
    PERFORM 1 FROM tenant WHERE id = 3 AND NOT is_demo
        AND lower(btrim(name)) = 'morinaga ramen izakaya' FOR UPDATE;
    IF NOT FOUND THEN RETURN; END IF;

    FOR drink_id IN
        SELECT id FROM product
        WHERE tenant_id = 3 AND lower(btrim(category)) = 'drinks'
          AND lower(btrim(subcategory)) IN (
              'sake', 'wine', 'wines', 'plum wine', 'fruit liquor & wine',
              'red wine', 'white wine', 'whisky', 'whiskey', 'shochu'
          )
    LOOP
        -- Peach and Yuzu already have a serving style. "Serving" is also used
        -- for priced Glass/Bottle portions, so never match that label alone.
        UPDATE product_question
        SET label = 'Serving style', options = styles, required = true
        WHERE tenant_id = 3 AND product_id = drink_id AND type = 'choice'
          AND (lower(btrim(label)) = 'serving style'
               OR coalesce(options::jsonb->'choices', options::jsonb)
                  IN ('["On the Rocks","With Soda"]'::jsonb, '["With Soda","On the Rocks"]'::jsonb));

        IF NOT FOUND THEN
            INSERT INTO product_question (tenant_id, product_id, type, label, options, sort_order, required)
            SELECT 3, drink_id, 'choice', 'Serving style', styles, coalesce(max(sort_order) + 1, 0), true
            FROM product_question WHERE tenant_id = 3 AND product_id = drink_id;
        END IF;
    END LOOP;
END $$;
