from datetime import date
from pathlib import Path

from sqlalchemy import text
from sqlmodel import select

from app import models
from app.main import _sign_public_table_qr_access
from app.migrate import MigrationRunner
from app.printing_service import EPSON_STATION, XPRINTER_STATION
from pg_client_mixin import PgClientTestCase


SQL = (Path(__file__).resolve().parents[1] / "migrations" /
       "20261216193000_morinaga_noodle_menu.sql").read_text(encoding="utf-8")


class TestMorinagaNoodles(PgClientTestCase):
    def test_menu_categories_restore_rice_without_duplicating_or_changing_other_food(self):
        if self.session.get(models.Tenant, 3):
            self.skipTest("Local fixtures already occupy the launch ID")
        tenant = models.Tenant(id=3, name="Morinaga Ramen Izakaya", is_demo=False,
                               lunch_specials_enabled=True, force_lunch=True)
        self.session.add(tenant)
        self.session.flush()
        epson = models.KitchenStation(tenant_id=3, name=EPSON_STATION)
        table = models.Table(tenant_id=3, name="Rice QA", is_active=True)
        rice = models.Product(tenant_id=3, category="Noodle & Rice Menu", name="Rice",
                              price_cents=200, available_until=date(2025, 1, 1))
        fried = models.Product(tenant_id=3, category="Noodle & Rice Menu", name="Shrimp Fried Rice", price_cents=1380)
        bites = [models.Product(tenant_id=3, category="Ready Quick Bites" if i <= 8 else "Quick Bites",
                                name=f"A{i} Dish", price_cents=400 + i) for i in range(1, 17)]
        self.session.add_all([epson, table, rice, fried, *bites])
        self.session.commit()
        path = Path(__file__).resolve().parents[1] / "migrations"
        sql = (path / "20270102150000_morinaga_menu_categories.sql").read_text(encoding="utf-8")
        for _ in range(2):
            for statement in MigrationRunner(path)._split_sql_statements(sql):
                self.session.execute(text(statement))
            self.session.commit()
        assert rice.kitchen_station_id == epson.id and rice.available_until is None
        assert fried.category == "Noodle & Rice Menu" and fried.price_cents == 1380
        params = {"qr_access": _sign_public_table_qr_access(table.token)}
        url = f"/menu/{table.token}"
        for lunch in (True, False):
            tenant.lunch_specials_enabled = tenant.force_lunch = lunch
            self.session.commit()
            public = self.client.get("/public/tenants/3/menu").json()["categories"]
            sections = {c["name"]: c["products"] for c in public}
            assert "Ready Quick Bites" not in sections
            assert {p["id"] for p in sections.get("Quick Bites", [])} == (set() if lunch else {p.id for p in bites})
            rows = self.client.get(url, params=params).json()["products"]
            portions = [p for p in rows if p["category"] == "Rice Category"]
            for items in (sections["Rice Category"], portions):
                assert sorted((p["name"], p["price_cents"]) for p in items) == [("Half Rice", 150), ("Rice", 300)]
            assert rice.id in {p["id"] for p in portions}
            result = self.client.post(url + "/order", json={**params, "items": [
                {"product_id": p["id"], "quantity": 1} for p in portions
            ]})
            assert result.status_code == 200, result.text
            prices = self.session.exec(select(models.OrderItem.price_cents).where(
                models.OrderItem.order_id == result.json()["order_id"])).all()
            assert sorted(prices) == [150, 300]

    def test_tea_dry_sizes_and_existing_pair(self):
        if self.session.get(models.Tenant, 3):
            self.skipTest("Local fixtures already occupy the launch ID")
        tenant = models.Tenant(id=3, name="Morinaga Ramen Izakaya", is_demo=False,
                               lunch_specials_enabled=True, force_lunch=True)
        self.session.add(tenant)
        self.session.flush()
        epson, xp = [models.KitchenStation(tenant_id=3, name=n) for n in (EPSON_STATION, XPRINTER_STATION)]
        table = models.Table(tenant_id=3, name="Tea QA", is_active=True)
        self.session.add_all([table, epson, xp])
        self.session.flush()
        pair = [models.PrinterAgent(tenant_id=3, kitchen_station_id=st.id, name=st.name,
                    token_hash=str(st.id), receives_customer_receipts=st == epson) for st in (epson, xp)]
        tea = models.Product(tenant_id=3, name="Ayataka Green Tea", category="Drinks",
                             subcategory="Soft Drinks", price_cents=280, kitchen_station_id=epson.id)
        dry = models.Product(tenant_id=3, name="M1 Mazesoba Dry Noodles", category="Dry Noodle Menu",
                             price_cents=1280, kitchen_station_id=xp.id)
        self.session.add_all([*pair, tea, dry])
        self.session.flush()
        self.session.add(models.ProductQuestion(tenant_id=3, product_id=tea.id, label="Temperature",
            type=models.ProductQuestionType.choice, options={"choices": ["Hot", "Cold"]}, required=True))
        self.session.commit()
        path = Path(__file__).resolve().parents[1] / "migrations"
        update = (path / "20261217205000_morinaga_tea_sizes_and_paid_copies.sql").read_text(encoding="utf-8")
        for _ in range(2):
            for statement in MigrationRunner(path)._split_sql_statements(update):
                self.session.execute(text(statement))
            self.session.commit()
        assert [a.receives_customer_receipts for a in pair] == [False, True]
        assert all(a.active and a.token_hash == str(a.kitchen_station_id) for a in pair)
        menu = f"/menu/{table.token}"
        qr = _sign_public_table_qr_access(table.token)
        for lunch in (True, False):
            tenant.lunch_specials_enabled = tenant.force_lunch = lunch
            self.session.commit()
            rows = self.client.get(menu, params={"qr_access": qr}).json()["products"]
            assert len(rows) == 3
            items = {p["name"]: p for p in rows}
            for name in (tea.name, "Genmaicha (Hot)"):
                assert not items[name].get("questions")
                assert items[name]["price_cents"] == (200 if lunch else 280)
            size, = items[dry.name]["questions"]
            assert size["scheduled_size"] and size["required"]
            assert size["options"]["choices"] == (["Regular", "Free Upsize"] if lunch
                                                   else ["Regular", "Large", "Extra Large"])
            result = self.client.post(menu + "/order", json={"qr_access": qr, "items": [
                {"product_id": dry.id, "quantity": 1,
                 "customization_answers": {str(size["id"]): "Free Upsize" if lunch else "Extra Large"}},
            ]})
            assert result.status_code == 200, result.text
        prices = self.session.exec(select(models.OrderItem.price_cents).where(
            models.OrderItem.product_id == dry.id)).all()
        assert sorted(prices) == [1280, 1480]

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
        path = Path(__file__).resolve().parents[1] / "migrations"
        for filename in ("20261217205000_morinaga_tea_sizes_and_paid_copies.sql",
                         "20261218070000_morinaga_dry_toppings.sql",
                         "20261218070000_morinaga_dry_toppings.sql",
                         "20270102150000_morinaga_menu_categories.sql"):
            for statement in MigrationRunner(path)._split_sql_statements((path / filename).read_text(encoding="utf-8")):
                self.session.execute(text(statement))
            self.session.commit()
        for lunch in (True, False):
            tenant = self.session.get(models.Tenant, 3)
            tenant.lunch_specials_enabled = tenant.force_lunch = lunch
            self.session.commit()
            params = {"qr_access": _sign_public_table_qr_access(token)}
            rows = self.client.get(f"/menu/{token}", params=params).json()["products"]
            current = {p["name"].split()[0]: p for p in rows}
            assert any(q["label"] == "Seasoning" for q in current["T1"]["questions"])
            for code in ("T1", "T4"):
                assert current[code]["category"] == "Tsukumen & Mazesoba"
                extras, = [q for q in current[code]["questions"] if q["label"] == "Additional toppings"]
                assert not extras["required"] and extras["options"] == products["R9"]["questions"][1]["options"]
            size, extras = current["T4"]["questions"]
            choices = ["Boiled seasoned egg", "Spring onion", "Kimchi"]
            result = self.client.post(f"/menu/{token}/order", json={**params, "items": [
                {"product_id": current["T4"]["id"], "quantity": 1, "customization_answers": {
                    str(size["id"]): "Free Upsize" if lunch else "Extra Large", str(extras["id"]): choices}},
            ]})
            assert result.status_code == 200, result.text
            line = self.session.exec(select(models.OrderItem).where(
                models.OrderItem.product_id == current["T4"]["id"]).order_by(models.OrderItem.id.desc())).first()
            assert line.price_cents == (1980 if lunch else 2180)
            assert "Additional toppings: " + ", ".join(sorted(choices)) in line.customization_summary
        for code in ("R9", "T4"):
            assert items[code]["price_cents"] == products[code]["price_cents"] == 1480
            photo = self.client.get(items[code]["image_url"])
            assert photo.status_code == 200 and photo.headers["content-type"] == "image/jpeg"
            assert self.client.get(items[code]["image_url"].replace("/3/", "/4/")).status_code == 404
            row = self.session.exec(select(models.Product).where(
                models.Product.tenant_id == 3, models.Product.name == products[code]["name"])).one()
            assert row.kitchen_station_id == station.id
