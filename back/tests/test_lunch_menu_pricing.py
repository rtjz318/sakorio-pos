"""Morinaga's clock, storefront parity and order-line price guarantees."""

from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4
from zoneinfo import ZoneInfo

import pytest
from sqlalchemy import text
from sqlmodel import select

from pg_client_mixin import PgClientTestCase
from app import lunch_menu_pricing as lunch, main, models, security
from app.migrate import MigrationRunner


SGT = ZoneInfo("Asia/Singapore")


@pytest.mark.parametrize(
    ("hour", "minute", "second", "price", "refresh_ms"),
    [(10, 29, 59, 280, 1000), (10, 30, 0, 200, 25200000),
     (16, 0, 0, 200, 5400000), (17, 29, 59, 200, 1000), (17, 30, 0, 280, 61200000)],
)
def test_lunch_boundaries(hour, minute, second, price, refresh_ms):
    now = datetime(2026, 12, 13, hour, minute, second, tzinfo=SGT).astimezone(timezone.utc)
    tenant = models.Tenant(lunch_specials_enabled=True)
    drink = models.Product(category="Drinks", subcategory="Soft Drinks")
    assert lunch.lunch_menu_price(tenant, drink, 280, now) == lunch.LunchMenuPrice(280, price, refresh_ms)
    assert lunch.lunch_menu_price(tenant, drink, 380, now).effective_cents == (200 if price == 200 else 380)
    drink.subcategory = "Shochu Cocktail"
    for cents in (900, 999, 1000, 1100):
        expected = 780 if price == 200 else cents
        assert lunch.lunch_menu_price(tenant, drink, cents, now).effective_cents == expected
    for cents in (899, 1101, 1300, 11000):
        assert lunch.lunch_menu_price(tenant, drink, cents, now) is None
    assert lunch.lunch_menu_price(models.Tenant(), drink, 900, now) is None
    drink.category = "Quick Bites"
    assert lunch.lunch_menu_price(tenant, drink, 900, now) is None


@pytest.mark.parametrize("clock,active", [
    ("10:29:59", False), ("10:30:00", True), ("17:29:59", True), ("17:30:00", False),
])
def test_noodle_schedule(clock, active):
    tenant = models.Tenant(lunch_specials_enabled=True)
    product = models.Product(category="Ramen")
    now = datetime.fromisoformat(f"2026-12-16T{clock}+08:00")
    assert lunch.lunch_menu_price(tenant, models.Product(category="Dry Noodle Menu"), 1480, now) is None
    price = lunch.lunch_menu_price(tenant, product, 1280, now)
    assert price.effective_cents == 1280
    assert price.noodle_lunch == active
    assert price.presentation()["price_refresh_after_ms"] > 0
    tenant.lunch_specials_enabled = False
    assert lunch.lunch_menu_price(tenant, product, 1280, now).noodle_lunch is False
    assert lunch.lunch_menu_price(models.Tenant(), product, 1280, now) is None


def test_lunch_menu_scope_and_selection():
    tenant = models.Tenant(id=3, name="Morinaga Ramen Izakaya", is_demo=False, lunch_specials_enabled=True)
    for clock, active in [("10:29:59", False), ("10:30:00", True), ("17:29:59", True), ("17:30:00", False)]:
        now = datetime.fromisoformat(f"2026-12-16T{clock}+08:00").astimezone(timezone.utc)
        assert lunch.lunch_menu_active(tenant, now) is active
    noon = datetime(2026, 12, 16, 12, tzinfo=SGT)
    for change in ({"id": 4}, {"name": "Other"}, {"is_demo": True}, {"lunch_specials_enabled": False}):
        assert not lunch.lunch_menu_active(tenant.model_copy(update=change), noon)
    for category in ("Ramen", "Dry Noodle Menu", "Tsukumen & Mazesoba", "Drinks", "Rice Category"):
        assert lunch.lunch_category(category, "Any") == category
    for category in ("Ready Quick Bites", "Quick Bites", "Stir Fried Menu", "Other", None):
        assert lunch.lunch_category(category, "C1 Chicken") is None
    selected = {code for section, prefix in [("Deep Fried Menu", "C"), ("Izakaya Menu", "D")]
                for code in (f"{prefix}{i}" for i in range(1, 12))
                if lunch.lunch_category(section, f"{code} Dish") == "Izakaya Menu"}
    assert selected == {"D1", "D2", "D3", "D4", "D6", "D7", "C1", "C3"}


