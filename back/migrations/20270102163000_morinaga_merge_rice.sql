-- Keep each product, its availability, prices and kitchen routing intact.
UPDATE product AS p
SET category = 'Rice'
FROM tenant AS t
WHERE t.id = 3 AND NOT t.is_demo AND lower(btrim(t.name)) = 'morinaga ramen izakaya'
  AND p.tenant_id = t.id
  AND lower(btrim(p.category)) IN ('rice category', 'noodle & rice menu', 'noodle and rice menu');
