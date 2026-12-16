from pathlib import Path

from sqlalchemy import text
from sqlmodel import select

from app import models
from app.main import _sign_public_table_qr_access
from pg_client_mixin import PgClientTestCase


SQL = (Path(__file__).resolve().parents[1] / "migrations" /
       "20261216193000_morinaga_noodle_menu.sql").read_text(encoding="utf-8")


class TestMorinagaNoodles(PgClientTestCase):
    def test_noodle_menu_is_repeatable_and_scoped(self):
        if self.session.get(models.Tenant, 3):
            self.skipTest("Local fixtures already occupy the launch ID")
        self.session.add(models.Tenant(id=3, name="Morinaga Ramen Izakaya", is_demo=False,
                                       lunch_specials_enabled=True))
        self.session.flush()
        station = models.KitchenStation(tenant_id=3, name="Ramen")
        token = "morinaga-noodle-qa"
        self.session.add_all([station, models.Table(tenant_id=3, name="Noodle QA", token=token, is_active=True)])
        self.session.flush()
        dry = models.Product(tenant_id=3, category="Dry Noodle Menu", name="T1 Tsukemen",
                             price_cents=1380, kitchen_station_id=station.id)
        self.session.add_all([dry, models.Product(tenant_id=3, name="R1 Tonkotsu Ramen", category="Ramen",
                                                  price_cents=1280, kitchen_station_id=station.id)])
        self.session.flush()
        for label in ("Noodle size", "Seasoning"):
            self.session.add(models.ProductQuestion(tenant_id=3, product_id=dry.id,
                type=models.ProductQuestionType.choice, label=label, options=["Regular", "Large"]))
        self.session.commit()
        for _ in range(2):
            for statement in SQL.split(";"):
                if statement.strip():
                    self.session.execute(text(statement))
        self.session.commit()

        public = self.client.get("/public/tenants/3/menu").json()
        items = {p["name"].split()[0]: p for c in public["categories"] for p in c["products"]}
        qr = self.client.get(f"/menu/{token}", params={"qr_access": _sign_public_table_qr_access(token)})
        assert qr.status_code == 200, qr.text
        assert len(qr.json()["products"]) == 4
        products = {p["name"].split()[0]: p for p in qr.json()["products"]}
        assert [q["label"] for q in products["T1"]["questions"]] == ["Seasoning"]
        assert not products["T4"].get("questions")
        assert [q["label"] for q in products["R9"]["questions"]] == ["Noodle size", "Additional toppings"]
        assert products["R9"]["questions"][0]["scheduled_size"]
        for code in ("R9", "T4"):
            assert items[code]["price_cents"] == products[code]["price_cents"] == 1480
            photo = self.client.get(items[code]["image_url"])
            assert photo.status_code == 200 and photo.headers["content-type"] == "image/jpeg"
            assert self.client.get(items[code]["image_url"].replace("/3/", "/4/")).status_code == 404
            row = self.session.exec(select(models.Product).where(
                models.Product.tenant_id == 3, models.Product.name == products[code]["name"])).one()
            assert row.kitchen_station_id == station.id