@pytest.mark.parametrize("clock", ["00:01", "10:29", "10:30", "16:00", "17:29", "17:30", "22:00"])
@pytest.mark.parametrize("mode", ["auto", "force_lunch", "force_dinner"])
def test_service_mode_controls_menu_drinks_and_sizes_together(clock, mode):
    tenant = models.Tenant(id=3, name="Morinaga Ramen Izakaya", is_demo=False,
                           lunch_specials_enabled=mode != "force_dinner", force_lunch=mode == "force_lunch")
    now = datetime.fromisoformat(f"2026-12-16T{clock}:00+08:00").astimezone(timezone.utc)
    active = mode == "force_lunch" or (mode == "auto" and "10:30" <= clock < "17:30")
    assert lunch.lunch_mode(tenant) == mode
    assert lunch.lunch_menu_active(tenant, now) is active
    ramen = lunch.lunch_menu_price(tenant, models.Product(category="Ramen"), 1280, now)
    assert ramen.noodle_lunch is active and ramen.refresh_after_ms > 0
    for category in ("Dry Noodle Menu", "Dry Ramen", "Tsukumen & Mazesoba"):
        dry = lunch.lunch_menu_price(tenant, models.Product(category=category), 1480, now)
        assert dry.noodle_lunch is active and dry.refresh_after_ms == ramen.refresh_after_ms
        assert dry.options(None, "Noodle size")["prices_cents"] == (
            {"Regular": 0, "Free Upsize": 0} if active else {"Regular": 0, "Large": 100, "Extra Large": 200}
        )
    for group, normal, deal in [("Beer", 900, 780), ("Soft Drinks", 380, 200)]:
        drink = models.Product(category="Drinks", subcategory=group)
        price = lunch.lunch_menu_price(tenant, drink, normal, now)
        assert (price.effective_cents if price else normal) == (deal if active else normal)


class TestLunchMigration(PgClientTestCase):
    def test_expired_previews_stay_auto_and_active_modes_survive_replay(self):
        # Shadow tenant so that even a full reset here cannot affect local data.
        self.session.execute(text("""
            CREATE TEMP TABLE tenant (
                id int, name text DEFAULT 'Morinaga Ramen Izakaya', is_demo boolean DEFAULT FALSE,
                lunch_specials_enabled boolean, force_lunch boolean, lunch_override_until timestamptz
            ) ON COMMIT DROP
        """))
        self.session.execute(text("""
            INSERT INTO tenant (id, lunch_specials_enabled, force_lunch, lunch_override_until) VALUES
            (3, FALSE, FALSE, now() + interval '1 minute'),
            (4, TRUE, TRUE, now() + interval '1 minute'),
            (5, FALSE, FALSE, now()),
            (6, TRUE, TRUE, now() - interval '1 minute'),
            (7, NULL, FALSE, NULL)
        """))
        path = Path(__file__).resolve().parents[1] / "migrations"
        runner = MigrationRunner(path)
        files = [(v, p) for v, p in runner.get_migration_files() if v in (20261216221500, 20270102010000)]
        assert len(files) == 2
        for stmt in runner._split_sql_statements(files[-1][1].read_text(encoding="utf-8")):
            self.session.execute(text(stmt))
        with patch.object(runner, "get_migration_files", return_value=files), \
                patch.object(runner, "ensure_version_table"), \
                patch("app.migrate.engine", self.connection):
            runner.run_sync_idempotent()
        assert self.session.execute(text("""
            SELECT lunch_specials_enabled, force_lunch, lunch_override_until FROM tenant ORDER BY id
        """)).all() == [(False, False, None), (True, True, None), (True, False, None),
                       (True, False, None), (None, False, None)]


