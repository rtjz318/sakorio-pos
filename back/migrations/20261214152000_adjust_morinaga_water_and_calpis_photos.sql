-- Change only the two menu photos from the original Morinaga backfill.
WITH photos (id, item_name, previous_filename, replacement) AS (
    VALUES
        (296, 'Calpis', 'morinaga-drinks-calpis.jpg', NULL::varchar),
        (298, 'Bottled Water', 'morinaga-drinks-bottled-water.png', 'morinaga-drinks-water-in-glass.jpg')
), morinaga AS (
    SELECT id FROM tenant
    WHERE id = 3 AND lower(btrim(name)) = 'morinaga ramen izakaya' AND NOT is_demo
), updated_products AS (
    UPDATE product AS item
    SET image_filename = photos.replacement
    FROM photos, morinaga
    WHERE item.tenant_id = morinaga.id AND item.id = photos.id AND item.name = photos.item_name
      AND item.category = 'Drinks' AND item.subcategory = 'Soft Drinks'
      AND item.image_filename = photos.previous_filename
)
UPDATE tenantproduct AS item
SET image_filename = photos.replacement
FROM photos, morinaga
WHERE item.tenant_id = morinaga.id AND (item.id = photos.id OR item.product_id = photos.id)
  AND item.name = photos.item_name AND item.image_filename = photos.previous_filename;
