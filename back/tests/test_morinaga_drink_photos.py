"""Morinaga photo backfill only fills approved blank slots and can serve each image."""

from io import BytesIO
from pathlib import Path
import re

from PIL import Image
from sqlalchemy import text

from pg_client_mixin import PgClientTestCase
from app import models


SQL = (Path(__file__).resolve().parents[1] / "migrations" / "20261214150000_add_morinaga_drink_photos.sql").read_text(encoding="utf-8")
LEGACY_SQL = (Path(__file__).resolve().parents[1] / "migrations" / "20261214151000_backfill_morinaga_legacy_drink_photos.sql").read_text(encoding="utf-8")
ADJUST_SQL = (Path(__file__).resolve().parents[1] / "migrations" / "20261214152000_adjust_morinaga_water_and_calpis_photos.sql").read_text(encoding="utf-8")


class TestMorinagaDrinkPhotos(PgClientTestCase):
    def test_migration_fills_only_morinaga_missing_photo_and_does_not_change_price(self):
        if self.session.get(models.Tenant, 3) or self.session.get(models.TenantProduct, 322) or self.session.get(models.TenantProduct, 323):
            self.skipTest("Local fixtures already occupy the exact launch IDs")
        tenant = models.Tenant(id=3, name="Morinaga Ramen Izakaya", is_demo=False)
        other = models.Tenant(name="Drink photo QA other tenant", is_demo=False)
        catalog = models.ProductCatalog(name="QA drinks shell", category="Drinks", subcategory="Soft Drinks")
        self.session.add_all([tenant, other, catalog])
        self.session.flush()
        linked = models.Product(tenant_id=3, name="Coca-Cola", price_cents=280)
        self.session.add(linked)
        self.session.flush()
        self.session.add_all([
            models.TenantProduct(id=322, tenant_id=3, catalog_id=catalog.id, name="Coca-Cola", price_cents=280, product_id=linked.id),
            models.TenantProduct(id=323, tenant_id=3, catalog_id=catalog.id, name="Coca-Cola Zero", price_cents=280, image_filename="existing.jpg"),
            models.TenantProduct(tenant_id=other.id, catalog_id=catalog.id, name="Coca-Cola", price_cents=999),
        ])
        self.session.commit()
        for _ in range(2):
            self.session.execute(text(SQL))
        self.session.commit()
        item = self.session.get(models.TenantProduct, 322)
        self.assertEqual(item.image_filename, "morinaga-drinks-coca-cola.png")
        self.assertEqual(item.price_cents, 280)
        self.assertEqual(self.session.get(models.Product, linked.id).image_filename, item.image_filename)
        self.assertEqual(self.session.get(models.TenantProduct, 323).image_filename, "existing.jpg")
        result = self.client.get("/public/tenants/3/menu")
        self.assertEqual(result.status_code, 200, result.text)
        products = {p["name"]: p for section in result.json()["categories"] for p in section["products"]}
        self.assertEqual(products["Coca-Cola"]["image_url"], "/uploads/3/products/morinaga-drinks-coca-cola.png")
        other_menu = self.client.get(f"/public/tenants/{other.id}/menu").json()
        self.assertIsNone(other_menu["categories"][0]["products"][0]["image_url"])

    def test_direct_product_has_photo_on_both_public_and_qr_menus(self):
        if self.session.get(models.Tenant, 3) or self.session.get(models.Product, 321):
            self.skipTest("Local fixtures already occupy the exact launch IDs")
        self.session.add(models.Tenant(id=3, name="Morinaga Ramen Izakaya", is_demo=False))
        self.session.flush()
        self.session.add(models.Product(id=321, tenant_id=3, name="Green Tea", price_cents=280,
            category="Drinks", subcategory="Soft Drinks"))
        self.session.add(models.Table(tenant_id=3, name="Photo QA", token="morinaga-drink-photo-qa", is_active=True))
        self.session.commit()
        self.session.execute(text(LEGACY_SQL))
        self.session.commit()
        public = self.client.get("/public/tenants/3/menu")
        self.assertEqual(public.json()["categories"][0]["products"][0]["image_url"], "/uploads/3/products/morinaga-drinks-green-tea.webp")
        from app.main import _sign_public_table_qr_access
        qr = self.client.get("/menu/morinaga-drink-photo-qa", params={"qr_access": _sign_public_table_qr_access("morinaga-drink-photo-qa")})
        self.assertEqual(qr.status_code, 200, qr.text)
        self.assertEqual(qr.json()["products"][0]["image_filename"], "morinaga-drinks-green-tea.webp")

    def test_photo_adjustment_preserves_menu_items_and_custom_uploads(self):
        products = [
            (296, "Calpis", 380, "morinaga-drinks-calpis.jpg"),
            (298, "Bottled Water", 280, "morinaga-drinks-bottled-water.png"),
            (258, "Calpis Sour", 1100, "morinaga-drinks-calpis-sour.jpg"),
        ]
        if self.session.get(models.Tenant, 3) or any(self.session.get(models.Product, row[0]) for row in products):
            self.skipTest("Local fixtures already occupy the exact launch IDs")
        self.session.add(models.Tenant(id=3, name="Morinaga Ramen Izakaya", is_demo=False))
        catalog = models.ProductCatalog(name="Drink photo adjustment QA", category="Drinks", subcategory="Soft Drinks")
        self.session.add(catalog)
        self.session.flush()
        for product_id, name, cents, filename in products:
            self.session.add(models.Product(id=product_id, tenant_id=3, name=name, price_cents=cents,
                category="Drinks", subcategory="Shochu Cocktail" if product_id == 258 else "Soft Drinks",
                image_filename=filename))
        self.session.flush()
        linked_calpis = models.TenantProduct(tenant_id=3, catalog_id=catalog.id, product_id=296,
            name="Calpis", price_cents=380, image_filename="morinaga-drinks-calpis.jpg")
        linked_water = models.TenantProduct(tenant_id=3, catalog_id=catalog.id, product_id=298,
            name="Bottled Water", price_cents=280, image_filename="custom.jpg")
        self.session.add_all([linked_calpis, linked_water])
        self.session.commit()
        for _ in range(2):
            self.session.execute(text(ADJUST_SQL))
        self.session.commit()
        for product_id, name, cents, _ in products:
            item = self.session.get(models.Product, product_id)
            self.assertEqual((item.name, item.price_cents), (name, cents))
        self.assertIsNone(self.session.get(models.Product, 296).image_filename)
        self.assertIsNone(linked_calpis.image_filename)
        self.assertEqual(self.session.get(models.Product, 298).image_filename, "morinaga-drinks-water-in-glass.jpg")
        self.assertEqual(linked_water.image_filename, "custom.jpg")
        self.assertEqual(self.session.get(models.Product, 258).image_filename, "morinaga-drinks-calpis-sour.jpg")

    def test_every_bundled_photo_serves_and_decodes(self):
        filenames = sorted(set(re.findall(r"'((?:morinaga-drinks-)[a-z.-]+)'", SQL + ADJUST_SQL)))
        self.assertEqual(len(filenames), 13)
        for filename in filenames:
            with self.subTest(filename=filename):
                image = self.client.get(f"/uploads/3/products/{filename}")
                self.assertEqual(image.status_code, 200)
                self.assertTrue(image.headers["content-type"].startswith("image/"))
                with Image.open(BytesIO(image.content)) as decoded:
                    decoded.load()
                    self.assertGreater(min(decoded.size), 100)
                self.assertEqual(self.client.get(f"/uploads/999999/products/{filename}").status_code, 404)
