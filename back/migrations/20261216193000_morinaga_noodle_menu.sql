-- Inherit the station and tax override from the corresponding noodle category.
INSERT INTO product (tenant_id, name, category, price_cents, description, image_filename, kitchen_station_id, tax_id)
SELECT t.id, item.name, item.category, 1480, item.description, item.photo, ref.kitchen_station_id, ref.tax_id
FROM tenant t
CROSS JOIN (VALUES
    ('R9 Kitakata-Style Flat Noodle Rich Soy Sauce Ramen', 'Ramen',
     'Kitakata-style flat noodles in a rich soy sauce broth.', 'morinaga-noodles-kitakata.jpeg'),
    ('T4 Spicy Mapo Style Tsukemen', 'Dry Noodle Menu',
     'Rich, spicy dipping broth with fragrant sansho. Limited to 30 servings a day.', 'morinaga-noodles-mapo.jpeg')
) AS item(name, category, description, photo)
LEFT JOIN LATERAL (
    SELECT p.kitchen_station_id, p.tax_id FROM product p
    WHERE p.tenant_id = t.id AND p.category = item.category
    ORDER BY p.kitchen_station_id IS NULL, p.id LIMIT 1
) ref ON true
WHERE t.id = 3 AND lower(btrim(t.name)) = 'morinaga ramen izakaya' AND NOT t.is_demo
  AND NOT EXISTS (SELECT 1 FROM product p WHERE p.tenant_id = t.id AND p.name = item.name);

-- Only soup ramen has a size choice. Preserve existing question IDs and toppings.
INSERT INTO product_question (tenant_id, product_id, type, label, options, sort_order, required)
SELECT p.tenant_id, p.id, 'choice', 'Noodle size',
       '{"choices": ["Regular","Large","Extra Large"], "multi": false, "prices_cents": {"Regular": 0,"Large": 100,"Extra Large": 200}}',
       0, TRUE
FROM product p JOIN tenant t ON t.id = p.tenant_id
WHERE t.id = 3 AND lower(btrim(t.name)) = 'morinaga ramen izakaya' AND NOT t.is_demo
  AND p.category = 'Ramen'
  AND NOT EXISTS (
      SELECT 1 FROM product_question q
      WHERE q.product_id = p.id AND q.tenant_id = p.tenant_id
        AND q.type = 'choice'
        AND (lower(btrim(q.label)) = 'noodle size' OR q.options::jsonb->'choices' @> '["Regular","Large","Extra Large"]'::jsonb)
  );

INSERT INTO product_question (tenant_id, product_id, type, label, options, sort_order, required)
SELECT p.tenant_id, p.id, 'choice', 'Additional toppings',
       '{"choices": ["Boiled seasoned egg","Spring onion","Kimchi"], "multi": true, "prices_cents": {"Boiled seasoned egg": 200,"Spring onion": 100,"Kimchi": 200}}',
       1, FALSE
FROM product p JOIN tenant t ON t.id = p.tenant_id
WHERE t.id = 3 AND lower(btrim(t.name)) = 'morinaga ramen izakaya' AND NOT t.is_demo
  AND p.name = 'R9 Kitakata-Style Flat Noodle Rich Soy Sauce Ramen'
  AND NOT EXISTS (
      SELECT 1 FROM product_question q WHERE q.product_id = p.id AND q.tenant_id = p.tenant_id
        AND lower(btrim(q.label)) = 'additional toppings'
  );

-- Retire only the dry noodle selector, not other modifiers or saved order answers.
DELETE FROM product_question q USING product p, tenant t
WHERE t.id = 3 AND lower(btrim(t.name)) = 'morinaga ramen izakaya' AND NOT t.is_demo
  AND p.tenant_id = t.id AND p.category = 'Dry Noodle Menu'
  AND q.tenant_id = t.id AND q.product_id = p.id AND q.type = 'choice'
  AND (lower(btrim(q.label)) = 'noodle size' OR q.options::jsonb->'choices' = '["Regular","Large","Extra Large"]'::jsonb);
