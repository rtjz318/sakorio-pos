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
), matched AS (
    UPDATE tenantproduct AS item
    SET image_filename = photos.filename
    FROM photos, tenant, productcatalog AS catalog
    WHERE item.tenant_id = tenant.id AND tenant.id = 3
      AND lower(btrim(tenant.name)) = 'morinaga ramen izakaya' AND NOT tenant.is_demo
      AND item.id = photos.id AND item.name = photos.item_name AND item.is_active
      AND item.catalog_id = catalog.id AND catalog.category = 'Drinks'
      AND catalog.subcategory IN ('Soft Drinks', 'Shochu Cocktail')
      AND item.provider_product_id IS NULL
      AND COALESCE(btrim(item.image_filename), '') = ''
    RETURNING item.product_id, item.tenant_id, item.image_filename
)
UPDATE product AS legacy
SET image_filename = matched.image_filename
FROM matched
WHERE legacy.id = matched.product_id AND legacy.tenant_id = matched.tenant_id
  AND COALESCE(btrim(legacy.image_filename), '') = '';
