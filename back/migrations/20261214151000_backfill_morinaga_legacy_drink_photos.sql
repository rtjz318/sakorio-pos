-- Morinaga's active drink cards can come directly from the legacy Products catalog.
WITH photos (id, item_name, filename) AS (
    VALUES
        (258, 'Calpis Sour', 'morinaga-drinks-calpis-sour.jpg'),
        (261, 'Coke High', 'morinaga-drinks-coke-high.jpg'),
        (262, 'Green Tea High', 'morinaga-drinks-green-tea-high.jpg'),
        (265, 'Lemon Sour', 'morinaga-drinks-lemon-sour.webp'),
        (267, 'Oolong High', 'morinaga-drinks-oolong-high.webp'),
        (296, 'Calpis', 'morinaga-drinks-calpis.jpg'),
        (297, 'Oolong Tea', 'morinaga-drinks-oolong-tea.webp'),
        (298, 'Bottled Water', 'morinaga-drinks-bottled-water.png'),
        (321, 'Green Tea', 'morinaga-drinks-green-tea.webp'),
        (322, 'Coca-Cola', 'morinaga-drinks-coca-cola.png'),
        (323, 'Coca-Cola Zero', 'morinaga-drinks-coca-cola-zero.png'),
        (324, 'Sprite', 'morinaga-drinks-sprite.jpg')
), matched_legacy AS (
    UPDATE product AS item
    SET image_filename = photos.filename
    FROM photos, tenant
    WHERE item.tenant_id = tenant.id AND tenant.id = 3
      AND lower(btrim(tenant.name)) = 'morinaga ramen izakaya' AND NOT tenant.is_demo
      AND item.id = photos.id AND item.name = photos.item_name
      AND item.category = 'Drinks' AND item.subcategory IN ('Soft Drinks', 'Shochu Cocktail')
      AND COALESCE(btrim(item.image_filename), '') = ''
    RETURNING item.id, item.tenant_id, item.name, item.image_filename
)
UPDATE tenantproduct AS linked
SET image_filename = matched_legacy.image_filename
FROM matched_legacy
WHERE linked.product_id = matched_legacy.id AND linked.tenant_id = matched_legacy.tenant_id
  AND linked.name = matched_legacy.name AND linked.is_active
  AND COALESCE(btrim(linked.image_filename), '') = ''
  AND NOT EXISTS (
      SELECT 1 FROM providerproduct AS provider WHERE provider.id = linked.provider_product_id
        AND COALESCE(btrim(provider.image_filename), '') <> ''
  );
