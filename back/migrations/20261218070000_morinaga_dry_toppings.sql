-- Reuse the house ramen choices and surcharges; leave sizes and past answers intact.
INSERT INTO product_question (tenant_id, product_id, type, label, options, sort_order, required)
SELECT p.tenant_id, p.id, 'choice', 'Additional toppings', topping.options, 1, false
FROM product p
JOIN tenant t ON t.id = p.tenant_id
CROSS JOIN LATERAL (
    SELECT q.options FROM product_question q
    JOIN product r ON r.id = q.product_id AND r.tenant_id = q.tenant_id
    WHERE r.tenant_id = t.id AND lower(btrim(r.category)) = 'ramen'
      AND q.type = 'choice' AND lower(btrim(q.label)) = 'additional toppings'
      AND q.options::jsonb->>'multi' = 'true'
    ORDER BY (r.name = 'R1 Tonkotsu Ramen') DESC, q.id LIMIT 1
) topping
WHERE t.id = 3 AND NOT t.is_demo AND lower(btrim(t.name)) = 'morinaga ramen izakaya'
  AND lower(btrim(p.category)) IN ('dry noodle menu', 'dry ramen')
  AND NOT EXISTS (
      SELECT 1 FROM product_question q WHERE q.tenant_id = t.id AND q.product_id = p.id
        AND lower(btrim(q.label)) = 'additional toppings'
  );
