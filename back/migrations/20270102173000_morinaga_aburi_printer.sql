-- Align the two catalogue entries with the kitchen print route. Leave existing tickets alone.
UPDATE product AS p
SET kitchen_station_id = xp.id
FROM tenant AS t
JOIN (
    SELECT tenant_id, min(id) AS id
    FROM kitchen_station
    WHERE name = 'P2 Xprinter - Ramen & Dry Ramen'
    GROUP BY tenant_id HAVING count(*) = 1
) AS xp ON xp.tenant_id = t.id
WHERE t.id = 3 AND NOT t.is_demo AND lower(btrim(t.name)) = 'morinaga ramen izakaya'
  AND p.tenant_id = t.id
  AND lower(btrim(p.name)) IN ('aburi chashu (seared)', 'a16 aburi (seared) chashu (5 slices)')
  AND p.kitchen_station_id IS DISTINCT FROM xp.id;