class TestLunchOrders(PgClientTestCase):
    def setUp(self):
        super().setUp()
        self.now = datetime(2026, 12, 13, 17, 29, 59, tzinfo=SGT)
        tenant = models.Tenant(name="Lunch QA Tenant", timezone="Asia/Singapore", lunch_specials_enabled=True)
        self.session.add(tenant)
        self.session.flush()
        self.tenant_id = tenant.id
        owner = models.User(
            email=f"lunch-qa-{uuid4().hex}@sakorio.sg", hashed_password="not-used",
            full_name="Lunch Test Owner", tenant_id=tenant.id, role=models.UserRole.owner,
        )
        floor = models.Floor(name="Main", tenant_id=tenant.id)
        self.session.add_all([owner, floor])
        self.session.flush()
        table = models.Table(name="QA", tenant_id=tenant.id, floor_id=floor.id, is_active=True)
        product = models.Product(name="Bottled Water", price_cents=280, tenant_id=tenant.id,
                                 category="Drinks", subcategory="Soft Drinks")
        self.session.add_all([table, product])
        self.session.commit()
        self.table_id, self.product_id, self.token = table.id, product.id, table.token
        self.menu_url = f"/menu/{table.token}"
        self.qr_access = main._sign_public_table_qr_access(table.token)
        access_token = security.create_access_token({
            "sub": owner.email, "tenant_id": tenant.id, "token_version": owner.token_version,
        }, expires_delta=timedelta(minutes=10))
        self.headers = {"Authorization": f"Bearer {access_token}"}
        def fixed_price(tenant, product, price, _now):
            return lunch.lunch_menu_price(tenant, product, price, self.now)

        for mock in (
            patch.object(lunch.settings, "morinaga_lunch_pricing_tenant_id", None),
            patch.object(main, "lunch_menu_price", fixed_price),
            patch("app.public_tenant_menu.lunch_menu_price", fixed_price),
        ):
            mock.start()
            self.addCleanup(mock.stop)

    def _submit(self, expected, staff=False, include_expected=True, answers=None):
        item = {"product_id": self.product_id, "source": "product", "quantity": 1}
        if answers:
            item["customization_answers"] = answers
        if include_expected:
            item["expected_base_price_cents"] = expected
        if staff:
            return self.client.post("/orders/staff", json={"table_id": self.table_id, "items": [item]}, headers=self.headers)
        return self.client.post(f"{self.menu_url}/order", json={"qr_access": self.qr_access, "items": [item]})

    def test_all_storefronts_show_effective_price_without_mutating_product(self):
        qr = self.client.get(self.menu_url, params={"qr_access": self.qr_access}).json()
        assert next(row for row in qr["products"] if row["id"] == self.product_id)["price_cents"] == 200
        browse = self.client.get(f"/public/tenants/{self.tenant_id}/menu").json()
        assert next(row for group in browse["categories"] for row in group["products"])["price_cents"] == 200
        staff = self.client.get("/products", headers=self.headers).json()
        assert staff[0]["effective_price_cents"] == 200
        assert staff[0]["price_cents"] == 280

    def _use_morinaga_menu(self):
        def active(tenant, _now):
            return lunch.lunch_menu_active(tenant.model_copy(update={
                "id": 3, "name": "Morinaga Ramen Izakaya", "is_demo": False,
            }), self.now)

        for mock in (patch.object(main, "lunch_menu_active", active),
                     patch("app.public_tenant_menu.lunch_menu_active", active)):
            mock.start()
            self.addCleanup(mock.stop)

    def test_aburi_chashu_lunch_qr_and_staff(self):
        self._use_morinaga_menu()
        dish = self.session.get(models.Product, self.product_id)
        dish.name, dish.category, dish.subcategory = "Aburi Chashu (Seared)", "Izakaya Menu", None
        dish.price_cents = 800
        self.session.add(models.Product(tenant_id=self.tenant_id, name="A16 Aburi (Seared) Chashu (5 Slices)",
                                        category="Quick Bites", price_cents=800))
        self.session.commit()
        qr = self.client.get(self.menu_url, params={"qr_access": self.qr_access}).json()["products"]
        public = self.client.get(f"/public/tenants/{self.tenant_id}/menu").json()["categories"]
        for rows in (qr, [p for group in public for p in group["products"]]):
            assert [(p["id"], p["category"], p["price_cents"]) for p in rows] == [
                (self.product_id, "Izakaya Menu", 800)
            ]
        staff = self.client.get("/products", headers=self.headers).json()
        assert [p["id"] for p in staff if p["ordering_category"] == "Izakaya Menu"] == [self.product_id]
        for is_staff in (False, True):
            response = self._submit(800, staff=is_staff)
            assert response.status_code == 200, response.text
        self.now += timedelta(seconds=1)
        dinner = self.client.get(self.menu_url, params={"qr_access": self.qr_access}).json()["products"]
        assert sorted(p["category"] for p in dinner) == ["Izakaya Menu", "Quick Bites"]

    def test_lunch_menu_catalog_and_checkout(self):
        self._use_morinaga_menu()
        hidden = self.session.get(models.Product, self.product_id)
        hidden.category, hidden.name = "Izakaya Menu", "D5 Sausages"
        chicken = models.Product(tenant_id=self.tenant_id, name="C1 Chicken",
                                 category="Deep Fried Menu", price_cents=600)
        catalog = models.ProductCatalog(name="Lunch Gyoza", category="Deep Fried Menu")
        self.session.add_all([chicken, catalog])
        self.session.flush()
        self.session.add(models.TenantProduct(tenant_id=self.tenant_id, catalog_id=catalog.id,
                                              name="C3 Gyoza", price_cents=600))
        self.session.commit()

        def menus():
            qr = self.client.get(self.menu_url, params={"qr_access": self.qr_access}).json()["products"]
            public = self.client.get(f"/public/tenants/{self.tenant_id}/menu").json()["categories"]
            for rows in (qr, [p for group in public for p in group["products"]]):
                yield {p["name"]: p["category"] for p in rows}

        for menu in menus():
            assert menu == {"C1 Chicken": "Izakaya Menu", "C3 Gyoza": "Izakaya Menu"}
        staff = {p["name"]: p for p in self.client.get("/products", headers=self.headers).json()}
        assert staff["C1 Chicken"]["category"] == "Deep Fried Menu"
        assert staff["C1 Chicken"]["ordering_category"] == "Izakaya Menu"
        assert staff["D5 Sausages"]["ordering_category"] is None
        assert self.client.get("/tenant-products", headers=self.headers).json()[0]["ordering_category"] == "Izakaya Menu"
        for is_staff in (True, False):
            rejected = self._submit(280, staff=is_staff)
            assert rejected.status_code == 409, rejected.text
            assert "dinner only" in rejected.json()["detail"]["message"]
            self.session.rollback()
            assert not self.session.exec(select(models.Order).where(models.Order.table_id == self.table_id)).all()
            assert not self.session.exec(select(models.PrintJob).where(models.PrintJob.tenant_id == self.tenant_id)).all()
        for enabled in (False, True):
            assert self.client.put("/tenant/service-settings/lunch-specials", headers=self.headers,
                                   json={"enabled": enabled}).status_code == 200
            for menu in menus():
                assert ("D5 Sausages" in menu) is not enabled
                assert menu["C1 Chicken"] == ("Izakaya Menu" if enabled else "Deep Fried Menu")
        self.now += timedelta(seconds=1)
        for menu in menus():
            assert menu["D5 Sausages"] == "Izakaya Menu"
            assert menu["C3 Gyoza"] == "Deep Fried Menu"
        assert self._submit(280, staff=True).status_code == 200

    def test_daily_stir_fry_availability_on_all_menus_and_checkout(self):
        endpoint = "/tenant/service-settings/lunch-specials"
        change = {"stir_fry": True}
        assert self.client.put(endpoint, json=change).status_code in (401, 403)
        assert self.client.put(endpoint, json=change, headers=self.headers).status_code == 403
        self._use_morinaga_menu()
        self.enterContext(patch.object(main, "is_morinaga", return_value=True))
        for module in ("app.main", "app.public_tenant_menu"):
            clock = self.enterContext(patch(module + ".datetime", wraps=datetime))
            clock.now.side_effect = lambda tz: self.now.astimezone(tz)
        dish = self.session.get(models.Product, self.product_id)
        dish.category, dish.name, dish.subcategory = "Stir Fried Menu", "B2 Mapo Tofu", None
        catalog = models.ProductCatalog(name="B6 Gyoza", category=dish.category)
        self.session.add(catalog)
        self.session.flush()
        self.session.add(models.TenantProduct(tenant_id=self.tenant_id, catalog_id=catalog.id,
                                             name=catalog.name, price_cents=900))
        self.session.commit()

        def save(**body):
            with patch.object(main, "publish_service_setting") as notify:
                response = self.client.put(endpoint, headers=self.headers, json=body)
                assert response.status_code == 200, response.text
                assert notify.call_args.args[2] == "lunch_specials_changed"
                return response.json()

        def check(enabled, visible):
            self.session.expire_all()
            settings = self.client.get("/tenant/service-settings", headers=self.headers).json()
            assert settings["lunch_stir_fry_enabled"] is enabled
            qr = self.client.get(self.menu_url, params={"qr_access": self.qr_access}).json()["products"]
            public = self.client.get(f"/public/tenants/{self.tenant_id}/menu").json()["categories"]
            for rows in (qr, [p for group in public for p in group["products"]]):
                assert {p["name"] for p in rows} == ({"B2 Mapo Tofu", "B6 Gyoza"} if visible else set())
            for url in ("/products", "/tenant-products"):
                rows = self.client.get(url, headers=self.headers).json()
                assert rows and all((row.get("ordering_category", "Stir Fried Menu") == "Stir Fried Menu")
                                    is visible for row in rows)

        check(False, False)
        assert save(stir_fry=True)["lunch_mode"] == "auto"
        check(True, True)
        for staff in (False, True):
            assert self._submit(280, staff=staff).status_code == 200
        save(stir_fry=False)
        check(False, False)
        for staff in (False, True):
            assert self._submit(280, staff=staff).status_code == 409
            self.session.rollback()
        self.now += timedelta(seconds=1)
        check(False, True)
        save(mode="force_lunch")
        check(False, False)
        assert save(stir_fry=True)["lunch_mode"] == "force_lunch"
        self.now = self.now.replace(hour=23, minute=59, second=59)
        check(True, True)
        tenant = self.session.get(models.Tenant, self.tenant_id)
        assert lunch.lunch_menu_price(tenant, models.Product(category="Ramen"), 1200, self.now).refresh_after_ms == 1000
        self.now += timedelta(seconds=1)
        check(False, False)
        save(mode="force_dinner")
        check(False, True)

    def test_toggle_restores_base_and_rejects_stale_cart(self):
        url = "/tenant/service-settings/lunch-specials"
        assert self.client.put(url, json={"enabled": False}).status_code in (401, 403)
        for enabled in (False, True):
            response = self.client.put(url, headers=self.headers, json={"enabled": enabled})
            assert response.json() == {"lunch_specials_enabled": enabled}, response.text
            settings = self.client.get("/tenant/service-settings", headers=self.headers).json()
            assert settings["lunch_specials_enabled"] is enabled
            qr = self.client.get(self.menu_url, params={"qr_access": self.qr_access}).json()
            assert qr["products"][0]["price_cents"] == (200 if enabled else 280)
            assert self._submit(280 if enabled else 200).status_code == 409
            self.session.rollback()
        tenant = self.session.get(models.Tenant, self.tenant_id)
        tenant.lunch_specials_enabled = None
        self.session.commit()
        assert self.client.put(url, headers=self.headers, json={"enabled": True}).status_code == 403

    def test_manual_modes_survive_time_and_reload_until_auto(self):
        url = "/tenant/service-settings"
        with patch.object(main, "datetime", wraps=datetime) as clock:
            clock.now.side_effect = lambda tz: self.now.astimezone(tz)

            def check(mode, active):
                self.session.expire_all()
                settings = self.client.get(url, headers=self.headers).json()
                assert settings["lunch_mode"] == mode
                assert settings["lunch_active"] is active
                qr = self.client.get(self.menu_url, params={"qr_access": self.qr_access}).json()
                staff = self.client.get("/products", headers=self.headers).json()[0]
                expected = 200 if active else 280
                assert qr["products"][0]["price_cents"] == expected
                assert (staff.get("effective_price_cents") or staff["price_cents"]) == expected

            for mode, hour in [("force_dinner", 12), ("force_lunch", 19)]:
                start = datetime(2027, 1, 2, hour, tzinfo=SGT)
                self.now = start
                saved = self.client.put(url + "/lunch-specials", headers=self.headers, json={"mode": mode})
                assert saved.json()["lunch_mode"] == mode
                assert self.session.get(models.Tenant, self.tenant_id).lunch_override_until is None
                for minutes in (0, 15, 16, 360, 960, 1440, 2880):
                    self.now = start + timedelta(minutes=minutes)
                    check(mode, mode == "force_lunch")
                self.client.put(url + "/lunch-specials", headers=self.headers, json={"mode": "auto"})
                check("auto", hour == 12)
                for hour_sgt, active in [(10, True), (17, False)]:
                    self.now = self.now.replace(hour=hour_sgt, minute=30) + timedelta(days=1)
                    check("auto", active)

    def test_manual_mode_change_and_legacy_recovery(self):
        url = "/tenant/service-settings/lunch-specials"
        self.now = self.now.replace(hour=19)
        assert self.client.put(url, json={"mode": "force_lunch"}).status_code in (401, 403)
        for body in ({"mode": "lunch"}, {"mode": "auto", "enabled": True}, {}):
            assert self.client.put(url, headers=self.headers, json=body).status_code == 422
        with patch.object(main, "publish_service_setting") as publish:
            saved = self.client.put(url, headers=self.headers, json={"mode": "force_lunch"})
            assert saved.status_code == 200, saved.text
            assert saved.json()["lunch_active"] is True
            assert publish.call_args.args[0] == self.tenant_id
            assert publish.call_args.args[2] == "lunch_specials_changed"
        self.session.expire_all()
        assert self.client.get("/tenant/service-settings", headers=self.headers).json()["lunch_mode"] == "force_lunch"
        assert self._submit(280).status_code == 409
        self.session.rollback()
        assert self._submit(200).status_code == 200
        assert self.client.put(url, headers=self.headers, json={"mode": "auto"}).json()["lunch_mode"] == "auto"
        assert self._submit(280, staff=True).status_code == 200
        self.now = self.now.replace(hour=12)
        saved = self.client.put(url, headers=self.headers, json={"mode": "force_dinner"})
        assert saved.json()["lunch_active"] is False
        assert self._submit(200).status_code == 409
        self.session.rollback()
        assert self._submit(280).status_code == 200
        assert self.client.put(url, headers=self.headers, json={"mode": "force_lunch"}).status_code == 200
        assert self.client.put(url, headers=self.headers, json={"enabled": True}).status_code == 200
        assert self.client.get("/tenant/service-settings", headers=self.headers).json()["lunch_mode"] == "auto"
        assert not self.session.get(models.Tenant, self.tenant_id).force_lunch
        tenant = self.session.get(models.Tenant, self.tenant_id)
        tenant.lunch_specials_enabled = None
        self.session.commit()
        assert self.client.put(url, headers=self.headers, json={"mode": "force_lunch"}).status_code == 403

    def test_glass_discount_does_not_discount_bottle(self):
        product = self.session.get(models.Product, self.product_id)
        product.name, product.subcategory, product.price_cents = "DAIYAME", "Shochu", 1000
        bottle = "Bottle (900 ml)"
        q = models.ProductQuestion(tenant_id=self.tenant_id, product_id=self.product_id,
            type=models.ProductQuestionType.choice, required=True, label="Serving",
            options={"choices": ["Glass", bottle], "prices_cents": {"Glass": 0, bottle: 10000}})
        self.session.add(q)
        self.session.commit()
        qr = self.client.get(self.menu_url, params={"qr_access": self.qr_access}).json()["products"][0]
        staff = self.client.get("/products", headers=self.headers).json()[0]
        for row in (qr, staff):
            assert row["effective_price_cents"] == 780
            assert row["questions"][0]["options"]["prices_cents"][bottle] == 10220
        assert q.options["prices_cents"][bottle] == 10000
        for choice in ("Glass", bottle):
            response = self._submit(780, staff=choice == bottle, answers={str(q.id): choice})
            assert response.status_code == 200, response.text
        items = self.session.exec(select(models.OrderItem).where(models.OrderItem.product_id == self.product_id)).all()
        assert sorted(i.price_cents for i in items) == [780, 11000]

    def _noodle(self, category):
        product = self.session.get(models.Product, self.product_id)
        product.category, product.name, product.price_cents = category, "Noodles", 1280
        size = models.ProductQuestion(tenant_id=self.tenant_id, product_id=product.id,
            type=models.ProductQuestionType.choice, label="Noodle size", required=True,
            options={"choices": ["Regular", "Large", "Extra Large"],
                     "prices_cents": {"Regular": 0, "Large": 100, "Extra Large": 200}})
        topping = models.ProductQuestion(tenant_id=self.tenant_id, product_id=product.id,
            type=models.ProductQuestionType.choice, label="Additional toppings", sort_order=1,
            options={"multi": True, "choices": ["Egg"], "prices_cents": {"Egg": 200}})
        self.session.add_all([size, topping])
        self.session.commit()
        return str(size.id), str(topping.id)

    def test_noodle_qr_and_pos_preserve_toppings_and_placed_prices(self):
        size, topping = self._noodle("Ramen")
        for during in (True, False):
            qr = self.client.get(self.menu_url, params={"qr_access": self.qr_access}).json()["products"][0]
            staff = self.client.get("/products", headers=self.headers).json()[0]
            for row in (qr, staff):
                q, extra = row["questions"]
                assert q["required"] and q["scheduled_size"] and not q["multi"]
                assert q["options"]["choices"] == (["Regular", "Free Upsize"] if during
                                                    else ["Regular", "Large", "Extra Large"])
                assert extra["options"]["prices_cents"] == {"Egg": 200}
            for invalid in (["Large", "Extra Large"] if during else ["Free Upsize"]):
                rejected = self._submit(None, include_expected=False, answers={size: invalid})
                assert rejected.status_code == 409, rejected.text
                assert rejected.json()["detail"]["code"] == "MENU_PRICE_CHANGED"
                self.session.rollback()
            for choice in q["options"]["choices"]:
                response = self._submit(None, staff=not during, include_expected=False,
                                        answers={size: choice, topping: ["Egg"]})
                assert response.status_code == 200, response.text
            self.now += timedelta(seconds=1)
        items = self.session.exec(select(models.OrderItem).where(models.OrderItem.product_id == self.product_id)).all()
        assert {i.customization_answers[size]: (i.price_cents, i.quantity) for i in items} == {
            "Regular": (1480, 2), "Free Upsize": (1480, 1), "Large": (1580, 1), "Extra Large": (1680, 1)}
        assert any("Noodle size: Free Upsize" in i.customization_summary for i in items)

    def test_ramen_switch_and_required_size(self):
        size, _ = self._noodle("Ramen")
        for answers in ({}, {size: ["Free Upsize", "Regular"]}):
            assert self._submit(None, include_expected=False, answers=answers).status_code == 422
            self.session.rollback()
        for enabled, choice in ((False, "Large"), (True, "Free Upsize")):
            response = self.client.put("/tenant/service-settings/lunch-specials",
                                       headers=self.headers, json={"enabled": enabled})
            assert response.status_code == 200
            placed = self._submit(None, staff=True, include_expected=False, answers={size: choice})
            assert placed.status_code == 200, placed.text
        items = self.session.exec(select(models.OrderItem).where(models.OrderItem.product_id == self.product_id)).all()
        assert sorted(i.price_cents for i in items) == [1280, 1380]

    def test_stale_or_unacknowledged_price_does_not_create_ticket(self):
        for expected, include in ((280, True), (1, True), (None, False)):
            response = self._submit(expected, include_expected=include)
            assert response.status_code == 409, response.text
            assert response.json()["detail"]["code"] == "MENU_PRICE_CHANGED"
            # The test fixture shares its Session across requests. Production's
            # per-request Session closes/rolls back after the rejection.
            self.session.rollback()
            assert not self.session.exec(select(models.Order).where(models.Order.table_id == self.table_id)).all()
            assert not self.session.exec(select(models.PrintJob).where(models.PrintJob.tenant_id == self.tenant_id)).all()

    def test_lunch_then_regular_remain_separate_on_same_bill(self):
        placed = self._submit(200)
        assert placed.status_code == 200, placed.text
        order_id = placed.json()["order_id"]
        self.now = self.now + timedelta(seconds=1)
        stale = self._submit(200, staff=True)
        assert stale.status_code == 409, stale.text
        self.session.rollback()
        regular = self._submit(280, staff=True)
        assert regular.status_code == 200, regular.text
        assert regular.json()["order_id"] == order_id
        items = self.session.exec(select(models.OrderItem).where(models.OrderItem.order_id == order_id)).all()
        assert sorted((i.price_cents, i.quantity) for i in items) == [(200, 1), (280, 1)]
