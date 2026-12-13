"""Morinaga's clock, storefront parity and order-line price guarantees."""

from datetime import datetime, timedelta, timezone
from unittest.mock import patch
from uuid import uuid4
from zoneinfo import ZoneInfo

import pytest
from sqlmodel import select

from pg_client_mixin import PgClientTestCase
from app import lunch_menu_pricing as lunch, main, models, security


SGT = ZoneInfo("Asia/Singapore")


@pytest.mark.parametrize(
    ("hour", "minute", "second", "price", "refresh_ms"),
    [(9, 59, 59, 280, 1000), (10, 0, 0, 200, 21600000),
     (15, 59, 59, 200, 1000), (16, 0, 0, 280, 64800000)],
)
def test_lunch_boundaries(hour, minute, second, price, refresh_ms):
    now = datetime(2026, 12, 13, hour, minute, second, tzinfo=SGT).astimezone(timezone.utc)
    with patch.object(lunch.settings, "morinaga_lunch_pricing_tenant_id", 3):
        for drink in ("Oolong Tea", "Green Tea", "Coca-Cola", "Coca-Cola Zero", "Sprite", "Bottled Water"):
            assert lunch.lunch_menu_price(3, drink, 280, now) == lunch.LunchMenuPrice(price, refresh_ms)
        assert lunch.lunch_menu_price(4, "Bottled Water", 280, now) is None
        assert lunch.lunch_menu_price(3, "Calpis", 380, now) is None
        assert lunch.lunch_menu_price(3, "Calpis Sour", 280, now) is None
        assert lunch.lunch_menu_price(3, "Sprite", 300, now) is None
    with patch.object(lunch.settings, "morinaga_lunch_pricing_tenant_id", None):
        assert lunch.lunch_menu_price(3, "Bottled Water", 280, now) is None


class TestLunchOrders(PgClientTestCase):
    def setUp(self):
        super().setUp()
        self.now = datetime(2026, 12, 13, 15, 59, 59, tzinfo=SGT)
        tenant = models.Tenant(name="Lunch QA Tenant", timezone="Asia/Singapore")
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
        product = models.Product(name="Bottled Water", price_cents=280, tenant_id=tenant.id)
        self.session.add_all([table, product])
        self.session.commit()
        self.table_id, self.product_id, self.token = table.id, product.id, table.token
        self.menu_url = f"/menu/{table.token}"
        self.qr_access = main._sign_public_table_qr_access(table.token)
        access_token = security.create_access_token({
            "sub": owner.email, "tenant_id": tenant.id, "token_version": owner.token_version,
        }, expires_delta=timedelta(minutes=10))
        self.headers = {"Authorization": f"Bearer {access_token}"}
        def fixed_price(tenant_id, name, price, _now):
            return lunch.lunch_menu_price(tenant_id, name, price, self.now)

        for mock in (
            patch.object(lunch.settings, "morinaga_lunch_pricing_tenant_id", tenant.id),
            patch.object(main, "lunch_menu_price", fixed_price),
            patch("app.public_tenant_menu.lunch_menu_price", fixed_price),
        ):
            mock.start()
            self.addCleanup(mock.stop)

    def _submit(self, expected, staff=False, include_expected=True):
        item = {"product_id": self.product_id, "source": "product", "quantity": 1}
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
