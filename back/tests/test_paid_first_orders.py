"""Pay-before-kitchen acceptance against local PostgreSQL and mocked HitPay."""
import asyncio
import hashlib
import time
import hmac
import json
from pathlib import Path
from datetime import datetime, timedelta, timezone
from unittest.mock import patch
from uuid import uuid4

import requests
from fastapi import Request
from limits.storage import MemoryStorage
from limits.strategies import FixedWindowRateLimiter
from sqlalchemy import text
from pg_client_mixin import PgClientTestCase
from sqlmodel import select

from app import main, models, rate_limits, security
from app.migrate import MigrationRunner

HOSTED_URL = "https://checkout.sandbox.hit-pay.com/payment-request/qa/checkout"


class TestPaidFirstOrders(PgClientTestCase):
    def setUp(self):
        super().setUp()
        tenant = models.Tenant(
            name="Paid First QA", currency_code="SGD", hitpay_mode="sandbox",
            hitpay_api_key="qa-key", hitpay_webhook_salt="qa-salt",
            print_restaurant_receipt_copy=True,
        )
        self.session.add(tenant)
        self.session.flush()
        floor = models.Floor(name="Main", tenant_id=tenant.id)
        self.session.add(floor)
        self.session.flush()
        table = models.Table(
            name="QA table", tenant_id=tenant.id, floor_id=floor.id,
            is_active=True, activated_at=datetime.now(timezone.utc),
        )
        product = models.Product(name="QA ramen", tenant_id=tenant.id, price_cents=1280)
        user = models.User(
            email=f"paid-first-{uuid4().hex}@sakorio.sg", hashed_password="unused-in-test",
            full_name="QA Cashier", tenant_id=tenant.id, role=models.UserRole.owner,
        )
        self.session.add_all([table, product, user])
        self.session.commit()
        self.table_id, self.token, self.product_id = table.id, table.token, product.id
        self.qr = main._sign_public_table_qr_access(table.token)
        self.visit = main._ensure_aware_utc(table.activated_at).isoformat()
        access = security.create_access_token(
            {"sub": user.email, "tenant_id": tenant.id, "token_version": user.token_version},
            expires_delta=timedelta(minutes=30),
        )
        self.headers = {"Authorization": f"Bearer {access}"}
        self.enterContext(patch.object(main.settings, "paid_first_tenant_id", tenant.id))

    def _draft(self, key="round-1", staff=False, owner=None):
        payload = {"items": [{"product_id": self.product_id, "quantity": 2}], "idempotency_key": key}
        if staff:
            response = self.client.post("/orders/staff", json={**payload, "table_id": self.table_id}, headers=self.headers)
        else:
            response = self.client.post(f"/menu/{self.token}/order", json={
                **payload, "qr_access": self.qr, "table_session_started_at": self.visit, "session_id": owner,
            })
        self.assertEqual(response.status_code, 200, response.text)
        self.assertTrue(response.json()["payment_before_prep"])
        return response.json()["order_id"]

    def _prep_jobs(self, order_id):
        return self.session.exec(select(models.PrintJob).where(
            models.PrintJob.order_id == order_id,
            models.PrintJob.job_type.in_(["kitchen_receipt", "bar_receipt"]),
        )).all()

    def _all_print_jobs(self, order_id):
        return self.session.exec(select(models.PrintJob).where(models.PrintJob.order_id == order_id)).all()

    def _assert_paid_copies(self, order_id, method):
        copies = {j.payload["station_name"]: j.payload for j in self._all_print_jobs(order_id)
                  if j.payload["receipt_type"] == "CUSTOMER RECEIPT"}
        self.assertEqual(set(copies), {"Customer Copy", "Restaurant Copy"})
        self.assertEqual({**copies["Customer Copy"], "station_name": "Restaurant Copy"}, copies["Restaurant Copy"])
        self.assertEqual(copies["Customer Copy"]["payment_method"], method)
        self.assertEqual(copies["Customer Copy"]["total_cents"], 2560)
        self.assertEqual(copies["Customer Copy"]["items"][0]["quantity"], 2)

    def _kitchen_ids(self):
        response = self.client.get("/orders", params={"for_kitchen": "true"}, headers=self.headers)
        self.assertEqual(response.status_code, 200, response.text)
        return {order["id"] for order in response.json()}

    def _take_cash(self, order_id, total=2560):
        return self.client.put(f"/orders/{order_id}/mark-paid", json={
            "payment_method": "cash", "expected_total_cents": total,
        }, headers=self.headers)

    def _hold_body(self, bill_id=None, **changes):
        return {"table_id": self.table_id, "bill_id": bill_id, "round_id": str(uuid4()),
                "items": [{"product_id": self.product_id, "quantity": 1}], **changes}

    def _hold(self, body, status=200):
        response = self.client.post("/orders/staff/hold", json=body, headers=self.headers)
        assert response.status_code == status, response.text
        return response.json()

    def test_dinner_held_rounds_only_print_new_items_then_one_terminal_bill(self):
        self._permanent_qr()
        tenant = self.session.get(models.Tenant, self.session.get(models.Table, self.table_id).tenant_id)
        tenant.prices_include_tax, tenant.service_charge_percent = False, 10
        gst = models.Tax(tenant_id=tenant.id, name="GST", rate_percent=9, valid_from=datetime(2025, 1, 1).date())
        self.session.add(gst)
        self.session.flush()
        tenant.default_tax_id = gst.id
        self.session.commit()
        assert self.client.get("/tables/with-status", headers=self.headers).json()[0]["staff_dinner_holds"]
        first = self._hold_body()
        oid = self._hold(first)["order_id"]
        assert self._hold(first)["duplicate"]
        assert oid in self._kitchen_ids()
        assert len(self._all_print_jobs(oid)) == 1
        line = self.session.get(models.Order, oid).items[0]
        served = self.client.put(f"/orders/{oid}/items/{line.id}/status", headers=self.headers,
                                 json={"status": "delivered"})
        assert served.status_code == 200, served.text
        second = self._hold_body(oid)
        assert self._hold(second)["order_id"] == oid
        assert self._hold(first)["duplicate"]
        third = self._hold_body(oid, items=[{"source": "open_item", "name": "Special", "price_cents": 1580, "quantity": 1}])
        assert self._hold(third)["order_id"] == oid
        self.session.expire_all()
        bill = self.client.get("/orders", headers=self.headers).json()[0]
        assert bill["staff_bill_held"] and not bill["paid_at"] and not bill["counter_payment_requested"]
        assert len(bill["items"]) == 3 and bill["subtotal_cents"] == 4140
        assert bill["service_charge_cents"] == 414 and bill["tax_cents"] == 409
        assert bill["total_cents"] == 4963
        assert len(self._all_print_jobs(oid)) == 3
        assert sorted(j.payload["items"][0]["name"] for j in self._prep_jobs(oid)) == ["QA ramen", "QA ramen", "Special"]
        assert self._take_cash(oid, total=1535).status_code == 409
        paid = self.client.put(f"/orders/{oid}/mark-paid", headers=self.headers,
                               json={"payment_method": "card_terminal", "expected_total_cents": 4963})
        assert paid.status_code == 200, paid.text
        assert self._hold(second)["duplicate"]
        self._hold(self._hold_body(oid), 409)
        assert self._take_cash(oid, total=4963).status_code != 200
        jobs = self._all_print_jobs(oid)
        assert len(jobs) == 5
        copies = [j.payload for j in jobs if j.job_type == "customer_receipt"]
        assert {j["station_name"] for j in copies} == {"Customer Copy", "Restaurant Copy"}
        assert all(j["total_cents"] == 4963 and len(j["items"]) == 3 for j in copies)
        assert self._hold(self._hold_body())["order_id"] != oid

    def test_dinner_hold_is_staff_only_and_never_merges_qr_orders(self):
        menu = self._permanent_qr()
        body = self._hold_body()
        assert self.client.post("/orders/staff/hold", json=body).status_code in (401, 403)
        with patch.object(main, "lunch_menu_active", return_value=True):
            self._hold(body, 409)
            assert not self.client.get("/tables/with-status", headers=self.headers).json()[0]["staff_dinner_holds"]
        qr = self._draft(owner="guest")
        self._hold(self._hold_body(qr), 409)
        oid = self._hold(body)["order_id"]
        self._hold(self._hold_body(), 409)
        self._hold({**body, "items": [{"product_id": self.product_id, "quantity": 2}]}, 409)
        other = self._draft("qr-2", owner="other")
        assert self._hold(self._hold_body(oid))["order_id"] == oid
        for owner, expected in [("guest", qr), ("other", other), ("unknown", None)]:
            current = self.client.get(menu + "/order", params={"qr_access": self.qr, "session_id": owner})
            assert (current.json()["order"] or {}).get("id") == expected
        assert self._take_cash(oid).status_code == 200
        for draft in (qr, other):
            assert not self._all_print_jobs(draft)
            assert self.session.get(models.Order, draft).paid_at is None
        assert len(self._all_print_jobs(oid)) == 4

    def test_dinner_hold_remove_item_before_cash_and_reject_stale_table(self):
        self._permanent_qr()
        oid = self._hold(self._hold_body())["order_id"]
        self._hold(self._hold_body(oid, items=[{"source": "open_item", "name": "Side", "quantity": 1, "price_cents": 500}]))
        self.session.expire_all()
        side = next(i for i in self.session.get(models.Order, oid).items if i.product_name == "Side")
        removed = self.client.delete(f"/orders/{oid}/items/{side.id}", headers=self.headers)
        assert removed.status_code == 200 and removed.json()["new_total_cents"] == 1280
        assert len(self._prep_jobs(oid)) == 1
        assert self._take_cash(oid, total=1280).status_code == 200
        self._hold(self._hold_body(oid), 409)
        assert len(self._all_print_jobs(oid)) == 3

    def test_staff_open_item_lunch_checkout(self):
        self._check_staff_open_item_checkout(lunch=True)

    def test_staff_open_item_dinner_checkout(self):
        self._check_staff_open_item_checkout(lunch=False)

    def _check_staff_open_item_checkout(self, *, lunch):
        from app.printing_service import EPSON_STATION, XPRINTER_STATION
        tenant = self.session.get(models.Tenant, self.session.get(models.Table, self.table_id).tenant_id)
        self.enterContext(patch("app.printing_service.MORINAGA_TENANT_ID", tenant.id))
        self.enterContext(patch.object(main, "lunch_menu_active", return_value=lunch))
        tenant.name = "Morinaga Ramen Izakaya"
        tenant.prices_include_tax, tenant.service_charge_percent = False, 10
        gst = models.Tax(tenant_id=tenant.id, name="GST", rate_percent=9, valid_from=datetime(2025, 1, 1).date())
        epson, xp = [models.KitchenStation(tenant_id=tenant.id, name=n) for n in (EPSON_STATION, XPRINTER_STATION)]
        self.session.add_all([gst, epson, xp])
        self.session.flush()
        tenant.default_tax_id = gst.id
        self.session.commit()
        item = {"name": "  Daily special  ", "source": "open_item", "quantity": 1, "price_cents": 1580}
        result = self.client.post("/orders/staff", headers=self.headers, json={
            "table_id": self.table_id, "items": [item],
        })
        assert result.status_code == 200, result.text
        oid = result.json()["order_id"]
        row = self.session.exec(select(models.OrderItem).where(models.OrderItem.order_id == oid)).one()
        assert row.product_id is None and row.product_name == "Daily special" and row.tax_id == gst.id
        assert not self._all_print_jobs(oid)
        assert self._take_cash(oid, 1580).status_code == 409
        assert not self._all_print_jobs(oid)
        paid = self.client.put(f"/orders/{oid}/mark-paid", headers=self.headers, json={
            "payment_method": "card_terminal", "expected_total_cents": 1894,
        })
        assert paid.status_code == 200, paid.text
        assert self._take_cash(oid, 1894).status_code >= 400
        jobs = self._all_print_jobs(oid)
        assert len(jobs) == 3
        assert {j.payload["station_name"] for j in jobs} == {XPRINTER_STATION, "Customer Copy", "Restaurant Copy"}
        for job in jobs:
            assert job.payload["items"][0]["name"] == "Daily special"
            if job.job_type == "kitchen_receipt":
                assert job.kitchen_station_id == xp.id
            else:
                assert [job.payload[k] for k in ("subtotal_cents", "service_charge_cents", "tax_cents", "total_cents")] == [1580, 158, 156, 1894]
        assert len(self.session.exec(select(models.Product).where(models.Product.tenant_id == tenant.id)).all()) == 1
        assert "Daily special" not in self.client.get(f"/menu/{self.token}", params={"qr_access": self.qr}).text

    def test_open_items_are_staff_only_and_cannot_override_a_catalog_price(self):
        item = {"source": "open_item", "name": "Special", "quantity": 1, "price_cents": 100}
        body = {"items": [item], "table_id": self.table_id}
        assert self.client.post("/orders/staff", json=body).status_code in (401, 403)
        for line in (item, {**item, "product_id": self.product_id}):
            result = self.client.post(f"/menu/{self.token}/order", json={"qr_access": self.qr, "items": [line]})
            assert result.status_code == 422, result.text
        for invalid in ({"name": "  "}, {"name": "A\nB"}, {"name": "x"*81}, {"price_cents": -1},
                        {"price_cents": 0}, {"price_cents": 1.5}, {"quantity": 0}, {"product_id": self.product_id}):
            rejected = self.client.post("/orders/staff", headers=self.headers, json={
                **body, "items": [{**item, **invalid}],
            })
            assert rejected.status_code == 422, rejected.text
        result = self.client.post("/orders/staff", headers=self.headers, json={
            **body, "items": [item, {**item, "name": "Second"}, {**item, "price_cents": 150},
                              {"product_id": self.product_id, "quantity": 1}],
        })
        assert result.status_code == 200, result.text
        oid = result.json()["order_id"]
        assert self._take_cash(oid, 1630).status_code == 200
        assert len(self._prep_jobs(oid)) == 4

    def test_unavailable_item_rejects_whole_stale_cart_for_guest_and_staff(self):
        product = self.session.get(models.Product, self.product_id)
        available = models.Product(tenant_id=product.tenant_id, name="Still available", price_cents=500)
        self.session.add(available)
        product.available_until = datetime.now(timezone.utc).date() - timedelta(days=2)
        self.session.commit()
        items = [{"product_id": pid, "quantity": 1, "source": "product"}
                 for pid in (available.id, self.product_id)]
        for staff in (False, True):
            with self.subTest(staff=staff):
                if staff:
                    response = self.client.post("/orders/staff", headers=self.headers, json={
                        "table_id": self.table_id, "items": items,
                    })
                else:
                    response = self.client.post(f"/menu/{self.token}/order", json={
                        "qr_access": self.qr, "table_session_started_at": self.visit, "items": items,
                    })
                self.assertEqual(response.status_code, 409, response.text)
                self.assertIn("QA ramen", response.json()["detail"]["message"])
                self.session.rollback()  # Request-scoped DB session closes on error in production.
                self.assertIsNone(self.session.get(models.Table, self.table_id).active_order_id)
                self.assertIsNone(self.session.exec(select(models.Order).where(
                    models.Order.table_id == self.table_id)).first())

    def test_inactive_or_temporarily_hidden_catalog_items_cannot_be_submitted(self):
        product = self.session.get(models.Product, self.product_id)
        catalog = models.ProductCatalog(name="Catalog ramen", normalized_name="qa " + uuid4().hex)
        self.session.add(catalog)
        self.session.flush()
        entry = models.TenantProduct(
            tenant_id=product.tenant_id, catalog_id=catalog.id, name="QA ramen",
            product_id=product.id, price_cents=1280, is_active=False,
        )
        self.session.add(entry)
        self.session.commit()
        body = {"qr_access": self.qr, "table_session_started_at": self.visit,
                "items": [{"product_id": entry.id, "source": "tenant_product", "quantity": 1}]}

        def reject():
            self.session.commit()
            result = self.client.post(f"/menu/{self.token}/order", json=body)
            self.assertEqual(result.status_code, 409, result.text)
            self.assertEqual(result.json()["detail"]["code"], "MENU_PRICE_CHANGED")
            self.session.rollback()

        reject()
        entry.is_active = True
        entry.available_from = datetime.now(timezone.utc).date() + timedelta(days=2)
        reject()
        entry.available_from = None
        product.available_until = datetime.now(timezone.utc).date() - timedelta(days=2)
        entry.name = "Renamed ramen"
        reject()
        entry.product_id = None
        entry.name = "  QA RAMEN "
        reject()
        product.available_until = None
        entry.product_id = product.id
        self.session.commit()
        accepted = self.client.post(f"/menu/{self.token}/order", json=body)
        self.assertEqual(accepted.status_code, 200, accepted.text)

    def test_old_visit_and_missing_visit_cannot_place_orders(self):
        self.assertEqual(self.client.post(f"/tables/{self.table_id}/close", headers=self.headers).status_code, 200)
        self.assertEqual(self.client.post(f"/tables/{self.table_id}/activate", headers=self.headers).status_code, 200)
        for marker in (None, self.visit):
            r = self.client.post(f"/menu/{self.token}/order", json={
                "qr_access": self.qr, "table_session_started_at": marker,
                "items": [{"product_id": self.product_id, "quantity": 1}],
            })
            self.assertEqual(r.status_code, 409)
            self.assertEqual(r.json()["detail"]["code"], "TABLE_VISIT_CHANGED")
        self.visit = self.client.get(f"/menu/{self.token}", params={"qr_access": self.qr}).json()["table_session_started_at"]
        self.assertTrue(self._draft())

    def test_stale_or_missing_total_never_settles_counter_bill(self):
        self._set_online_payment(False)
        oid = self._draft()
        self.assertEqual(self._request_counter_payment(oid).status_code, 200)
        for method in ("cash", "card_terminal"):
            for opts in ({}, {"expected_total_cents": 500}):
                result = self.client.put(f"/orders/{oid}/mark-paid", headers=self.headers,
                                         json={"payment_method": method, **opts})
                self.assertEqual(result.status_code, 409)
                self.assertEqual(len(self._all_print_jobs(oid)), 3)
                self.assertIsNone(self.session.get(models.Order, oid, populate_existing=True).paid_at)
        self.assertEqual(self._take_cash(oid).status_code, 200)

    def _set_online_payment(self, enabled):
        result = self.client.put("/tenant/service-settings/customer-online-payment",
                                 headers=self.headers, json={"enabled": enabled})
        self.assertEqual(result.status_code, 200, result.text)

    def _request_counter_payment(self, order_id, qr=True, owner=None):
        return self.client.post(f"/menu/{self.token}/order/{order_id}/request-payment", json={
            "payment_method": "card_terminal", **({"qr_access": self.qr} if qr else {}), "session_id": owner,
        })

    def _checkout(self, order_id, access=True, refresh=False):
        return self.client.post(f"/orders/{order_id}/create-hitpay-payment-request",
                                params={"table_token": self.token},
                                json={"qr_access": self.qr, "refresh_link": refresh} if access else {})

    def _confirm(self, order_id):
        return self.client.post(f"/orders/{order_id}/confirm-hitpay-payment", params={"table_token": self.token})

    def _provider_payment(self, order_id):
        return {"id": "req-paid-first", "status": "completed", "amount": "25.60",
                "reference_number": f"pos-order-{order_id}", "currency": "SGD",
                "payments": [{"id": "charge-paid-first", "status": "succeeded", "amount": "25.60", "currency": "SGD"}]}

    def _permanent_qr(self):
        self.enterContext(patch.object(main, "is_morinaga", return_value=True))
        table = self.session.get(models.Table, self.table_id)
        table.is_active = False
        table.activated_at = datetime.now(timezone.utc) - timedelta(days=3)
        self.session.commit()
        return f"/menu/{self.token}"

    def test_menu_limit_separates_tables_on_shared_wifi_without_storing_qr(self):
        def key(token):
            return rate_limits.table_menu_key(Request({
                "type": "http", "path": "/menu/" + token, "headers": [],
                "path_params": {"table_token": token}, "client": ("192.0.2.1", 1234),
            }))
        self.assertEqual(key("private-token"), key("private-token"))
        self.assertNotEqual(key("private-token"), key("other-token"))
        self.assertNotIn("private-token", key("private-token"))

    def test_current_order_readers_on_shared_wifi_have_separate_private_keys(self):
        def reader(query):
            return rate_limits.current_order_reader_key(Request({
                "type": "http", "path": "/menu/shared/order", "headers": [],
                "client": ("192.0.2.1", 1234), "query_string": query,
            }))

        first = reader(b"session_id=first-phone")
        self.assertNotIn("first-phone", first)
        self.assertNotEqual(first, reader(b"session_id=second-phone"))
        self.assertEqual(first, reader(b"session_id=first-phone&other=1"))
        self.assertEqual(reader(b""), reader(b"session_id="))

    def test_always_open_two_phones_same_table_no_shared_checkout_or_manual_close(self):
        menu = self._permanent_qr()
        view = self.client.get(menu, params={"qr_access": self.qr}).json()
        self.assertTrue(view["table_is_active"] and view["always_open"])
        self.assertIsNone(view["active_order_id"])
        self.assertFalse(self.session.get(models.Table, self.table_id, populate_existing=True).is_active)
        first = self._draft(owner="first")
        table = self.session.get(models.Table, self.table_id, populate_existing=True)
        table.activated_at = datetime.now(timezone.utc) - timedelta(days=3)
        self.session.commit()
        self.assertEqual(self.client.get(menu, params={"qr_access": self.qr}).status_code, 200)
        second = self._draft("second", owner="second")
        for owner, expected in [("first", first), ("second", second), ("other", None)]:
            response = self.client.get(menu + "/order", params={"qr_access": self.qr, "session_id": owner})
            self.assertEqual((response.json()["order"] or {}).get("id"), expected)
        self.assertEqual(self.client.delete(f"{menu}/order/{first}", params={
            "session_id": "second", "qr_access": self.qr}).status_code, 403)
        self.assertEqual(self.client.post(f"/orders/{first}/create-hitpay-payment-request",
            params={"table_token": self.token}, json={"session_id": "second", "qr_access": self.qr}).status_code, 403)
        for op in ("close", "release-empty"):
            self.assertEqual(self.client.post(f"/tables/{self.table_id}/{op}", headers=self.headers).status_code, 409)
        self.assertEqual(self.client.post(f"/tables/{self.table_id}/serve", headers=self.headers, json=[first]).status_code, 409)
        for owner, oid in [("second", second), ("first", first)]:
            self.assertEqual(self.client.delete(f"{menu}/order/{oid}", params={
                "session_id": owner, "qr_access": self.qr}).status_code, 200)
        self.assertFalse(self.session.get(models.Table, self.table_id, populate_existing=True).is_active)
        self.assertTrue(self.client.get(menu, params={"qr_access": self.qr}).json()["table_is_active"])

    def _printed_round(self):
        self._permanent_qr()
        self.enterContext(patch("app.printing_service.is_morinaga", return_value=True))
        oid = self._draft(staff=True)
        result = self._take_cash(oid)
        self.assertEqual(result.status_code, 200, result.text)
        slip, = self._prep_jobs(oid)
        slip.status = models.PrintJobStatus.completed
        slip.completed_at = datetime.now(timezone.utc)
        self.session.commit()
        return oid, slip, slip.completed_at + timedelta(minutes=30)

    def _sweep(self, now):
        ids = main._auto_serve_table(self.session, self.table_id, main.settings.paid_first_tenant_id, now)
        self.session.commit()
        return ids

    def test_auto_serve_waits_for_print_and_preserves_receipts_and_next_visit(self):
        oid, slip, due = self._printed_round()
        before = {j.id: j.payload for j in self._all_print_jobs(oid)}
        self.assertEqual(self._sweep(due - timedelta(seconds=1)), [])
        self.assertIn(oid, self._kitchen_ids())
        self.assertEqual(self._sweep(due), [oid])
        self.assertEqual(self._sweep(due + timedelta(days=1)), [])
        self.assertNotIn(oid, self._kitchen_ids())
        order = self.session.get(models.Order, oid)
        self.assertIsNotNone(order.paid_at)
        self.assertEqual(order.status, models.OrderStatus.paid)
        self.assertIsNone(order.items[0].delivered_by_user_id)
        self.assertEqual(before, {j.id: j.payload for j in self._all_print_jobs(oid)})
        self.assertFalse(self.session.get(models.Table, self.table_id).is_active)
        self.assertNotEqual(oid, self._draft("next", owner="next-phone"))

    def test_auto_serve_protects_missing_failed_held_and_slow_second_printer(self):
        oid, slip, due = self._printed_round()
        slip.job_type = "customer_receipt"
        self.session.commit()
        self.assertEqual(self._sweep(due), [])
        slip.job_type = "kitchen_receipt"
        other = models.PrintJob(tenant_id=slip.tenant_id, order_id=oid, job_type="bar_receipt",
                                dedupe_key=str(uuid4()), payload=slip.payload)
        self.session.add(other)
        for state in models.PrintJobStatus:
            other.status = state
            self.session.commit()
            self.assertEqual(self._sweep(due), [])
        other.status = models.PrintJobStatus.completed
        other.completed_at = slip.completed_at + timedelta(minutes=10)
        self.session.commit()
        self.assertEqual(self._sweep(due), [])
        other.held_for_review = True
        self.session.commit()
        self.assertEqual(self._sweep(due + timedelta(minutes=10)), [])
        other.held_for_review = False
        self.session.commit()
        self.assertEqual(self._sweep(due + timedelta(minutes=10)), [oid])

    def test_auto_serve_keeps_concurrent_unpaid_phone_and_hides_old_paid_round(self):
        oid, _, due = self._printed_round()
        phone = self._draft("next", owner="phone")
        self.assertEqual(self._sweep(due), [oid])
        table = self.session.get(models.Table, self.table_id)
        self.assertTrue(table.is_active)
        self.assertEqual(table.active_order_id, phone)
        rows = self.client.get("/orders", headers=self.headers).json()
        current = {o["id"] for o in rows if o["is_current_table_session"]}
        self.assertEqual(current, {phone})
        tables = self.client.get("/tables/with-status", headers=self.headers).json()
        self.assertEqual(tables[0]["payment_summary"]["order_ids"], [phone])
        self.assertFalse(self._all_print_jobs(phone))
        self.assertIsNone(self.session.get(models.Order, phone).paid_at)

    def test_auto_serve_skips_preparing_recent_activity_and_other_tenants(self):
        oid, _, due = self._printed_round()
        item = self.session.get(models.Order, oid).items[0]
        item.status = models.OrderItemStatus.preparing
        self.session.commit()
        self.assertEqual(self._sweep(due + timedelta(hours=1)), [])
        item.status = models.OrderItemStatus.ready
        item.status_updated_at = due - timedelta(minutes=1)
        self.session.commit()
        self.assertEqual(self._sweep(due), [])
        with patch.object(main, "is_morinaga", return_value=False):
            self.assertEqual(self._sweep(due + timedelta(hours=1)), [])
        self.assertEqual(self._sweep(due + timedelta(minutes=29)), [oid])

    def test_auto_serve_does_not_finish_a_seated_reservation(self):
        oid, slip, due = self._printed_round()
        booking = models.Reservation(tenant_id=slip.tenant_id, table_id=self.table_id, party_size=2,
            customer_name="QA", customer_phone="00000000", reservation_date=due.date(),
            reservation_time=due.time(), status=models.ReservationStatus.seated)
        self.session.add(booking)
        self.session.commit()
        self.assertEqual(self._sweep(due), [oid])
        self.assertEqual(booking.status, models.ReservationStatus.seated)
        self.assertEqual(booking.table_id, self.table_id)
        self.assertIsNone(self.session.get(models.Table, self.table_id).active_order_id)

    def test_back_from_hitpay_replace_is_atomic_retry_safe_and_preserves_late_payment(self):
        menu = self._permanent_qr()
        owner = {"session_id": "phone", "qr_access": self.qr}
        url = menu + "/order"
        original = self._draft(owner="phone")
        with patch.object(main, "_hitpay_create_payment_request", return_value={"id": "req-paid-first", "url": HOSTED_URL}):
            result = self.client.post(f"/orders/{original}/create-hitpay-payment-request",
                                      params={"table_token": self.token}, json=owner)
            self.assertEqual(result.status_code, 200, result.text)
        view = self.client.get(url, params=owner).json()["order"]
        data = {**owner, "idempotency_key": "revised", "notes": "omit", "replace_order_id": original,
                "replace_revision": view["revision"], "items": [{"product_id": self.product_id, "quantity": 3, "notes": "omit"}]}
        self.assertEqual(self.client.post(url, json={**data, "replace_revision": "old"}).status_code, 409)
        self.assertGreaterEqual(self.client.post(url, json={**data, "items": [{"product_id": -100, "quantity": 1}]}).status_code, 400)
        self.session.rollback()  # The test shares a session; dispose the failed request as FastAPI does.
        self.assertEqual(self.client.get(url, params=owner).json()["order"]["id"], original)
        with patch.object(main, "_close_archived_hitpay_link") as cleanup:
            response = self.client.post(url, json=data)
            self.assertEqual(response.status_code, 200, response.text)
            replacement = response.json()["order_id"]
            self.assertNotEqual(replacement, original)
            self.assertEqual(self.client.post(url, json=data).json()["order_id"], replacement)
            cleanup.assert_called_once()
        saved = self.client.get(url, params=owner).json()["order"]
        self.assertEqual(saved["total_cents"], 3840)
        self.assertFalse(saved["notes"] or saved["items"][0]["notes"])
        self.assertEqual(self.client.post(url, json={**data, "idempotency_key": "stale-tab"}).status_code, 409)
        with patch.object(main, "_hitpay_retrieve_payment_request", return_value=self._provider_payment(original)):
            self.assertEqual(self._confirm(original).status_code, 409)
        self.session.expire_all()
        self.assertTrue(self.session.get(models.RetiredHitPayCheckout, f"pos-order-{original}").verified_paid_at)
        self.assertFalse(self._all_print_jobs(original) or self._all_print_jobs(replacement))
        self.assertIsNone(self.session.get(models.Order, replacement).paid_at)

    def test_staff_removes_abandoned_checkout_without_provider_response(self):
        menu = self._permanent_qr()
        first = self._draft(owner="phone")
        owner = {"session_id": "phone", "qr_access": self.qr}
        with patch.object(main, "_hitpay_create_payment_request", return_value={"id": "req-paid-first", "url": HOSTED_URL}):
            self.assertEqual(self.client.post(f"/orders/{first}/create-hitpay-payment-request",
                params={"table_token": self.token}, json=owner).status_code, 200)
        item = self.client.get(menu + "/order", params=owner).json()["order"]["items"][0]["id"]
        with patch.object(main, "_hitpay_retrieve_payment_request", side_effect=requests.Timeout):
            result = self.client.delete(f"/orders/{first}/items/{item}", headers=self.headers)
        self.assertEqual(result.status_code, 200, result.text)
        self.assertIsNone(self.client.get(menu + "/order", params=owner).json()["order"])
        self.assertFalse(self._all_print_jobs(first))
        self.assertNotEqual(first, self._draft("next", owner="phone"))

    def test_mor_d01_unpaid_qr_cannot_release_and_no_public_cashier_fallback(self):
        order_id = self._draft()
        self.assertNotIn(order_id, self._kitchen_ids())
        self.assertEqual(self._prep_jobs(order_id), [])
        current = self.client.get(f"/menu/{self.token}/order", params={"qr_access": self.qr}).json()
        self.assertTrue(current["order"]["payment_before_prep"])
        item_id = current["order"]["items"][0]["id"]
        rejected = self.client.put(f"/orders/{order_id}/items/{item_id}/status",
                                   json={"status": "preparing"}, headers=self.headers)
        self.assertEqual(rejected.status_code, 409, rejected.text)
        legacy = self.client.post(f"/menu/{self.token}/order/{order_id}/request-payment",
                                  json={"qr_access": self.qr, "payment_method": "card_terminal"})
        self.assertEqual(legacy.status_code, 409, legacy.text)
        for method in ("cash", "terminal", "hitpay"):
            rejected = self.client.put(f"/orders/{order_id}/mark-paid", headers=self.headers,
                                       json={"payment_method": method})
            self.assertEqual(rejected.status_code, 409, rejected.text)
        self.assertEqual(self._checkout(order_id, access=False).status_code, 403)
        self.assertEqual(self._all_print_jobs(order_id), [])

    def test_mor_d02_payment_releases_once_and_second_round_is_independent(self):
        first = self._draft(staff=True)
        self.assertNotIn(first, self._kitchen_ids())
        close = self.client.post(f"/tables/{self.table_id}/close", headers=self.headers)
        self.assertGreaterEqual(close.status_code, 400)
        paid = self._take_cash(first)
        self.assertEqual(paid.status_code, 200, paid.text)
        self.assertIn(first, self._kitchen_ids())
        self.assertEqual(len(self._prep_jobs(first)), 2)
        self.assertGreaterEqual(self._take_cash(first).status_code, 400)
        second = self._draft(key="round-2")
        self.assertNotEqual(first, second)
        self.assertNotIn(second, self._kitchen_ids())
        self.assertEqual(self._prep_jobs(second), [])
        self.assertEqual(self._take_cash(second).status_code, 409)
        self.assertEqual(len(self._prep_jobs(first)), 2)
        self.assertEqual(self._all_print_jobs(second), [])

    def test_catalog_drinks_share_the_drinks_cut_not_the_food_cut(self):
        fries = self.session.get(models.Product, self.product_id)
        tenant = self.session.get(models.Tenant, fries.tenant_id)
        tenant.name = "Morinaga Ramen Izakaya"
        self.enterContext(patch("app.printing_service.MORINAGA_TENANT_ID", tenant.id))
        fries.name, fries.category = "D1 French Fries", "Izakaya Menu"
        from app.printing_service import EPSON_STATION, XPRINTER_STATION
        self.session.add_all([models.KitchenStation(tenant_id=tenant.id, name=name)
                              for name in (EPSON_STATION, XPRINTER_STATION)])
        catalog = models.ProductCatalog(name="Cola", normalized_name=uuid4().hex, category="Drinks")
        tea = models.Product(tenant_id=tenant.id, name="Tea", category="Drinks", price_cents=200)
        self.session.add_all([catalog, tea])
        self.session.flush()
        cola = models.TenantProduct(tenant_id=tenant.id, catalog_id=catalog.id, name="Cola", price_cents=300)
        self.session.add(cola)
        self.session.commit()
        self._set_online_payment(False)
        result = self.client.post(f"/menu/{self.token}/order", json={
            "qr_access": self.qr, "table_session_started_at": self.visit, "session_id": "catalog-phone",
            "items": [{"source": "tenant_product", "product_id": cola.id, "quantity": 1},
                      {"source": "product", "product_id": fries.id, "quantity": 1},
                      {"source": "product", "product_id": tea.id, "quantity": 2}],
        })
        assert result.status_code == 200, result.text
        oid = result.json()["order_id"]
        assert self._request_counter_payment(oid, owner="catalog-phone").status_code == 200
        jobs = self._prep_jobs(oid)
        assert len(jobs) == 2
        assert {j.payload["station_name"]: [i["name"] for i in j.payload["items"]] for j in jobs} == {
            "FRIED FOOD": ["D1 French Fries"], "DRINKS": ["Cola", "Tea"],
        }

    def test_morinaga_quick_bites_station_and_mixed_order_tickets(self):
        from app.printing_service import EPSON_STATION, XPRINTER_STATION

        ramen = self.session.get(models.Product, self.product_id)
        tenant = self.session.get(models.Tenant, ramen.tenant_id)
        tenant.name = "Morinaga Ramen Izakaya"
        self.enterContext(patch("app.printing_service.MORINAGA_TENANT_ID", tenant.id))
        ramen.category = "Ramen"
        epson, xp = [models.KitchenStation(tenant_id=tenant.id, name=name)
                     for name in (EPSON_STATION, XPRINTER_STATION)]
        self.session.add_all([epson, xp])
        self.session.flush()
        sides = [models.Product(tenant_id=tenant.id, name=f"A{i} Side", category="Quick Bites",
                                price_cents=100, kitchen_station_id=epson.id) for i in range(1, 17)]
        tea = models.Product(tenant_id=tenant.id, name="A1 Tea", category="Drinks",
                             price_cents=200, kitchen_station_id=epson.id)
        self.session.add_all([*sides, tea])
        self.session.commit()
        xp_codes = {1, 2, 3, 4, 5, 6, 7, 8, 11, 13, 16}
        sql = (Path(__file__).resolve().parents[1] / "migrations" /
               "20270102180000_morinaga_quick_bites_printer.sql").read_text(encoding="utf-8")
        for count in (11, 0):
            assert self.session.execute(text(sql.replace("t.id = 3", f"t.id = {tenant.id}"))).rowcount == count
            self.session.commit()
        assert tea.kitchen_station_id == epson.id
        for i, side in enumerate(sides, 1):
            assert side.kitchen_station_id == (xp.id if i in xp_codes else epson.id)

        self._set_online_payment(False)
        items = [{"source": "product", "product_id": p.id, "quantity": 1} for p in [tea, ramen, *sides]]
        for staff in (True, False):
            if staff:
                result = self.client.post("/orders/staff", headers=self.headers,
                                          json={"table_id": self.table_id, "items": items})
            else:
                result = self.client.post(f"/menu/{self.token}/order", json={
                    "qr_access": self.qr, "session_id": "sides", "table_session_started_at": self.visit,
                    "items": items,
                })
            assert result.status_code == 200, result.text
            oid = result.json()["order_id"]
            if staff:
                assert self._take_cash(oid, total=3080).status_code == 200
                # A stale local mapping must not undo the kitchen split for QR orders.
                sides[0].kitchen_station_id = epson.id
                self.session.commit()
            else:
                assert self._request_counter_payment(oid, owner="sides").status_code == 200
            jobs = self._prep_jobs(oid)
            assert len(jobs) == 3
            assert {(j.kitchen_station_id, j.payload["station_name"]):
                    [i["name"] for i in j.payload["items"]] for j in jobs} == {
                (xp.id, XPRINTER_STATION): [ramen.name] + [f"A{i} Side" for i in sorted(xp_codes)],
                (epson.id, "FRIED FOOD"): [f"A{i} Side" for i in (9, 10, 12, 14, 15)],
                (epson.id, "DRINKS"): ["A1 Tea"],
            }

    def test_morinaga_cutover_and_tablet_pairing(self):
        ramen = self.session.get(models.Product, self.product_id)
        tenant = self.session.get(models.Tenant, ramen.tenant_id)
        tenant.name = "Morinaga Ramen Izakaya"
        self.enterContext(patch("app.printing_service.MORINAGA_TENANT_ID", tenant.id))
        ramen.category = "Ramen"
        dry, food, drink = [
            models.Product(tenant_id=tenant.id, name=name, category=category, price_cents=1000)
            for name, category in [("T4", "Dry Noodle Menu"), ("C1", "Deep Fried Menu"), ("Tea", "Drinks")]
        ]
        old_xp, old_epson = [models.KitchenStation(tenant_id=tenant.id, name=name)
                            for name in ("Ramen — Printer 1", "Other Food & Drinks — Printer 2")]
        aburi, a16 = [
            models.Product(tenant_id=tenant.id, name=name, category=category, price_cents=800)
            for name, category in [("Aburi Chashu (Seared)", "Izakaya Menu"),
                                   ("A16 Aburi (Seared) Chashu (5 Slices)", "Quick Bites")]
        ]
        self.session.add_all([old_xp, old_epson, dry, food, drink, aburi, a16])
        self.session.commit()
        pair = "/printing/morinaga/pair"
        assert self.client.post(pair, headers=self.headers).status_code == 409
        legacy = self.client.post("/printing/agents", headers=self.headers, json={
            "name": "Ramen printer test", "kitchen_station_id": old_xp.id, "receives_customer_receipts": True,
        }).json()
        old = self._draft(key="before-move", staff=True)
        assert self._take_cash(old).status_code == 200
        for job in self._all_print_jobs(old):
            job.created_at = datetime(2026, 12, 16, 18, 40, tzinfo=timezone.utc)
            if job.job_type == "customer_receipt":
                job.status = models.PrintJobStatus.completed
        self.session.commit()
        # Exercise the actual SQL against the isolated test tenant, never live ID 3.
        path = Path(__file__).resolve().parents[1] / "migrations"
        sql = (path / "20261217033000_morinaga_printer_cutover.sql").read_text(encoding="utf-8")
        sql = sql.replace("id = 3", f"id = {tenant.id}")
        def migrate():
            for statement in MigrationRunner(path)._split_sql_statements(sql):
                self.session.execute(text(statement))
            self.session.commit()

        kitchen = self._prep_jobs(old)[0]
        kitchen.status = models.PrintJobStatus.leased
        kitchen.lease_expires_at = datetime.now(timezone.utc) + timedelta(minutes=2)
        self.session.commit()
        migrate()
        assert not kitchen.held_for_review and old_xp.name == "Ramen — Printer 1"
        assert self.session.get(models.PrinterAgent, legacy["id"]).active
        kitchen.status = models.PrintJobStatus.pending
        kitchen.lease_expires_at = None
        tenant.is_demo = True
        self.session.commit()
        migrate()
        assert not kitchen.held_for_review and old_xp.name == "Ramen — Printer 1"
        tenant.is_demo = False
        self.session.commit()
        migrate()
        assert [p.kitchen_station_id for p in (ramen, dry, food, drink)] == [
            old_xp.id, old_xp.id, old_epson.id, old_epson.id,
        ]
        assert aburi.kitchen_station_id == a16.kitchen_station_id == old_epson.id
        aburi_sql = (path / "20270102173000_morinaga_aburi_printer.sql").read_text(encoding="utf-8")
        for expected_changes in (2, 0):
            update = self.session.execute(text(aburi_sql.replace("t.id = 3", f"t.id = {tenant.id}")))
            assert update.rowcount == expected_changes
            self.session.commit()
        assert aburi.kitchen_station_id == a16.kitchen_station_id == old_xp.id
        assert food.kitchen_station_id == drink.kitchen_station_id == old_epson.id
        assert all(j.held_for_review == (j.job_type == "kitchen_receipt") for j in self._all_print_jobs(old))
        lease = "/printer-agent/jobs/lease?limit=10"
        assert self.client.post(lease, headers={"X-Printer-Agent-Token": legacy["token"]}).status_code == 401
        response = self.client.post(pair, headers=self.headers)
        assert response.status_code == 201, response.text
        agents = response.json()
        assert [(a["kitchen_station_id"], a["receives_customer_receipts"]) for a in agents] == [
            (old_epson.id, False), (old_xp.id, True),
        ]
        assert self.client.post(pair, headers=self.headers).status_code == 409
        assert self.client.post("/printing/agents", headers=self.headers, json={"name":"All"}).status_code == 409
        migrate()
        auth = [{"X-Printer-Agent-Token": a["token"]} for a in agents]
        for headers in auth:
            assert self.client.post(lease, headers=headers).json() == []
        # Simulate a newly added unmapped drink and a dry noodle with a stale mapping.
        drink.kitchen_station_id = None
        dry.kitchen_station_id = old_epson.id
        self.session.commit()
        lines = [{"product_id": p.id, "quantity": qty}
                 for p, qty in [(drink, 2), (ramen, 1), (dry, 1), (food, 1), (a16, 1)]]
        lines.append({"source": "open_item", "name": "Special", "quantity": 1, "price_cents": 500})
        result = self.client.post("/orders/staff", headers=self.headers, json={
            "table_id": self.table_id, "items": lines,
        })
        order_id = result.json()["order_id"]
        assert self.client.put(f"/orders/{order_id}/mark-paid", headers=self.headers, json={
            "payment_method": "card_terminal", "expected_total_cents": 6580,
        }).status_code == 200
        ramen_slip = [("QA ramen", 1), ("T4", 1), (a16.name, 1), ("Special", 1)]
        for index, expected in [(0, [[("C1", 1)], [("Tea", 2)]]), (1, [ramen_slip]),
                                (0, []), (1, ["Restaurant Copy", "Customer Copy"]), (1, []), (0, [])]:
            jobs = self.client.post(lease, headers=auth[index]).json()
            if expected and isinstance(expected[0], list):
                assert all(j["job_type"] == "kitchen_receipt" for j in jobs)
                assert [[(i["name"], i["quantity"]) for i in j["payload"]["items"]] for j in jobs] == expected
                if index == 0:
                    assert [j["payload"]["station_name"] for j in jobs] == ["FRIED FOOD", "DRINKS"]
            else:
                assert [j["payload"]["station_name"] for j in jobs] == expected
            for job in jobs:
                assert job["order_id"] == order_id
                assert self.client.post(f"/printer-agent/jobs/{job['id']}/complete", headers=auth[index],
                                        json={"lease_token": job["lease_token"]}).status_code == 200

        # The Xprinter must wait for both lanes, even on an Epson reconnect.
        self._set_online_payment(False)
        result = self.client.post(f"/menu/{self.token}/order", json={
            "qr_access": self.qr, "session_id": "mor-phone", "idempotency_key": "after-printer-change",
            "table_session_started_at": self.visit,
            "items": [{"product_id": p.id, "quantity": 1} for p in (ramen, dry, food, drink, aburi)],
        })
        counter_id = result.json()["order_id"]
        assert self._request_counter_payment(counter_id, owner="mor-phone").status_code == 200
        xp, = self.client.post(lease, headers=auth[1]).json()
        assert [i["name"] for i in xp["payload"]["items"]] == ["QA ramen", "T4", aburi.name]
        assert self.client.post(f"/printer-agent/jobs/{xp['id']}/complete", headers=auth[1],
                                json={"lease_token": xp["lease_token"]}).status_code == 200
        assert self.client.post(lease, headers=auth[1]).json() == []
        fried, epson = self.client.post(lease, headers=auth[0]).json()
        assert [i["name"] for i in fried["payload"]["items"]] == ["C1"]
        assert [i["name"] for i in epson["payload"]["items"]] == ["Tea"]
        assert self.client.post(f"/printer-agent/jobs/{fried['id']}/complete", headers=auth[0],
                                json={"lease_token": fried["lease_token"]}).status_code == 200
        assert self.client.post(lease, headers=auth[1]).json() == []
        assert self.client.post(f"/printer-agent/jobs/{epson['id']}/fail", headers=auth[0],
                                json={"lease_token": epson["lease_token"], "error": "Broken pipe"}).status_code == 200
        failed = self.session.get(models.PrintJob, epson["id"], populate_existing=True)
        assert failed.available_at - failed.failed_at == timedelta(seconds=1)
        assert self.client.post(lease, headers=auth[1]).json() == []
        failed.available_at = datetime.now(timezone.utc) - timedelta(seconds=1)
        self.session.commit()
        retry, = self.client.post(lease, headers=auth[0]).json()
        assert retry["id"] == epson["id"]
        assert self.client.post(lease, headers=auth[1]).json() == []
        assert self.client.post(f"/printer-agent/jobs/{retry['id']}/complete", headers=auth[0],
                                json={"lease_token": retry["lease_token"]}).status_code == 200
        bill, = self.client.post(lease, headers=auth[1]).json()
        assert bill["order_id"] == counter_id and bill["payload"]["receipt_type"] == "UNPAID BILL"
        payload = bill["payload"]
        assert payload["print_profile"] == "morinaga-unpaid-v1"
        assert payload["order_number"] == f"#{tenant.id}-{counter_id}"
        assert payload["order_source"] == "Table QR" and payload["payment_method"] is None
        assert payload["total_cents"] == 5080 and payload["items"][0]["unit_price_cents"] == 1280
        assert {"address", "registration", "phone", "logo_filename", "tax_rate_percent"} <= payload.keys()
        assert self.client.post(f"/printer-agent/jobs/{bill['id']}/complete", headers=auth[1],
                                json={"lease_token": bill["lease_token"]}).status_code == 200
        assert self._request_counter_payment(counter_id, owner="mor-phone").status_code == 200
        for headers in auth:
            assert self.client.post(lease, headers=headers).json() == []

    def test_terminal_noodles_reach_paired_ramen_agent_before_both_copies(self):
        ramen = self.session.get(models.Product, self.product_id)
        tenant = self.session.get(models.Tenant, ramen.tenant_id)
        tenant.name = "Morinaga Ramen Izakaya"
        self.enterContext(patch("app.printing_service.MORINAGA_TENANT_ID", tenant.id))
        kitchen, station = [models.KitchenStation(tenant_id=tenant.id, name=name)
                            for name in ("Kitchen", "Ramen — Printer 1")]
        self.session.add_all([kitchen, station])
        self.session.flush()
        tenant.default_kitchen_station_id = kitchen.id
        ramen.category = "Ramen"
        dry = models.Product(tenant_id=tenant.id, category="Dry Noodle Menu",
                             name="T4 Spicy Mapo Style Tsukemen", price_cents=1480)
        token = uuid4().hex
        agent = models.PrinterAgent(
            tenant_id=tenant.id, name="Ramen printer test", kitchen_station_id=station.id,
            receives_customer_receipts=True, token_hash=hashlib.sha256(token.encode()).hexdigest(),
        )
        self.session.add_all([dry, agent])
        self.session.commit()
        # A staged agent that has never connected must not divert kitchen traffic.
        old = self._draft(key="before-pairing", staff=True)
        self.assertEqual(self._take_cash(old).status_code, 200)
        self.assertEqual([j.kitchen_station_id for j in self._prep_jobs(old)], [kitchen.id])
        agent.last_seen_at = datetime.now(timezone.utc)
        self.session.commit()
        result = self.client.post("/orders/staff", headers=self.headers, json={
            "table_id": self.table_id, "items": [
                {"product_id": ramen.id, "quantity": 1}, {"product_id": dry.id, "quantity": 1},
            ],
        })
        self.assertEqual(result.status_code, 200, result.text)
        order_id = result.json()["order_id"]
        result = self.client.put(f"/orders/{order_id}/mark-paid", headers=self.headers, json={
            "payment_method": "card_terminal", "expected_total_cents": 2760,
        })
        self.assertEqual(result.status_code, 200, result.text)
        headers = {"X-Printer-Agent-Token": token}
        for expected in ([station.name], ["Restaurant Copy", "Customer Copy"], []):
            result = self.client.post("/printer-agent/jobs/lease?limit=5", headers=headers)
            self.assertEqual(result.status_code, 200, result.text)
            self.assertEqual([j["payload"]["station_name"] for j in result.json()], expected)
            for job in result.json():
                self.assertEqual(job["order_id"], order_id)
                done = self.client.post(f"/printer-agent/jobs/{job['id']}/complete",
                                        headers=headers, json={"lease_token": job["lease_token"]})
                self.assertEqual(done.status_code, 200, done.text)
        self.assertEqual([j.attempts for j in self._prep_jobs(old)], [0])

    def test_five_units_two_printers_then_restaurant_and_customer_copies(self):
        tenant = self.session.get(models.Tenant, self.session.get(models.Table, self.table_id).tenant_id)
        tenant.name = "Morinaga Ramen Izakaya"
        self.enterContext(patch("app.printing_service.MORINAGA_TENANT_ID", tenant.id))
        stations = [models.KitchenStation(tenant_id=tenant.id, name=name, display_route="kitchen")
                    for name in ("Ramen", "Other")]
        self.session.add_all(stations)
        self.session.flush()
        ramen = self.session.get(models.Product, self.product_id)
        ramen.kitchen_station_id = stations[0].id
        other = models.Product(tenant_id=tenant.id, name="C1 Deep Fried Chicken", price_cents=600,
                               kitchen_station_id=stations[1].id)
        self.session.add(other)
        tokens = [uuid4().hex, uuid4().hex]
        for index, station in enumerate(stations):
            self.session.add(models.PrinterAgent(
                tenant_id=tenant.id, name=station.name, kitchen_station_id=station.id,
                receives_customer_receipts=index == 1,
                token_hash=hashlib.sha256(tokens[index].encode()).hexdigest(),
            ))
        self.session.commit()
        response = self.client.post("/orders/staff", headers=self.headers, json={
            "table_id": self.table_id, "items": [
                {"product_id": ramen.id, "quantity": 2, "notes": "No onions"},
                {"product_id": other.id, "quantity": 3},
            ],
        })
        self.assertEqual(response.status_code, 200, response.text)
        order_id = response.json()["order_id"]
        self.assertEqual(self._all_print_jobs(order_id), [])
        self.assertEqual(self._take_cash(order_id, 4360).status_code, 200)
        self.assertEqual(len(self._all_print_jobs(order_id)), 4)

        def lease(index):
            result = self.client.post("/printer-agent/jobs/lease?limit=5",
                                      headers={"X-Printer-Agent-Token": tokens[index]})
            self.assertEqual(result.status_code, 200, result.text)
            return result.json()

        def complete(index, job):
            result = self.client.post(f"/printer-agent/jobs/{job['id']}/complete",
                                      headers={"X-Printer-Agent-Token": tokens[index]},
                                      json={"lease_token": job["lease_token"]})
            self.assertEqual(result.status_code, 200, result.text)

        for index, count in ((1, 3), (0, 2)):
            jobs = lease(index)
            self.assertEqual(len(jobs), 1)
            for job in jobs:
                payload = job["payload"]
                self.assertEqual(payload["print_profile"], "morinaga-v1")
                self.assertEqual(payload["order_number"], f"#{tenant.id}-{order_id}")
                self.assertEqual(len(payload["items"]), 1)
                self.assertEqual(payload["items"][0]["quantity"], count)
                if index == 0:
                    self.assertEqual(payload["items"][0]["notes"], "No onions")
                self.assertEqual(lease(1), [])
                complete(index, job)
        copies = lease(1)
        self.assertEqual([j["payload"]["station_name"] for j in copies], ["Restaurant Copy", "Customer Copy"])
        for job in copies:
            self.assertEqual(job["payload"]["total_cents"], 4360)
            self.assertEqual(sum(i["quantity"] for i in job["payload"]["items"]), 5)
            complete(1, job)
        self.assertEqual(lease(1), [])
        self.assertEqual(lease(0), [])

    def test_atomic_counter_checkout_requires_qr_key_and_counter_mode(self):
        path = self._permanent_qr() + "/order"
        data = {"items": [{"product_id": self.product_id, "quantity": 2}],
                "session_id": "diner", "idempotency_key": "dinner-1",
                "qr_access": self.qr, "counter_checkout": True}
        self.assertEqual(self.client.post(path, json=data).status_code, 409)
        self._set_online_payment(False)
        for field, status in (("qr_access", 403), ("idempotency_key", 409)):
            self.assertEqual(self.client.post(path, json={**data, field: None}).status_code, status)
        with patch.object(main, "publish_order_update") as publish:
            result = self.client.post(path, json=data)
            self.assertEqual(result.status_code, 200, result.text)
            oid = result.json()["order_id"]
            self.assertTrue(result.json()["counter_checkout"])
            again = self.client.post(path, json=data).json()
            self.assertTrue(again["duplicate"] and again["counter_checkout"])
            self.assertEqual(again["order_id"], oid)
            publish.assert_called_once()
        self.assertEqual(len(self._prep_jobs(oid)), 2)
        self.assertEqual(len(self._all_print_jobs(oid)), 3)
        self.assertIsNone(self.session.get(models.Order, oid).paid_at)
        self.assertEqual(self._take_cash(oid).status_code, 200)
        self.assertEqual(len(self._all_print_jobs(oid)), 5)

    def test_counter_bill_failure_rolls_back_order_and_kitchen_tickets(self):
        path = self._permanent_qr() + "/order"
        self._set_online_payment(False)
        data = {"items": [{"product_id": self.product_id, "quantity": 1}],
                "session_id": "diner", "idempotency_key": "retry-dinner",
                "qr_access": self.qr, "counter_checkout": True}
        with patch.object(main, "enqueue_customer_receipt", return_value=None):
            self.assertEqual(self.client.post(path, json=data).status_code, 409)
        self.session.rollback()
        self.assertFalse(self.session.exec(select(models.Order).where(models.Order.table_id == self.table_id)).all())
        response = self.client.post(path, json=data)
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(len(self._all_print_jobs(response.json()["order_id"])), 2)

    def test_toggle_off_releases_kitchen_at_counter_checkout_and_only_copies_at_staff_payment(self):
        self._set_online_payment(False)
        order_id = self._draft()
        self.assertEqual(self._request_counter_payment(order_id, qr=False).status_code, 403)
        self.assertEqual(self._checkout(order_id).status_code, 403)
        self.assertEqual(self._take_cash(order_id).status_code, 409)
        self.assertEqual(self._all_print_jobs(order_id), [])
        with patch.object(main, "publish_order_update") as publish:
            for _ in range(2):
                counter = self._request_counter_payment(order_id)
                self.assertEqual(counter.status_code, 200, counter.text)
            publish.assert_called_once()
            self.assertEqual(publish.call_args.args[1]["type"], "payment_requested")
        current = self.client.get(f"/menu/{self.token}/order", params={"qr_access": self.qr}).json()["order"]
        self.assertTrue(current["counter_payment_requested"])
        orders = self.client.get("/orders", headers=self.headers).json()
        bill = next(o for o in orders if o["id"] == order_id)
        self.assertTrue(bill["counter_payment_requested"])
        self.assertFalse(bill["requires_hitpay"])
        self.assertIn(order_id, self._kitchen_ids())
        prep = self._prep_jobs(order_id)
        self.assertEqual(len(prep), 2)
        jobs = [j for j in self._all_print_jobs(order_id) if j.job_type == "customer_receipt"]
        self.assertEqual(len(jobs), 1)
        self.assertTrue(all(j.id < jobs[0].id for j in prep))
        self.assertEqual(jobs[0].job_type, "customer_receipt")
        self.assertIsNone(jobs[0].kitchen_station_id)
        self.assertEqual(jobs[0].payload["receipt_type"], "UNPAID BILL")
        self.assertEqual(jobs[0].payload["station_name"], "AMOUNT DUE: SGD 25.60")
        self.assertEqual(jobs[0].payload["total_cents"], bill["total_cents"])
        self.assertIsNone(jobs[0].payload["payment_method"])
        self.assertIsNone(self.session.get(models.Order, order_id, populate_existing=True).paid_at)
        self._set_online_payment(True)
        self.assertEqual(self._checkout(order_id).status_code, 409)
        unauthorized = self.client.put(f"/orders/{order_id}/mark-paid", json={"payment_method": "terminal"})
        self.assertGreaterEqual(unauthorized.status_code, 400)
        paid = self.client.put(f"/orders/{order_id}/mark-paid", headers=self.headers,
                               json={"payment_method": "terminal", "expected_total_cents": 2560})
        self.assertEqual(paid.status_code, 200, paid.text)
        self.assertGreaterEqual(self._take_cash(order_id).status_code, 400)
        self.assertIn(order_id, self._kitchen_ids())
        self.assertEqual(len(self._prep_jobs(order_id)), 2)
        copies = [j.payload["receipt_type"] for j in self._all_print_jobs(order_id) if j.job_type == "customer_receipt"]
        self.assertCountEqual(copies, ["UNPAID BILL", "CUSTOMER RECEIPT", "CUSTOMER RECEIPT"])
        self._assert_paid_copies(order_id, "terminal")
        second = self._draft(key="round-after-toggle-on")
        self.assertEqual(self._request_counter_payment(second).status_code, 409)
        self.assertEqual(self._take_cash(second).status_code, 409)

    def _counter_round(self, key):
        oid = self._draft(key=key, owner=key)
        response = self._request_counter_payment(oid, owner=key)
        assert response.status_code == 200, response.text
        return oid

    def _combined_body(self, ids, method="cash"):
        return {"payment_method": method, "checkout_id": str(uuid4()),
                "expected_total_cents": len(ids) * 2560,
                "orders": [{"order_id": oid, "total_cents": 2560} for oid in ids]}

    def test_combined_counter_one_tender_replay_and_later_round(self):
        self._permanent_qr()
        self._set_online_payment(False)
        ids = [self._counter_round(key) for key in ("guest-a", "guest-b", "guest-c")]
        body = self._combined_body(ids, "card_terminal")
        url = f"/tables/{self.table_id}/counter-payment"
        later = self._counter_round("guest-d")
        for replay in (False, True):
            response = self.client.put(url, json=body, headers=self.headers)
            assert response.status_code == 200, response.text
            assert bool(response.json().get("duplicate")) == replay
            assert response.json()["total_cents"] == 7680
        assert self.client.put(url, json=self._combined_body(ids), headers=self.headers).status_code == 409
        self.session.expire_all()
        parts = [self.session.get(models.Order, oid) for oid in ids]
        assert len({o.paid_at for o in parts}) == 1
        assert all(o.paid_at and o.counter_payment_group == body["checkout_id"] and
                   o.payment_method == "terminal" and o.refund_basis["paid_cents"] == 2560 for o in parts)
        assert not self.session.get(models.Order, later).paid_at
        jobs = [j.payload for oid in ids for j in self._all_print_jobs(oid)]
        assert sum(j["receipt_type"] == "KITCHEN" for j in jobs) == 6
        copies = [j for j in jobs if j["receipt_type"] == "CUSTOMER RECEIPT"]
        assert len(copies) == 2 and {j["station_name"] for j in copies} == {"Customer Copy", "Restaurant Copy"}
        assert all(j["total_cents"] == 7680 and j["order_ids"] == ids and len(j["items"]) == 3 for j in copies)

    def test_combined_counter_rejects_mixed_stale_and_double_paid_bills_atomically(self):
        self._permanent_qr()
        self._set_online_payment(False)
        first, second = self._counter_round("one"), self._counter_round("two")
        held = self._hold(self._hold_body())["order_id"]
        self._set_online_payment(True)
        online = self._draft(key="online", owner="phone")
        url = f"/tables/{self.table_id}/counter-payment"
        body = self._combined_body([first, second])
        assert self.client.put(url, json=body).status_code in (401, 403)
        for bad in (self._combined_body([first, first]), self._combined_body([first, held]),
                    self._combined_body([first, online]), self._combined_body([first, 99999999]),
                    {**body, "expected_total_cents": 1234},
                    {**body, "orders": [{"order_id": first, "total_cents": 2561}, {"order_id": second, "total_cents": 2559}]}):
            assert self.client.put(url, json=bad, headers=self.headers).status_code == 409
        assert self.client.put(url, json={**body, "payment_method": "hitpay"}, headers=self.headers).status_code == 422
        assert self._take_cash(second).status_code == 200
        assert self.client.put(url, json=body, headers=self.headers).status_code == 409
        assert not self.session.get(models.Order, first, populate_existing=True).paid_at
        assert len(self._all_print_jobs(first)) == 3

    def test_combined_counter_rejects_another_table_and_rolls_back_missing_receipt(self):
        self._permanent_qr()
        self._set_online_payment(False)
        first, second = self._counter_round("one"), self._counter_round("two")
        url = f"/tables/{self.table_id}/counter-payment"
        body = self._combined_body([first, second])
        table = self.session.get(models.Table, self.table_id)
        other = models.Table(name="Other", tenant_id=table.tenant_id, floor_id=table.floor_id, is_active=True)
        self.session.add(other)
        self.session.flush()
        order = self.session.get(models.Order, second)
        order.table_id = other.id
        self.session.commit()
        assert self.client.put(url, json=body, headers=self.headers).status_code == 409
        order.table_id = self.table_id
        self.session.commit()
        with patch.object(main, "enqueue_customer_receipt", return_value=None):
            assert self.client.put(url, json=body, headers=self.headers).status_code == 409
        self.session.expire_all()
        for oid in (first, second):
            order = self.session.get(models.Order, oid)
            assert not order.paid_at and not order.counter_payment_group and not order.refund_basis
            assert len(self._all_print_jobs(oid)) == 3

    def test_permanent_qr_counter_rounds_are_independent_until_staff_tallies(self):
        menu = self._permanent_qr()
        self._set_online_payment(False)
        first = self._draft(owner="phone")
        self.assertEqual(self._request_counter_payment(first, owner="other").status_code, 403)
        self.assertEqual(self._all_print_jobs(first), [])
        with patch.object(main, "publish_order_update") as publish:
            self.assertEqual(self._request_counter_payment(first, owner="phone").status_code, 200)
            self.assertTrue(publish.call_args.args[1]["prep_released"])
        params = {"qr_access": self.qr, "session_id": "phone"}
        self.assertIsNone(self.client.get(f"{menu}/order", params=params).json()["order"])
        item = self.session.get(models.Order, first, populate_existing=True).items[0]
        self.assertEqual(self.client.delete(f"{menu}/order/{first}/items/{item.id}", params=params).status_code, 409)
        second = self._draft(key="second", owner="phone")
        self.assertNotEqual(second, first)
        self.assertEqual(self._request_counter_payment(second, owner="phone").status_code, 200)
        self.assertEqual(self._request_counter_payment(first, owner="phone").status_code, 200)
        for state in ("preparing", "ready", "delivered"):
            response = self.client.put(f"/orders/{first}/items/{item.id}/status",
                                       json={"status": state}, headers=self.headers)
            self.assertEqual(response.status_code, 200, response.text)
        for oid in (first, second):
            self.assertIsNone(self.session.get(models.Order, oid, populate_existing=True).paid_at)
            self.assertEqual(len(self._all_print_jobs(oid)), 3)
        with patch.object(main, "publish_order_update") as publish:
            self.assertEqual(self._take_cash(first).status_code, 200)
            self.assertFalse(publish.call_args.args[1]["prep_released"])
        self.assertEqual(len(self._prep_jobs(first)), 2)
        self.assertIsNone(self.session.get(models.Order, second, populate_existing=True).paid_at)
        self.assertEqual(self._take_cash(second).status_code, 200)
        self.assertEqual(len(self._prep_jobs(second)), 2)

    def test_toggle_off_converts_unstarted_qr_bill_to_counter_cash(self):
        order_id = self._draft()
        self._set_online_payment(False)
        self.assertEqual(self._request_counter_payment(order_id).status_code, 200)
        self.assertCountEqual([j.payload["receipt_type"] for j in self._all_print_jobs(order_id)],
                              ["KITCHEN", "KITCHEN", "UNPAID BILL"])
        paid = self._take_cash(order_id)
        self.assertEqual(paid.status_code, 200, paid.text)
        self.assertEqual(paid.json()["payment_method"], "cash")
        self.assertEqual(len(self._all_print_jobs(order_id)), 5)
        self._assert_paid_copies(order_id, "cash")

    def test_toggle_off_does_not_switch_an_existing_hitpay_attempt_to_counter(self):
        order_id = self._draft()
        with patch.object(main, "_hitpay_create_payment_request", return_value={"id": "req-in-flight", "url": HOSTED_URL}) as create:
            self.assertEqual(self._checkout(order_id).status_code, 200)
            self._set_online_payment(False)
            self.assertEqual(self._request_counter_payment(order_id).status_code, 409)
            self.assertEqual(self._take_cash(order_id).status_code, 409)
            self.assertEqual(self._checkout(order_id).json()["checkout_url"], HOSTED_URL)
            create.assert_called_once()
        self.assertEqual(self._all_print_jobs(order_id), [])

    def test_open_item_checkout_beside_unpaid_qr_retries_without_reprinting(self):
        phone = self._draft()
        sale = {"table_id": self.table_id, "qr_order_id": phone, "checkout_id": str(uuid4()),
                "payment_method": "cash", "expected_total_cents": 750,
                "items": [{"source": "open_item", "name": "Staff special", "quantity": 2, "price_cents": 375}]}
        paid = self.client.post("/orders/staff/checkout", headers=self.headers, json=sale)
        assert paid.status_code == 200, paid.text
        oid = paid.json()["order_id"]
        assert oid != phone
        replay = self.client.post("/orders/staff/checkout", headers=self.headers, json=sale)
        assert replay.json()["order_id"] == oid and replay.json()["duplicate"]
        assert len(self._all_print_jobs(oid)) == 4  # Non-Morinaga fixture: two units, two paid copies.
        assert not self._all_print_jobs(phone)
        assert self.session.get(models.Order, phone).paid_at is None

    def test_tablet_checkout_keeps_pending_phone_link_and_releases_each_order_once(self):
        phone = self._draft()
        with patch.object(main, "_hitpay_create_payment_request", return_value={"id": "req-paid-first", "url": HOSTED_URL}):
            self.assertEqual(self._checkout(phone).status_code, 200)
        body = dict(table_id=self.table_id, qr_order_id=phone, payment_method="card_terminal",
                    checkout_id=str(uuid4()), expected_total_cents=1280,
                    items=[{"product_id": self.product_id, "quantity": 1}])

        def checkout(**changes):
            return self.client.post("/orders/staff/checkout", json={**body, **changes}, headers=self.headers)

        for changes in ({"expected_total_cents": 3840}, {"qr_order_id": phone + 1}):
            self.assertEqual(checkout(**changes).status_code, 409)
            self.session.rollback()
            self.assertEqual(len(self.session.exec(select(models.Order).where(models.Order.table_id == self.table_id)).all()), 1)
        for method in ("card_terminal", "cash"):
            body.update(payment_method=method, checkout_id=str(uuid4()))
            sale = checkout()
            self.assertEqual(sale.status_code, 200, sale.text)
            ticket = sale.json()["order_id"]
            self.assertNotEqual(ticket, phone)
            self.assertEqual(checkout().json()["order_id"], ticket)
            self.assertEqual(checkout(expected_total_cents=100).status_code, 409)
            self.assertEqual(len(self._prep_jobs(ticket)), 1)
            self.assertEqual(len(self._all_print_jobs(ticket)), 3)
            self.assertIn(ticket, self._kitchen_ids())
        self.assertEqual(self._all_print_jobs(phone), [])
        self.assertNotIn(phone, self._kitchen_ids())
        current = self.client.get(f"/menu/{self.token}/order", params={"qr_access": self.qr}).json()["order"]
        self.assertEqual(current["id"], phone)
        self.assertEqual(current["items"][0]["quantity"], 2)
        self.assertEqual(self._checkout(phone).json()["checkout_url"], HOSTED_URL)
        self.assertEqual(self._take_cash(phone).status_code, 409)
        self.assertEqual(self.client.post(f"/tables/{self.table_id}/close", headers=self.headers).status_code, 409)
        with patch.object(main, "_hitpay_retrieve_payment_request", return_value=self._provider_payment(phone)):
            self.assertEqual(self._confirm(phone).status_code, 200)
            self.assertEqual(self._confirm(phone).status_code, 200)
        self.assertEqual(len(self._prep_jobs(phone)), 2)
        self._assert_paid_copies(phone, "hitpay")

    def _active_checkout(self):
        order_id = self._draft()
        provider = self._provider_payment(order_id)
        with patch.object(main, "_hitpay_create_payment_request", return_value={"id": provider["id"], "url": HOSTED_URL}):
            self.assertEqual(self._checkout(order_id).status_code, 200)
        self.enterContext(patch.object(main, "Session", side_effect=lambda *_: self._test_cleanup_session()))
        return order_id, provider

    def _claim_now(self, order_id):
        order = self.session.get(models.Order, order_id, populate_existing=True)
        self.assertIsNotNone(order.hitpay_next_check_at)
        order.hitpay_next_check_at = datetime.now(timezone.utc) - timedelta(seconds=1)
        self.session.commit()
        checks = main._claim_active_hitpay_checks(12)
        return next(check for check in checks if check[0] == order_id)

    def test_hitpay_delayed_return_recovers_once_without_webhook(self):
        oid, paid = self._active_checkout()
        status_url = f"/orders/{oid}/hitpay-status"
        params = {"table_token": self.token, "checkout": paid["reference_number"]}
        pending = paid | {"status": "pending", "payments": []}
        with patch.object(main, "_hitpay_retrieve_payment_request", return_value=pending) as get:
            self.assertEqual(self._confirm(oid).json()["detail"]["code"], "HITPAY_PENDING")
            self.assertEqual(self.client.get(status_url, params=params).json()["status"], "pending")
            self.assertEqual(self.client.get(status_url, params=params | {"table_token": "bad"}).status_code, 404)
            self.assertEqual(self.client.get(status_url, params=params | {"checkout": "old"}).status_code, 409)
            get.assert_called_once()
        with patch.object(main, "_hitpay_retrieve_payment_request", side_effect=[
            requests.Timeout(), pending, paid | {"id": "wrong"}, paid | {"amount": "0.01"},
            paid | {"reference_number": "old"}, paid | {"payments": []}, paid,
        ]) as get:
            for _ in range(6):
                claim = self._claim_now(oid)
                self.assertNotIn(oid, [c[0] for c in main._claim_active_hitpay_checks(12)])
                before = datetime.now(timezone.utc)
                main._check_active_hitpay(*claim)
                row = self.session.get(models.Order, oid, populate_existing=True)
                self.assertAlmostEqual((row.hitpay_next_check_at - before).total_seconds(), 1, delta=0.3)
                self.assertIsNone(row.paid_at)
                self.assertFalse(self._all_print_jobs(oid))
            claim = self._claim_now(oid)
            main._check_active_hitpay(*claim)
            main._check_active_hitpay(*claim)
            self.assertEqual(get.call_count, 7)
        result = self.client.get(status_url, params=params)
        self.assertEqual(result.headers["cache-control"], "no-store")
        self.assertEqual(result.json(), {"status": "paid", "order_id": oid})
        self.assertTrue(self._confirm(oid).json()["already_paid"])
        self.assertIsNone(self.session.get(models.Order, oid).hitpay_next_check_at)
        self.assertEqual(len(self._all_print_jobs(oid)), 4)
        self._assert_paid_copies(oid, "hitpay")

    def test_active_poll_ignores_terminal_switch_during_lookup(self):
        oid, paid = self._active_checkout()
        def switch(**kwargs):
            with patch.object(main, "_close_cancelled_hitpay_link"):
                result = self.client.post(f"/orders/{oid}/prepare-terminal-payment", headers=self.headers)
                self.assertEqual(result.status_code, 200, result.text)
            return paid
        with patch.object(main, "_hitpay_retrieve_payment_request", side_effect=switch):
            main._check_active_hitpay(*self._claim_now(oid))
        self.assertFalse(self._all_print_jobs(oid))
        order = self.session.get(models.Order, oid, populate_existing=True)
        self.assertIsNone(order.paid_at)
        self.assertTrue(order.staff_terminal_checkout)
        self.assertIsNone(order.hitpay_next_check_at)
        self.assertIsNotNone(self.session.get(models.RetiredHitPayCheckout, paid["reference_number"]))

    def test_active_worker_without_browser_or_webhook(self):
        oid, paid = self._active_checkout()
        calls = []

        def provider(**kwargs):
            calls.append(time.monotonic())
            return paid if len(calls) >= 4 else paid | {"status": "pending", "payments": []}

        async def run():
            # Keep the rollback-bound session on a single thread in this test.
            async def inline(fn, *args):
                return fn(*args)

            with patch.object(main.asyncio, "to_thread", side_effect=inline):
                worker = asyncio.create_task(main._active_hitpay_loop())
                try:
                    for _ in range(75):
                        await asyncio.sleep(0.1)
                        if len(calls) >= 4:
                            break
                finally:
                    worker.cancel()
                    await asyncio.gather(worker, return_exceptions=True)

        with patch.object(main, "_hitpay_retrieve_payment_request", side_effect=provider):
            asyncio.run(run())
        self.assertEqual(len(calls), 4)
        intervals = [round(b - a, 3) for a, b in zip(calls, calls[1:])]
        print("Active HitPay intervals (s):", intervals)
        self.assertTrue(all(0.9 <= gap <= 1.5 for gap in intervals), intervals)
        self._assert_paid_copies(oid, "hitpay")
        self.assertEqual(len(self._prep_jobs(oid)), 2)

    def test_provider_throttling_and_expired_lease_recovery(self):
        oid, paid = self._active_checkout()
        stale = self._claim_now(oid)
        claim = self._claim_now(oid)
        response = requests.Response()
        response.status_code = 429
        response.headers["Retry-After"] = "7"
        with patch.object(main, "_hitpay_retrieve_payment_request",
                          side_effect=requests.HTTPError(response=response)) as retrieve:
            main._check_active_hitpay(*stale)
            main._check_active_hitpay(*claim)
            retrieve.assert_called_once()
        row = self.session.get(models.Order, oid, populate_existing=True)
        self.assertEqual(row.hitpay_next_check_at, claim[2] - main._HITPAY_LEASE + timedelta(seconds=7))
        self.assertFalse(self._all_print_jobs(oid))
        with patch.object(main, "_hitpay_retrieve_payment_request", return_value=paid):
            main._check_active_hitpay(*self._claim_now(oid))
        self._assert_paid_copies(oid, "hitpay")

    def test_active_poll_and_signed_webhook_only_release_once(self):
        oid, paid = self._active_checkout()
        def webhook(**kwargs):
            payload = json.dumps(paid).encode()
            with patch.object(main, "_hitpay_retrieve_payment_request", return_value=paid):
                result = self.client.post("/payments/hitpay/webhook", content=payload, headers={
                    "Hitpay-Signature": hmac.new(b"qa-salt", payload, hashlib.sha256).hexdigest(),
                    "Hitpay-Event-Type": "payment_request.completed",
                })
                self.assertEqual(result.status_code, 200, result.text)
            return paid
        with patch.object(main, "_hitpay_retrieve_payment_request", side_effect=webhook):
            main._check_active_hitpay(*self._claim_now(oid))
        self.assertEqual(len(self._all_print_jobs(oid)), 4)
        self._assert_paid_copies(oid, "hitpay")

    def test_mor_d03_verified_capture_and_webhook_replay(self):
        order_id = self._draft()
        checkout = {"id": "req-paid-first", "url": HOSTED_URL}
        with patch.object(main, "_hitpay_create_payment_request", return_value=checkout) as create:
            self.assertEqual(self._checkout(order_id).status_code, 200)
            with patch.object(main, "_hitpay_retrieve_payment_request", side_effect=requests.Timeout) as verify:
                self.assertEqual(self._checkout(order_id).json()["checkout_url"], HOSTED_URL)
                verify.assert_not_called()
            provider = self._provider_payment(order_id)
            with patch.object(main, "_hitpay_retrieve_payment_request", return_value={**provider, "status": "pending", "payments": []}):
                self.assertEqual(self._checkout(order_id).status_code, 200)
                self.assertEqual(self._confirm(order_id).status_code, 409)
            create.assert_called_once()
        self.assertEqual(self._take_cash(order_id).status_code, 409)
        with patch.object(main, "_hitpay_retrieve_payment_request", return_value={**provider, "amount": "10.00"}):
            self.assertEqual(self._confirm(order_id).status_code, 409)
        self.assertNotIn(order_id, self._kitchen_ids())
        self.assertEqual(self._all_print_jobs(order_id), [])
        payload = json.dumps(provider).encode()
        signature = hmac.new(b"qa-salt", payload, hashlib.sha256).hexdigest()
        with patch.object(main, "_hitpay_retrieve_payment_request", return_value=provider) as retrieve:
            for _ in range(2):
                result = self.client.post("/payments/hitpay/webhook", content=payload, headers={
                    "Content-Type": "application/json", "Hitpay-Signature": signature,
                    "Hitpay-Event-Type": "payment_request.completed",
                })
                self.assertEqual(result.status_code, 200, result.text)
            self.assertEqual(self._confirm(order_id).status_code, 200)
            retrieve.assert_called_once()
        order = self.session.get(models.Order, order_id)
        self.assertEqual(order.hitpay_charge_id, "charge-paid-first")
        self.assertIsNotNone(order.prep_released_at)
        self.assertEqual(len(self._prep_jobs(order_id)), 2)
        self.assertEqual(sum(j.job_type == "customer_receipt" for j in self._all_print_jobs(order_id)), 2)
        self._assert_paid_copies(order_id, "hitpay")

    def test_mor_d04_uncertain_provider_create_blocks_retry_and_release(self):
        order_id = self._draft()
        with (patch.object(main, "_hitpay_create_payment_request", side_effect=requests.Timeout()) as create,
              patch.object(main, "_hitpay_find_payment_request", return_value=None)):
            first = self._checkout(order_id)
            self.assertEqual(first.status_code, 409)
            self.assertEqual(first.json()["detail"]["code"], "HITPAY_PAYMENT_REVIEW")
            self.assertEqual(self._checkout(order_id).status_code, 409)
            create.assert_called_once()
        self.assertEqual(self._take_cash(order_id).status_code, 409)
        self.assertEqual(self._all_print_jobs(order_id), [])

    def test_recover_lost_checkout_url_without_creating_again(self):
        order_id = self._draft()
        provider = {**self._provider_payment(order_id), "status": "pending", "payments": [], "url": HOSTED_URL}
        with (patch.object(main, "_hitpay_create_payment_request", side_effect=requests.Timeout()) as create,
              patch.object(main, "_hitpay_find_payment_request", return_value=provider["id"]) as lookup,
              patch.object(main, "_hitpay_retrieve_payment_request", return_value=provider)):
            self.assertEqual(self._checkout(order_id).status_code, 409)
            for _ in range(2):
                result = self._checkout(order_id)
                self.assertEqual(result.status_code, 200, result.text)
                self.assertEqual(result.json()["checkout_url"], HOSTED_URL)
            create.assert_called_once()
            lookup.assert_called_once_with(api_key="qa-key", mode="sandbox", reference=f"pos-order-{order_id}")
        self.assertEqual(self._all_print_jobs(order_id), [])

    def test_paid_first_uses_documented_json_payload(self):
        order_id = self._draft()
        provider_response = requests.Response()
        provider_response.status_code = 200
        provider_response._content = json.dumps({"id": "existing-request", "url": HOSTED_URL}).encode()
        with patch.object(main.requests, "post", return_value=provider_response) as send:
            response = self._checkout(order_id)
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(send.call_args.args, ("https://api.sandbox.hit-pay.com/v1/payment-requests",))
        body = send.call_args.kwargs["json"]
        self.assertEqual(body["amount"], 25.60)
        self.assertEqual(body["expires_after"], "15 mins")
        self.assertEqual(body["allow_repeated_payments"], "false")
        self.assertEqual(body["reference_number"], f"pos-order-{order_id}")

    def test_provider_search_requires_one_exact_result_and_complete_page(self):
        exact = {"reference_number": "pos-order-12", "id": "original"}
        partial = {"reference_number": "pos-order-123", "id": "wrong-order"}
        provider_response = requests.Response()
        provider_response.status_code = 200
        with patch.object(main.requests, "get", return_value=provider_response) as get:
            for body, expected in [
                ({"data": [exact, partial], "last_page": 1}, "original"),
                ({"data": [exact, {**exact, "id": "duplicate"}]}, None),
                ({"data": [exact], "meta": {"last_page": 2}}, None),
                ({"data": [partial]}, None),
            ]:
                provider_response._content = json.dumps(body).encode()
                self.assertEqual(main._hitpay_find_payment_request(
                    api_key="qa-key", mode="sandbox", reference="pos-order-12",
                ), expected)
            self.assertEqual(get.call_args.kwargs["params"]["search"], "pos-order-12")

    def test_staff_reconciles_completed_payment_once_and_never_creates_link(self):
        order_id = self._draft()
        provider = self._provider_payment(order_id)
        with (patch.object(main, "_hitpay_create_payment_request", side_effect=requests.Timeout()) as create,
              patch.object(main, "_hitpay_find_payment_request", return_value=provider["id"]),
              patch.object(main, "_hitpay_retrieve_payment_request", return_value=provider)):
            self.assertEqual(self._checkout(order_id).status_code, 409)
            path = f"/orders/{order_id}/create-hitpay-payment-request"
            params = {"table_token": self.token}
            self.assertEqual(self.client.post(path, params=params, json={"check_only": True}).status_code, 403)
            for _ in range(2):
                result = self.client.post(path, params=params, json={"check_only": True}, headers=self.headers)
                self.assertEqual(result.status_code, 200, result.text)
                self.assertEqual(result.json(), {"status": "paid", "order_id": order_id})
            self.assertEqual(self._checkout(order_id).json()["status"], "paid")
            create.assert_called_once()
        self.assertEqual(len(self._prep_jobs(order_id)), 2)
        self.assertEqual(sum(j.job_type == "customer_receipt" for j in self._all_print_jobs(order_id)), 2)

    def test_expired_unpaid_can_be_replaced_only_with_a_new_reference(self):
        order_id = self._draft()
        expired = {**self._provider_payment(order_id), "status": "expired", "payments": []}
        new_link = {"id": "replacement-id", "url": HOSTED_URL}
        with (patch.object(main, "_hitpay_create_payment_request", side_effect=[
                  {"id": expired["id"], "url": HOSTED_URL}, new_link,
              ]) as create, patch.object(main, "_hitpay_retrieve_payment_request", return_value=expired) as retrieve):
            self.assertEqual(self._checkout(order_id).status_code, 200)
            result = self.client.post(f"/orders/{order_id}/create-hitpay-payment-request", headers=self.headers,
                params={"table_token": self.token}, json={"check_only": True})
            self.assertEqual(result.json(), {"status": "expired", "order_id": order_id})
            create.assert_called_once()
            retrieve.return_value = {**expired, "payments": [{"status": "pending"}]}
            self.assertEqual(self._checkout(order_id, refresh=True).status_code, 409)
            create.assert_called_once()
            retrieve.return_value = expired
            result = self._checkout(order_id, refresh=True)
            self.assertEqual(result.status_code, 200, result.text)
            self.assertEqual(result.json()["hitpay_payment_request_id"], new_link["id"])
        order = self.session.get(models.Order, order_id, populate_existing=True)
        self.assertTrue(order.hitpay_checkout_reference.startswith(f"pos-order-{order_id}-"))
        self.assertEqual(self._all_print_jobs(order_id), [])

    def test_definitive_validation_rejection_does_not_permanently_lock_order(self):
        order_id = self._draft()
        invalid = requests.Response()
        invalid.status_code = 422
        invalid._content = b'{"errors":{"expires_after":["invalid duration"]}}'
        with patch.object(main, "_hitpay_create_payment_request", side_effect=[
            requests.HTTPError(response=invalid), {"id": "accepted-id", "url": HOSTED_URL},
        ]) as create:
            result = self._checkout(order_id)
            self.assertEqual(result.status_code, 502)
            self.assertEqual(result.json()["detail"]["code"], "HITPAY_REQUEST_REJECTED")
            self.assertEqual(self._checkout(order_id).status_code, 200)
            self.assertEqual(create.call_count, 2)
        self.assertEqual(self._all_print_jobs(order_id), [])

    def test_signed_webhook_recovers_lost_link_before_customer_returns(self):
        order_id = self._draft()
        provider = self._provider_payment(order_id)
        payload = json.dumps(provider).encode()
        headers = {"Hitpay-Signature": hmac.new(b"qa-salt", payload, hashlib.sha256).hexdigest(),
                   "Hitpay-Event-Type": "payment_request.completed"}
        with (patch.object(main, "_hitpay_create_payment_request", side_effect=requests.Timeout()),
              patch.object(main, "_hitpay_retrieve_payment_request", return_value=provider) as retrieve):
            self.assertEqual(self._checkout(order_id).status_code, 409)
            for _ in range(2):
                result = self.client.post("/payments/hitpay/webhook", content=payload, headers=headers)
                self.assertEqual(result.status_code, 200, result.text)
            retrieve.assert_called_once()
        self.assertEqual(len(self._prep_jobs(order_id)), 2)

    def test_tenant_policy_is_active_without_environment_override(self):
        table = self.session.get(models.Table, self.table_id)
        tenant = self.session.get(models.Tenant, table.tenant_id)
        tenant.require_payment_before_prep = True
        self.session.commit()
        with patch.object(main.settings, "paid_first_tenant_id", None):
            menu = self.client.get(f"/menu/{self.token}", params={"qr_access": self.qr})
            self.assertEqual(menu.status_code, 200, menu.text)
            self.assertTrue(menu.json()["tenant_payment_before_prep"])
            order_id = self._draft()
            self.assertTrue(self.session.get(models.Order, order_id).requires_hitpay)
            self.assertEqual(self._all_print_jobs(order_id), [])

    def test_missing_hitpay_verification_configuration_blocks_qr_but_not_staff_ordering(self):
        table = self.session.get(models.Table, self.table_id)
        tenant = self.session.get(models.Tenant, table.tenant_id)
        tenant.hitpay_webhook_salt = None
        self.session.commit()
        rejected = self.client.post(f"/menu/{self.token}/order", json={
            "items": [{"product_id": self.product_id, "quantity": 1}],
            "staff_access": main._sign_staff_menu_token(self.token),
        })
        self.assertEqual(rejected.status_code, 403, rejected.text)
        staff_id = self._draft(staff=True)
        self.assertFalse(self.session.get(models.Order, staff_id).requires_hitpay)
        self.assertEqual(self._take_cash(staff_id).status_code, 200)

    def test_mor_d04_expired_round_can_cancel_but_late_capture_cannot_print(self):
        order_id = self._draft()
        with patch.object(main, "_hitpay_create_payment_request",
                          return_value={"id": "req-paid-first", "url": HOSTED_URL}):
            self.assertEqual(self._checkout(order_id).status_code, 200)
        with patch.object(main, "_close_cancelled_hitpay_link") as cleanup:
            cancelled = self.client.delete(f"/menu/{self.token}/order/{order_id}", params={"qr_access": self.qr})
            self.assertEqual(cancelled.status_code, 200, cancelled.text)
            cleanup.assert_called_once_with(order_id)
        next_order = self._draft(key="round-after-expiry")
        with patch.object(main, "_hitpay_retrieve_payment_request", return_value=self._provider_payment(order_id)):
            late = self._confirm(order_id)
            self.assertEqual(late.status_code, 409, late.text)
        self.assertEqual(self._prep_jobs(order_id), [])
        self.assertEqual(self._prep_jobs(next_order), [])

    def test_unpaid_item_edit_closes_link_and_reprices_same_order(self):
        order_id = self._draft()
        item = self.session.exec(select(models.OrderItem).where(models.OrderItem.order_id == order_id)).one()
        pending = {**self._provider_payment(order_id), "status": "pending", "payments": []}
        deleted = requests.Response()
        deleted.status_code = 200
        deleted._content = b'{"success":true}'
        with (patch.object(main, "_hitpay_create_payment_request", side_effect=[
                  {"id": pending["id"], "url": HOSTED_URL}, {"id": "replacement", "url": HOSTED_URL},
              ]) as create, patch.object(main, "_hitpay_retrieve_payment_request", return_value=pending),
              patch.object(main.requests, "delete", return_value=deleted) as close):
            self.assertEqual(self._checkout(order_id).status_code, 200)
            path = f"/menu/{self.token}/order/{order_id}/items/{item.id}"
            self.assertEqual(self.client.put(path, json={"quantity": 1}).status_code, 403)
            close.assert_not_called()
            changed = self.client.put(path, json={"quantity": 1}, params={"qr_access": self.qr})
            self.assertEqual(changed.status_code, 200, changed.text)
            self.assertEqual(changed.json()["new_total_cents"], 1280)
            close.assert_called_once()
            self.assertEqual(self._checkout(order_id).json()["hitpay_payment_request_id"], "replacement")
            self.assertEqual(create.call_args.kwargs["amount_cents"], 1280)
        self.assertEqual(self._all_print_jobs(order_id), [])

    def test_paid_race_keeps_item_and_settles_original_once(self):
        order_id = self._draft()
        provider = self._provider_payment(order_id)
        with (patch.object(main, "_hitpay_create_payment_request", return_value={"id": provider["id"], "url": HOSTED_URL}),
              patch.object(main, "_hitpay_retrieve_payment_request", return_value=provider),
              patch.object(main.requests, "delete") as close):
            self.assertEqual(self._checkout(order_id).status_code, 200)
            item = self.session.exec(select(models.OrderItem).where(models.OrderItem.order_id == order_id)).one()
            result = self.client.delete(f"/orders/{order_id}/items/{item.id}", headers=self.headers)
            self.assertEqual(result.status_code, 409, result.text)
            self.assertEqual(self._checkout(order_id).json()["status"], "paid")
            close.assert_not_called()
        self.assertFalse(self.session.get(models.OrderItem, item.id, populate_existing=True).removed_by_customer)
        self.assertEqual(len(self._prep_jobs(order_id)), 2)

    def _two_line_draft(self, owner=None):
        product = self.session.get(models.Product, self.product_id)
        drink = models.Product(name="QA tea", tenant_id=product.tenant_id, price_cents=280)
        self.session.add(drink)
        self.session.commit()
        response = self.client.post(f"/menu/{self.token}/order", json={
            "items": [{"product_id": self.product_id, "quantity": 1}, {"product_id": drink.id, "quantity": 1}],
            "idempotency_key": "two-lines", "qr_access": self.qr, "table_session_started_at": self.visit, "session_id": owner,
        })
        self.assertEqual(response.status_code, 200, response.text)
        order_id = response.json()["order_id"]
        tea = self.session.exec(select(models.OrderItem).where(
            models.OrderItem.order_id == order_id, models.OrderItem.product_id == drink.id,
        )).one()
        return order_id, f"/menu/{self.token}/order/{order_id}/items/{tea.id}"

    def _counter_override_bill(self):
        self._permanent_qr()
        self.enterContext(patch("app.printing_service.is_morinaga", return_value=True))
        self._set_online_payment(False)
        oid, path = self._two_line_draft("phone")
        result = self._request_counter_payment(oid, owner="phone")
        self.assertEqual(result.status_code, 200, result.text)
        ids = sorted(i.id for i in self.session.exec(select(models.OrderItem).where(models.OrderItem.order_id == oid)))
        return oid, ids, path

    def test_staff_can_reduce_released_counter_bill_then_collect_only_remainder(self):
        oid, ids, path = self._counter_override_bill()
        self.assertNotEqual(self.client.delete(path, params={"qr_access": self.qr, "session_id": "phone"}).status_code, 200)
        result = self.client.delete(f"/orders/{oid}/items/{ids[-1]}", headers=self.headers)
        self.assertEqual(result.status_code, 200, result.text)
        self.assertEqual(result.json()["new_total_cents"], 1280)
        self.session.expire_all()
        jobs = self._all_print_jobs(oid)
        self.assertEqual(len(jobs), 2)
        for job in jobs:
            self.assertEqual(len(job.payload["items"]), 1)
            self.assertNotEqual(job.payload["items"][0]["name"], "QA tea")
            if job.job_type == "customer_receipt":
                self.assertEqual(job.payload["total_cents"], 1280)
        self.assertEqual(self._take_cash(oid, total=1280).status_code, 200)
        self.assertEqual(self.client.post(f"/orders/{oid}/clear-unpaid", headers=self.headers,
                         json={"reason": "stale dialog", "expected_item_ids": ids[:1]}).status_code, 409)
        self.assertEqual(self.client.delete(f"/orders/{oid}/items/{ids[0]}", headers=self.headers).status_code, 409)
        self.assertEqual(len([j for j in self._all_print_jobs(oid) if j.job_type == "kitchen_receipt"]), 1)

    def test_clear_table_drafts_reviews_every_cart_and_preserves_permanent_qr(self):
        menu = self._permanent_qr()
        first = self._draft(owner="phone")
        url = f"/tables/{self.table_id}/abandoned-carts"
        assert self.client.get(url).status_code in (401, 403)
        preview = self.client.get(url, headers=self.headers).json()
        assert [row["order_id"] for row in preview["orders"]] == [first]
        assert self.session.get(models.Order, first).status == models.OrderStatus.pending
        second = self._draft("second", owner="second")
        assert self.client.post(url, json=preview, headers=self.headers).status_code == 409
        review = self.client.get(url, headers=self.headers).json()
        assert [row["order_id"] for row in review["orders"]] == [first, second]
        body = {"revision": review["revision"]}
        assert self.client.post(url, json=body).status_code in (401, 403)
        result = self.client.post(url, json=body, headers=self.headers)
        assert result.status_code == 200, result.text
        assert result.json()["cleared_order_ids"] == [first, second]
        self.session.expire_all()
        for oid in (first, second):
            order = self.session.get(models.Order, oid)
            assert order.status == models.OrderStatus.cancelled and order.cancelled_by == "staff"
            assert all(i.removed_by_user_id and i.removed_reason for i in order.items)
            assert not self._all_print_jobs(oid)
        table = self.session.get(models.Table, self.table_id)
        assert table.token == self.token and not table.is_active and table.active_order_id is None
        assert not self.client.get(menu + "/order", params={"session_id":"phone","qr_access":self.qr}).json()["order"]
        fresh = self._draft("fresh", owner="next")
        assert self.client.post(url, json=body, headers=self.headers).status_code == 409
        assert self.session.get(models.Order, fresh).status == models.OrderStatus.pending

    def test_clear_table_drafts_preserves_kitchen_counter_held_and_paid(self):
        self._permanent_qr()
        self._set_online_payment(False)
        counter = self._counter_round("one")
        paid = self._counter_round("two")
        assert self._take_cash(paid).status_code == 200
        held = self._hold(self._hold_body())["order_id"]
        old_jobs = {oid: len(self._all_print_jobs(oid)) for oid in (counter, paid, held)}
        draft = self._draft("draft", owner="three")
        url = f"/tables/{self.table_id}/abandoned-carts"
        preview = self.client.get(url, headers=self.headers).json()
        assert [r["order_id"] for r in preview["orders"]] == [draft]
        assert self.client.post(url, json=preview, headers=self.headers).status_code == 200
        self.session.expire_all()
        assert self.session.get(models.Table, self.table_id).active_order_id in (counter, held)
        assert main._counter_payment_requested(self.session.get(models.Order, counter))
        assert main._staff_bill_held(self.session.get(models.Order, held))
        assert self.session.get(models.Order, paid).paid_at
        assert {oid: len(self._all_print_jobs(oid)) for oid in old_jobs} == old_jobs

    def test_clear_table_drafts_rechecks_hitpay_before_cancelling(self):
        self._permanent_qr()
        oid = self._draft(owner="phone")
        url = f"/tables/{self.table_id}/abandoned-carts"
        old = self.client.get(url, headers=self.headers).json()
        with patch.object(main, "_hitpay_create_payment_request", return_value={"id": "req-paid-first", "url": HOSTED_URL}):
            assert self.client.post(f"/orders/{oid}/create-hitpay-payment-request",
                params={"table_token":self.token}, json={"qr_access":self.qr, "session_id":"phone"}).status_code == 200
        assert self.client.post(url, json=old, headers=self.headers).status_code == 409
        preview = self.client.get(url, headers=self.headers).json()
        assert preview["orders"][0]["online_checkout"]
        with patch.object(main, "_close_archived_hitpay_link") as cleanup:
            assert self.client.post(url, json=preview, headers=self.headers).status_code == 200
            cleanup.assert_called_once()
        assert self.session.get(models.RetiredHitPayCheckout, cleanup.call_args.args[0]).order_id == oid
        assert not self._all_print_jobs(oid)

    def test_clear_unpaid_checks_reviewed_lines_and_staff_then_cancels_pending_prints(self):
        oid, ids, _ = self._counter_override_bill()
        url = f"/orders/{oid}/clear-unpaid"
        body = {"reason": "Guest left", "expected_item_ids": ids}
        self.assertIn(self.client.post(url, json=body).status_code, (401, 403))
        self.assertEqual(self.client.post(url, headers=self.headers, json={**body, "expected_item_ids": ids[:1]}).status_code, 409)
        self.assertEqual(len(self._all_print_jobs(oid)), 2)
        result = self.client.post(url, headers=self.headers, json=body)
        self.assertEqual(result.status_code, 200, result.text)
        self.assertTrue(result.json()["order_cancelled"])
        self.session.expire_all()
        self.assertFalse(self._all_print_jobs(oid))
        order = self.session.get(models.Order, oid)
        self.assertEqual(order.status, models.OrderStatus.cancelled)
        self.assertTrue(all(i.removed_by_user_id and i.removed_reason == "Guest left" for i in order.items))
        self.assertNotEqual(oid, self._draft("new-guest", owner="phone"))

    def test_waiter_removes_last_delivered_line_without_disturbing_another_bill(self):
        self._permanent_qr()
        self._set_online_payment(False)
        first = self._draft(owner="first")
        self.assertEqual(self._request_counter_payment(first, owner="first").status_code, 200)
        second = self._draft("second", owner="second")
        self.assertEqual(self._request_counter_payment(second, owner="second").status_code, 200)
        item = self.session.get(models.Order, first).items[0]
        item.status = models.OrderItemStatus.delivered
        user = self.session.exec(select(models.User).where(models.User.tenant_id == item.order.tenant_id)).first()
        user.role = models.UserRole.waiter
        self.session.commit()
        url = f"/orders/{first}/items/{item.id}"
        self.assertEqual(self.client.delete(url, headers=self.headers).status_code, 400)
        result = self.client.delete(url, headers=self.headers, params={"reason": "Duplicate round"})
        self.assertEqual(result.status_code, 200, result.text)
        self.assertTrue(result.json()["order_cancelled"])
        self.session.expire_all()
        self.assertTrue(self.session.get(models.Table, self.table_id).is_active)
        self.assertEqual(self.session.get(models.Table, self.table_id).active_order_id, second)
        self.assertEqual(len(self._all_print_jobs(second)), 3)
        self.assertEqual(self._take_cash(second).status_code, 200)

    def test_staff_override_preserves_printed_tickets_and_holds_stale_lease(self):
        oid, ids, _ = self._counter_override_bill()
        jobs = self._all_print_jobs(oid)
        kitchen = next(j for j in jobs if j.job_type == "kitchen_receipt")
        kitchen.status = models.PrintJobStatus.completed
        bill = next(j for j in jobs if j.job_type == "customer_receipt")
        bill.status = models.PrintJobStatus.leased
        self.session.commit()
        result = self.client.post(f"/orders/{oid}/clear-unpaid", headers=self.headers,
                                  json={"reason": "Duplicate round", "expected_item_ids": ids})
        self.assertEqual(result.status_code, 200, result.text)
        self.session.expire_all()
        self.assertTrue(bill.held_for_review)
        self.assertEqual(kitchen.status, models.PrintJobStatus.completed)
        self.assertEqual(len(kitchen.payload["items"]), 2)
        self.assertEqual(len(self._all_print_jobs(oid)), 2)

    def test_staff_clear_terminal_handoff_preserves_late_hitpay_for_review(self):
        self._permanent_qr()
        oid = self._draft(owner="phone")
        provider = self._provider_payment(oid)
        line = self.session.get(models.Order, oid).items[0]
        with (patch.object(main, "_hitpay_create_payment_request", return_value={"id": provider["id"], "url": HOSTED_URL}),
              patch.object(main, "_close_cancelled_hitpay_link"), patch.object(main, "_close_archived_hitpay_link")):
            result = self.client.post(f"/orders/{oid}/create-hitpay-payment-request",
                params={"table_token": self.token}, json={"session_id": "phone", "qr_access": self.qr})
            self.assertEqual(result.status_code, 200, result.text)
            self.assertEqual(self.client.post(f"/orders/{oid}/prepare-terminal-payment", headers=self.headers).status_code, 200)
            result = self.client.post(f"/orders/{oid}/clear-unpaid", headers=self.headers,
                                      json={"reason": "No payment", "expected_item_ids": [line.id]})
        self.assertEqual(result.status_code, 200, result.text)
        self.session.expire_all()
        self._assert_late_hitpay_needs_review(oid, provider)
        self.assertFalse(self._all_print_jobs(oid))
        self.assertEqual(self.session.get(models.Order, oid, populate_existing=True).status, models.OrderStatus.cancelled)

    def test_link_limit_counts_only_new_links_for_the_current_basket(self):
        order_id, path = self._two_line_draft()
        expired = self._provider_payment(order_id) | {"amount": "15.60", "status": "expired", "payments": []}
        store = FixedWindowRateLimiter(MemoryStorage())
        with (patch.object(main.settings, "rate_limit_enabled", True),
              patch.object(main.settings, "rate_limit_payment_per_order_per_hour", 1),
              patch.object(rate_limits, "_window_store", return_value=store),
              patch.object(main, "_hitpay_create_payment_request", side_effect=[
                  {"id": expired["id"], "url": HOSTED_URL}, {"id": "edited", "url": HOSTED_URL + "/edited"},
              ]) as create, patch.object(main, "_hitpay_retrieve_payment_request", return_value=expired)):
            for _ in range(5):
                result = self._checkout(order_id)
                self.assertEqual(result.status_code, 200, result.text)
                self.assertEqual(result.json()["hitpay_payment_request_id"], expired["id"])
            blocked = self._checkout(order_id, refresh=True)
            self.assertEqual(blocked.status_code, 429)
            self.assertGreater(int(blocked.headers["Retry-After"]), 0)
            create.assert_called_once()
            self.assertEqual(self.client.delete(path, params={"qr_access": self.qr}).status_code, 200)
            result = self._checkout(order_id)
            self.assertEqual(result.status_code, 200, result.text)
            self.assertEqual(result.json()["hitpay_payment_request_id"], "edited")
            self.assertEqual(create.call_args.kwargs["amount_cents"], 1280)
            self.assertEqual(create.call_count, 2)

    def test_remove_one_after_hitting_back_even_if_hitpay_is_unavailable(self):
        order_id, path = self._two_line_draft()
        provider = self._provider_payment(order_id) | {"amount": "15.60"}
        with (patch.object(main, "Session", side_effect=lambda *_: self._test_cleanup_session()),
              patch.object(main, "_hitpay_create_payment_request", side_effect=[
                  {"id": provider["id"], "url": HOSTED_URL}, {"id": "revised", "url": HOSTED_URL + "/revised"},
              ]) as create, patch.object(main, "_hitpay_retrieve_payment_request", side_effect=requests.Timeout) as retrieve):
            self.assertEqual(self._checkout(order_id).status_code, 200)
            self.assertEqual(self.client.delete(path).status_code, 403)
            result = self.client.delete(path, params={"qr_access": self.qr})
            self.assertEqual(result.status_code, 200, result.text)
            self.assertEqual(result.json()["items_remaining"], 1)
            self.assertEqual(result.json()["new_total_cents"], 1280)
            order = self.session.get(models.Order, order_id, populate_existing=True)
            self.assertFalse(order.hitpay_checkout_superseded)
            self.assertIsNone(order.hitpay_checkout_url)
            archived = self.session.get(models.RetiredHitPayCheckout, provider["reference_number"])
            self.assertEqual(archived.expected_cents, 1560)
            self.assertEqual(archived.request_id, provider["id"])
            revised = self._checkout(order_id)
            self.assertEqual(revised.status_code, 200, revised.text)
            self.assertEqual(revised.json()["hitpay_payment_request_id"], "revised")
            self.assertTrue(revised.json()["checkout_url"].endswith("/revised"))
            self.assertEqual(create.call_args.kwargs["amount_cents"], 1280)
            new_reference = main._hitpay_checkout_reference(create.call_args.kwargs["order"])
            self.assertNotEqual(new_reference, provider["reference_number"])
            self.assertEqual(self._checkout(order_id).json()["hitpay_payment_request_id"], "revised")
            self.assertEqual(create.call_count, 2)
            self.assertEqual(retrieve.call_count, 1)  # Best-effort cleanup only, never required by replacement.
            retrieve.side_effect = None
            retrieve.return_value = provider  # Completed old request cannot release edited order.
            payload = json.dumps({"id": provider["id"], "status": "completed"}).encode()
            result = self.client.post("/payments/hitpay/webhook", content=payload, headers={
                "Hitpay-Signature": hmac.new(b"qa-salt", payload, hashlib.sha256).hexdigest(),
                "Hitpay-Event-Type": "payment_request.completed",
            })
            self.assertEqual(result.status_code, 200, result.text)
            self.assertEqual(result.json()["status"], "manual_review")
            self.assertIsNotNone(self.session.get(models.RetiredHitPayCheckout, archived.reference, populate_existing=True).verified_paid_at)
            self.assertEqual(self._all_print_jobs(order_id), [])
            confirm = f"/orders/{order_id}/confirm-hitpay-payment"
            self.assertEqual(self.client.post(confirm, params={"table_token": self.token, "checkout": archived.reference}).status_code, 409)
            self.assertEqual(self._confirm(order_id).status_code, 409)
            retrieve.return_value = provider | {"id": "revised", "amount": "12.80", "reference_number": new_reference,
                "payments": [{"id": "new-charge", "status": "succeeded", "amount": "12.80", "currency": "SGD"}]}
            self.assertEqual(self.client.post(confirm, params={"table_token": self.token, "checkout": new_reference}).status_code, 200)
            self.assertEqual(self.client.post(confirm, params={"table_token": self.token, "checkout": archived.reference}).status_code, 409)
        self.assertEqual(len(self._prep_jobs(order_id)), 1)

    def test_removal_releases_request_and_cleanup_connections_before_hitpay_io(self):
        order_id, path = self._two_line_draft()
        with patch.object(main, "_hitpay_create_payment_request",
                          return_value={"id": "first", "url": HOSTED_URL}):
            self.assertEqual(self._checkout(order_id).status_code, 200)

        # Keep the rollback-bound fixture but track dependency teardown separately
        # from the cleanup lookup. Neither should occupy the pool during HTTP.
        released = []

        def request_session():
            try:
                yield self.session
            finally:
                released.append(True)

        def unavailable(**kwargs):
            self.assertEqual(released, [True])
            self.assertFalse(self.session.in_transaction())
            raise requests.Timeout()

        with (patch.dict(main.app.dependency_overrides, {main.get_session: request_session}),
              patch.object(main, "Session", side_effect=lambda *_: self._test_cleanup_session()),
              patch.object(main, "_hitpay_retrieve_payment_request", side_effect=unavailable) as lookup):
            result = self.client.delete(path, params={"qr_access": self.qr})
            self.assertEqual(result.status_code, 200, result.text)
            self.assertEqual(result.json()["new_total_cents"], 1280)
            lookup.assert_called_once()
        self.assertFalse(self._all_print_jobs(order_id))

    def test_remove_one_closes_old_link_in_background(self):
        order_id, path = self._two_line_draft()
        completed = self._provider_payment(order_id) | {"amount": "15.60"}
        pending = {key: value for key, value in completed.items() if key != "payments"} | {"status": "pending"}
        with (patch.object(main, "Session", side_effect=lambda *_: self._test_cleanup_session()),
              patch.object(main, "_hitpay_create_payment_request", return_value={"id": pending["id"], "url": HOSTED_URL}),
              patch.object(main, "_hitpay_retrieve_payment_request", return_value=pending),
              patch.object(main, "_hitpay_delete_incomplete_request", return_value=True) as close):
            self.assertEqual(self._checkout(order_id).status_code, 200)
            result = self.client.delete(path, params={"qr_access": self.qr})
            self.assertEqual(result.status_code, 200, result.text)
        close.assert_called_once()
        order = self.session.get(models.Order, order_id, populate_existing=True)
        self.assertFalse(order.hitpay_checkout_superseded)
        self.assertIsNone(order.hitpay_checkout_started_at)
        self.assertNotEqual(main._hitpay_checkout_reference(order), pending["reference_number"])
        self.assertEqual(self._all_print_jobs(order_id), [])

    def test_existing_edited_bill_on_old_hold_gets_a_new_link(self):
        order_id, path = self._two_line_draft()
        self.assertEqual(self.client.delete(path, params={"qr_access": self.qr}).status_code, 200)
        order = self.session.get(models.Order, order_id)
        order.hitpay_checkout_started_at = datetime.now(timezone.utc)
        order.hitpay_checkout_superseded = True
        order.hitpay_payment_request_id = "previous-hold"
        order.hitpay_expected_cents = 1560
        order.hitpay_expected_currency = "SGD"
        self.session.add(order)
        self.session.commit()
        with (patch.object(main, "_hitpay_create_payment_request", return_value={"id": "new-link", "url": HOSTED_URL}) as create,
              patch.object(main, "_close_archived_hitpay_link") as cleanup,
              patch.object(main, "_hitpay_retrieve_payment_request", side_effect=requests.Timeout) as retrieve):
            result = self._checkout(order_id)
        self.assertEqual(result.status_code, 200, result.text)
        self.assertEqual(result.json()["hitpay_payment_request_id"], "new-link")
        self.assertEqual(create.call_args.kwargs["amount_cents"], 1280)
        cleanup.assert_called_once_with(f"pos-order-{order_id}")
        retrieve.assert_not_called()

    def test_staff_switches_to_terminal_records_payment_then_closes_table(self):
        order_id = self._draft()
        path = f"/orders/{order_id}/prepare-terminal-payment"
        self.assertIn(self.client.post(path).status_code, {401, 403})
        other_tenant = models.Tenant(name="Other terminal QA tenant")
        self.session.add(other_tenant)
        self.session.flush()
        other_user = models.User(email=f"other-terminal-{uuid4().hex}@sakorio.sg", hashed_password="unused",
                                 full_name="Other tenant owner", tenant_id=other_tenant.id, role=models.UserRole.owner)
        self.session.add(other_user)
        self.session.commit()
        foreign_token = security.create_access_token({"sub": other_user.email, "tenant_id": other_tenant.id,
            "token_version": other_user.token_version}, expires_delta=timedelta(minutes=5))
        self.assertEqual(self.client.post(path, headers={"Authorization": f"Bearer {foreign_token}"}).status_code, 404)
        provider = self._provider_payment(order_id)
        pending = provider | {"status": "pending", "payments": []}
        with (patch.object(main, "Session", side_effect=lambda *_: self._test_cleanup_session()),
              patch.object(main, "_hitpay_create_payment_request", return_value={"id": pending["id"], "url": HOSTED_URL}),
              patch.object(main, "_hitpay_retrieve_payment_request", return_value=pending),
              patch.object(main, "_hitpay_delete_incomplete_request", side_effect=requests.Timeout) as close):
            self.assertEqual(self._checkout(order_id).status_code, 200)
            switched = self.client.post(path, headers=self.headers)
            self.assertEqual(switched.status_code, 200, switched.text)
            self.assertEqual(switched.json()["total_cents"], 2560)
            close.assert_called_once()
            self.assertEqual(self.client.post(path, headers=self.headers).json()["status"], "terminal_ready")
        terminal_order = self.session.get(models.Order, order_id, populate_existing=True)
        self.assertTrue(terminal_order.staff_terminal_checkout)
        self.assertTrue(terminal_order.hitpay_checkout_superseded)
        self.assertEqual(terminal_order.hitpay_payment_request_id, provider["id"])
        self.assertIsNone(terminal_order.hitpay_checkout_url)
        current = self.client.get(f"/menu/{self.token}/order", params={"qr_access": self.qr}).json()["order"]
        self.assertTrue(current["staff_terminal_checkout"])
        self.assertFalse(current["online_checkout_started"])
        self.assertEqual(self._checkout(order_id).status_code, 409)
        self.assertEqual(self._confirm(order_id).status_code, 409)
        self.assertEqual(self.client.delete(f"/menu/{self.token}/order/{order_id}", params={"qr_access": self.qr}).status_code, 409)
        self.assertEqual(self._all_print_jobs(order_id), [])
        close_table = f"/tables/{self.table_id}/close"
        self.assertEqual(self.client.post(close_table, headers=self.headers, json={"confirm_served": True}).status_code, 400)
        pay_path = f"/orders/{order_id}/mark-paid"
        self.assertEqual(self.client.put(pay_path, headers=self.headers, json={"payment_method": "cash", "expected_total_cents": 2560}).status_code, 409)
        self.assertEqual(self.client.put(pay_path, headers=self.headers, json={"payment_method": "terminal", "expected_total_cents": 2559}).status_code, 409)
        pay = self.client.put(pay_path, headers=self.headers, json={"payment_method": "terminal", "expected_total_cents": 2560})
        self.assertEqual(pay.status_code, 200, pay.text)
        self.assertEqual(pay.json()["payment_method"], "terminal")
        self.assertEqual(len(self._prep_jobs(order_id)), 2)
        self._assert_late_hitpay_needs_review(order_id, provider)
        self.assertEqual(len(self._prep_jobs(order_id)), 2)
        self.assertEqual(self.session.get(models.Order, order_id, populate_existing=True).payment_method, "terminal")
        self.assertNotEqual(self.client.put(pay_path, headers=self.headers, json={"payment_method": "terminal", "expected_total_cents": 2560}).status_code, 200)
        self.assertEqual(len(self._prep_jobs(order_id)), 2)
        self.assertEqual(self.client.post(close_table, headers=self.headers).status_code, 409)
        closed = self.client.post(close_table, headers=self.headers, json={"confirm_served": True})
        self.assertEqual(closed.status_code, 200, closed.text)
        self.assertEqual(closed.json()["finalized_kitchen_items"], 1)
        self.assertFalse(self.session.get(models.Table, self.table_id, populate_existing=True).is_active)

    def _assert_late_hitpay_needs_review(self, order_id, provider):
        payload = json.dumps(provider).encode()
        with patch.object(main, "_hitpay_retrieve_payment_request", return_value=provider):
            result = self.client.post("/payments/hitpay/webhook", content=payload, headers={
                "Hitpay-Signature": hmac.new(b"qa-salt", payload, hashlib.sha256).hexdigest(),
                "Hitpay-Event-Type": "payment_request.completed",
            })
        self.assertEqual(result.status_code, 200, result.text)
        self.assertEqual(result.json(), {"status": "manual_review", "order_id": order_id})
        self.assertIsNotNone(self.session.get(models.RetiredHitPayCheckout, provider["reference_number"]).verified_paid_at)

    def test_terminal_override_without_provider_and_late_capture_before_recording(self):
        order_id = self._draft()
        paid = self._provider_payment(order_id)
        with (patch.object(main, "_hitpay_create_payment_request", return_value={"id": paid["id"], "url": HOSTED_URL}),
              patch.object(main, "_hitpay_retrieve_payment_request", side_effect=requests.Timeout) as retrieve,
              patch.object(main, "_close_cancelled_hitpay_link") as cleanup):
            self.assertEqual(self._checkout(order_id).status_code, 200)
            result = self.client.post(f"/orders/{order_id}/prepare-terminal-payment", headers=self.headers)
            retrieve.assert_not_called()
            cleanup.assert_called_once_with(order_id)
        self.assertEqual(result.status_code, 200, result.text)
        self._assert_late_hitpay_needs_review(order_id, paid)
        order = self.session.get(models.Order, order_id, populate_existing=True)
        self.assertTrue(order.staff_terminal_checkout)
        self.assertIsNone(order.paid_at)
        with patch.object(main, "is_morinaga", return_value=True):
            result = self.client.post(f"/orders/{order_id}/clear-unpaid", headers=self.headers,
                json={"reason": "Bill looks unpaid", "expected_item_ids": [i.id for i in order.items]})
        self.assertEqual(result.status_code, 409)
        self.assertIn("earlier link", result.json()["detail"])
        self.assertEqual(self._all_print_jobs(order_id), [])

    def test_sakorio_confirmed_online_payment_cannot_switch_to_terminal(self):
        order_id = self._draft()
        paid = self._provider_payment(order_id)
        with (patch.object(main, "_hitpay_create_payment_request", return_value={"id": paid["id"], "url": HOSTED_URL}),
              patch.object(main, "_hitpay_retrieve_payment_request", return_value=paid)):
            self.assertEqual(self._checkout(order_id).status_code, 200)
            self.assertEqual(self._confirm(order_id).status_code, 200)
        self.assertEqual(self.client.post(f"/orders/{order_id}/prepare-terminal-payment", headers=self.headers).status_code, 409)
        self.assertEqual(self.session.get(models.Order, order_id, populate_existing=True).payment_method, "hitpay")

    def test_terminal_switch_during_provider_link_creation_does_not_return_old_url(self):
        order_id = self._draft()

        def switch_during_create(**_kwargs):
            result = self.client.post(f"/orders/{order_id}/prepare-terminal-payment", headers=self.headers)
            self.assertEqual(result.status_code, 200, result.text)
            return {"id": "old-in-flight", "url": HOSTED_URL}

        with (patch.object(main, "_hitpay_create_payment_request", side_effect=switch_during_create),
              patch.object(main, "_close_cancelled_hitpay_link") as cleanup):
            result = self._checkout(order_id)
        self.assertEqual(result.status_code, 409, result.text)
        self.assertNotIn(HOSTED_URL, result.text)
        self.assertEqual(cleanup.call_count, 2)
        order = self.session.get(models.Order, order_id, populate_existing=True)
        self.assertEqual(order.hitpay_payment_request_id, "old-in-flight")
        self.assertIsNone(order.hitpay_checkout_url)

    def test_remove_one_during_checkout_creation_retires_result(self):
        order_id, path = self._two_line_draft()

        def remove_during_create(**_kwargs):
            result = self.client.delete(path, params={"qr_access": self.qr})
            self.assertEqual(result.status_code, 200, result.text)
            return {"id": "in-flight", "url": HOSTED_URL}

        with (patch.object(main, "_hitpay_create_payment_request", side_effect=remove_during_create),
              patch.object(main, "_close_archived_hitpay_link") as close):
            checkout = self._checkout(order_id)
        self.assertEqual(checkout.status_code, 409, checkout.text)
        self.assertNotIn(HOSTED_URL, checkout.text)
        self.assertEqual(close.call_count, 2)
        order = self.session.get(models.Order, order_id, populate_existing=True)
        self.assertFalse(order.hitpay_checkout_superseded)
        self.assertIsNone(order.hitpay_payment_request_id)
        retired = self.session.get(models.RetiredHitPayCheckout, f"pos-order-{order_id}")
        self.assertEqual(retired.request_id, "in-flight")
        self.assertIsNone(order.hitpay_checkout_url)
        self.assertEqual(self._all_print_jobs(order_id), [])

    def test_customer_cancel_does_not_wait_for_hitpay_and_late_completion_cannot_print(self):
        order_id = self._draft()
        provider = self._provider_payment(order_id)
        with (patch.object(main, "_hitpay_create_payment_request", return_value={"id": provider["id"], "url": HOSTED_URL}),
              patch.object(main, "_hitpay_retrieve_payment_request", side_effect=requests.Timeout) as retrieve,
              patch.object(main, "_close_cancelled_hitpay_link") as cleanup):
            self.assertEqual(self._checkout(order_id).status_code, 200)
            path = f"/menu/{self.token}/order/{order_id}"
            self.assertEqual(self.client.delete(path).status_code, 403)
            cleanup.assert_not_called()
            result = self.client.delete(path, params={"qr_access": self.qr})
            self.assertEqual(result.status_code, 200, result.text)
            self.assertEqual(self.client.delete(path, params={"qr_access": self.qr}).status_code, 200)
            cleanup.assert_called_once_with(order_id)
            retrieve.assert_not_called()
            self.assertEqual(self._checkout(order_id).status_code, 409)
        payload = json.dumps(provider).encode()
        with patch.object(main, "_hitpay_retrieve_payment_request", return_value=provider):
            result = self.client.post("/payments/hitpay/webhook", content=payload, headers={
                "Hitpay-Signature": hmac.new(b"qa-salt", payload, hashlib.sha256).hexdigest(),
                "Hitpay-Event-Type": "payment_request.completed",
            })
            self.assertEqual(result.status_code, 200, result.text)
            self.assertEqual(result.json()["status"], "manual_review")
        order = self.session.get(models.Order, order_id, populate_existing=True)
        self.assertEqual(order.status, models.OrderStatus.cancelled)
        self.assertIsNone(order.paid_at)
        self.assertEqual(self._all_print_jobs(order_id), [])
        self.assertNotEqual(self._draft(key="new-after-cancel"), order_id)

    def test_hitpay_create_in_flight_cannot_return_link_after_cancel(self):
        order_id = self._draft()

        def cancel_during_create(**_kwargs):
            result = self.client.delete(f"/menu/{self.token}/order/{order_id}", params={"qr_access": self.qr})
            self.assertEqual(result.status_code, 200, result.text)
            return {"id": "req-cancel-during-create", "url": HOSTED_URL}

        with (patch.object(main, "_hitpay_create_payment_request", side_effect=cancel_during_create),
              patch.object(main, "_close_cancelled_hitpay_link") as cleanup):
            checkout = self._checkout(order_id)
        self.assertEqual(checkout.status_code, 409, checkout.text)
        self.assertNotIn(HOSTED_URL, checkout.text)
        self.assertEqual(cleanup.call_count, 2)
        order = self.session.get(models.Order, order_id, populate_existing=True)
        self.assertEqual(order.status, models.OrderStatus.cancelled)
        self.assertEqual(order.hitpay_payment_request_id, "req-cancel-during-create")
        self.assertIsNone(order.hitpay_checkout_url)
        self.assertEqual(self._all_print_jobs(order_id), [])

    def test_cancel_pending_response_without_payments_uses_provider_closure(self):
        order_id = self._draft()
        provider = self._provider_payment(order_id)
        pending = {k: v for k, v in provider.items() if k != "payments"} | {"status": "pending"}
        deleted = requests.Response()
        deleted.status_code = 200
        deleted._content = b'{"success":true}'
        with (patch.object(main, "Session", return_value=self._test_cleanup_session()),
              patch.object(main, "_hitpay_create_payment_request", return_value={"id": provider["id"], "url": HOSTED_URL}),
              patch.object(main, "_hitpay_retrieve_payment_request", return_value=pending),
              patch.object(main.requests, "delete", return_value=deleted) as close):
            self.assertEqual(self._checkout(order_id).status_code, 200)
            cancelled = self.client.delete(f"/menu/{self.token}/order/{order_id}", params={"qr_access": self.qr})
            self.assertEqual(cancelled.status_code, 200, cancelled.text)
            close.assert_called_once()
        self.assertEqual(self._all_print_jobs(order_id), [])

    def _test_cleanup_session(self):
        # The production job uses a fresh committed DB session; use this test's
        # rollback-bound data while exercising the background task in TestClient.
        from contextlib import nullcontext
        return nullcontext(self.session)

    def test_cancel_without_provider_closure_still_removes_order(self):
        order_id = self._draft()
        provider = {**self._provider_payment(order_id), "status": "pending", "payments": []}
        with (patch.object(main, "Session", return_value=self._test_cleanup_session()),
              patch.object(main, "_hitpay_create_payment_request", return_value={"id": provider["id"], "url": HOSTED_URL}),
              patch.object(main, "_hitpay_retrieve_payment_request", return_value=provider),
              patch.object(main.requests, "delete", side_effect=requests.Timeout) as close):
            self.assertEqual(self._checkout(order_id).status_code, 200)
            result = self.client.delete(f"/menu/{self.token}/order/{order_id}", params={"qr_access": self.qr})
        self.assertEqual(result.status_code, 200, result.text)
        close.assert_called_once()
        order = self.session.get(models.Order, order_id, populate_existing=True)
        self.assertEqual(order.status, models.OrderStatus.cancelled)
        self.assertEqual(order.hitpay_payment_request_id, provider["id"])
        self.assertEqual(self._all_print_jobs(order_id), [])

    def test_last_item_removal_leaves_table_orderable_without_payment(self):
        order_id = self._draft()
        item = self.session.exec(select(models.OrderItem).where(models.OrderItem.order_id == order_id)).one()
        with (patch.object(main, "_hitpay_create_payment_request", return_value={"id": "req-last", "url": HOSTED_URL}),
              patch.object(main, "_close_cancelled_hitpay_link") as cleanup):
            self.assertEqual(self._checkout(order_id).status_code, 200)
            response = self.client.delete(f"/menu/{self.token}/order/{order_id}/items/{item.id}",
                                          params={"qr_access": self.qr})
            cleanup.assert_called_once_with(order_id)
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()["items_remaining"], 0)
        self.assertEqual(self._all_print_jobs(order_id), [])
        self.assertNotEqual(self._draft(key="new-after-remove"), order_id)

    def test_last_item_cancel_late_capture_then_separate_sale(self):
        # C8: order disappears from the active table before the original bank return.
        product = self.session.get(models.Product, self.product_id)
        product.price_cents = 1127
        self.session.commit()
        order_id = self._draft()
        item = self.session.exec(select(models.OrderItem).where(models.OrderItem.order_id == order_id)).one()
        item.added_by_session = "original-phone"
        self.session.commit()
        provider = self._provider_payment(order_id) | {"amount": "22.54"}
        provider["payments"][0].update(amount="22.54", created_at="2026-12-18T12:26:51+08:00")
        path = f"/menu/{self.token}/order/{order_id}/items/{item.id}"
        with (patch.object(main, "_hitpay_create_payment_request", return_value={"id": provider["id"], "url": HOSTED_URL}),
              patch.object(main, "_close_cancelled_hitpay_link")):
            self.assertEqual(self._checkout(order_id).status_code, 200)
            for phone in ("second-phone", ""):
                params = {"qr_access": self.qr, "session_id": phone}
                self.assertEqual(self.client.delete(path, params=params).status_code, 409)
                self.assertEqual(self.client.delete(path.split("/items")[0], params=params).status_code, 409)
                self.assertEqual(self.client.put(path, params=params, json={"quantity": 3}).status_code, 409)
                view = self.client.get(f"/menu/{self.token}/order", params=params).json()["order"]
                self.assertFalse(view["can_edit_checkout"])
                self.assertNotIn("original-phone", json.dumps(view))
            self.assertEqual(self.client.delete(path, params={"qr_access": self.qr, "session_id": "original-phone"}).status_code, 200)
        replacement = self._draft(key="other-guest")
        with patch.object(main, "_hitpay_retrieve_payment_request", return_value=provider) as get:
            for _ in range(2):
                response = self._confirm(order_id)
                self.assertEqual(response.status_code, 409)
                self.assertEqual(response.json()["detail"]["code"], "HITPAY_CAPTURED_FOR_REVIEW")
            self._assert_late_hitpay_needs_review(order_id, provider)
            get.assert_called_once()
        self.assertEqual(self.session.get(models.Table, self.table_id).active_order_id, replacement)
        self.assertEqual(self._all_print_jobs(order_id), [])
        self.assertEqual(self._all_print_jobs(replacement), [])
        self.assertIsNone(self.session.get(models.Order, order_id).paid_at)
        url = "/reports/hitpay-reviews"
        self.assertIn(self.client.get(url).status_code, (401, 403))
        reviews = self.client.get(url, headers=self.headers).json()
        self.assertEqual(len(reviews), 1)
        self.assertEqual(reviews[0]["amount_cents"], 2254)
        self.assertEqual(reviews[0]["table_name"], "QA table")
        self.assertEqual(reviews[0]["reference"], provider["reference_number"])
        self.assertNotIn(provider["id"], json.dumps(reviews))
        tenant = self.session.get(models.Tenant, product.tenant_id)
        tenant.timezone = "Asia/Singapore"
        self.session.commit()
        def report(start, end):
            return self.client.get("/reports/sales", headers=self.headers, params={
                "from_date": "2026-12-18", "to_date": "2026-12-18", "from_time": start, "to_time": end,
            }).json()
        data = report("12:15", "12:30")
        self.assertEqual(data["hitpay_reviews"][0]["local_time"], "2026-12-18 12:26:51")
        self.assertEqual(data["summary"]["total_collected_cents"], 0)
        self.assertEqual(report("12:30", "13:00")["hitpay_reviews"], [])

    def test_upgrade_recovers_old_cancelled_checkout_only_for_its_tenant(self):
        order_id = self._draft()
        provider = self._provider_payment(order_id)
        with patch.object(main, "_hitpay_create_payment_request", return_value={"id": provider["id"], "url": HOSTED_URL}):
            self.assertEqual(self._checkout(order_id).status_code, 200)
        order = self.session.get(models.Order, order_id)
        order.status = models.OrderStatus.cancelled
        self.session.get(models.Table, self.table_id).active_order_id = None
        self.session.commit()
        ref = provider["reference_number"]
        self.assertIsNone(self.session.get(models.RetiredHitPayCheckout, ref))
        path = Path(__file__).resolve().parents[1] / "migrations"
        sql = (path / "20261218050000_track_late_hitpay.sql").read_text(encoding="utf-8")
        for _ in range(2):
            for statement in MigrationRunner(path)._split_sql_statements(sql):
                self.session.execute(text(statement))
            self.session.commit()
        row = self.session.get(models.RetiredHitPayCheckout, ref)
        self.assertIsNotNone(row.next_check_at)
        self.assertIsNone(row.verified_paid_at)
        row.next_check_at = datetime.now(timezone.utc) - timedelta(days=90)
        self.session.commit()
        with (patch.object(main, "Session", side_effect=lambda *_: self._test_cleanup_session()),
              patch.object(main, "_hitpay_retrieve_payment_request", return_value=provider)):
            self.assertTrue(main._check_next_retired_checkout())
        url = "/reports/hitpay-reviews"
        self.assertEqual([r["reference"] for r in self.client.get(url, headers=self.headers).json()], [ref])
        self.assertEqual(self._all_print_jobs(order_id), [])
        self.assertIsNone(self.session.get(models.Order, order_id).paid_at)
        other = models.Tenant(name="Other review QA tenant")
        self.session.add(other)
        self.session.flush()
        owner = models.User(email=f"other-review-{uuid4().hex}@sakorio.sg", hashed_password="unused",
                            full_name="Other owner", tenant_id=other.id, role=models.UserRole.owner)
        self.session.add(owner)
        self.session.commit()
        token = security.create_access_token({"sub": owner.email, "tenant_id": other.id,
            "token_version": owner.token_version}, expires_delta=timedelta(minutes=5))
        response = self.client.get(url, headers={"Authorization": f"Bearer {token}"})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), [])

    def test_late_capture_worker_recovers_without_browser_or_webhook(self):
        order_id = self._draft()
        provider = self._provider_payment(order_id)
        with (patch.object(main, "_hitpay_create_payment_request", return_value={"id": provider["id"], "url": HOSTED_URL}),
              patch.object(main, "_close_cancelled_hitpay_link")):
            self.assertEqual(self._checkout(order_id).status_code, 200)
            self.assertEqual(self.client.delete(f"/menu/{self.token}/order/{order_id}", params={"qr_access": self.qr}).status_code, 200)
        ref = provider["reference_number"]
        with (patch.object(main, "Session", side_effect=lambda *_: self._test_cleanup_session()),
              patch.object(main, "_hitpay_retrieve_payment_request", side_effect=[
                  requests.Timeout, provider | {"currency": "USD"}, provider | {"amount": "0.10"},
                  provider | {"reference_number": "other"}, provider | {"id": "unrelated"}, provider,
              ]) as get):
            for attempt in range(6):
                row = self.session.get(models.RetiredHitPayCheckout, ref, populate_existing=True)
                self.assertIsNone(row.verified_paid_at)
                row.next_check_at = datetime.now(timezone.utc) - timedelta(days=90)
                self.session.commit()
                self.assertTrue(main._check_next_retired_checkout())
            self.assertEqual(get.call_count, 6)
            row = self.session.get(models.RetiredHitPayCheckout, ref, populate_existing=True)
            self.assertIsNotNone(row.verified_paid_at)
            self.assertIsNone(row.next_check_at)
        self.assertEqual(self._all_print_jobs(order_id), [])

    def test_mor_d02_confirmed_terminal_payment_and_served_then_close(self):
        order_id = self._draft(staff=True)
        response = self.client.put(f"/orders/{order_id}/mark-paid",
                                   json={"payment_method": "card_terminal", "expected_total_cents": 2560}, headers=self.headers)
        self.assertEqual(response.status_code, 200, response.text)
        close = self.client.post(f"/tables/{self.table_id}/close", headers=self.headers)
        self.assertEqual(close.status_code, 409, close.text)
        item = self.session.exec(select(models.OrderItem).where(models.OrderItem.order_id == order_id)).one()
        served = self.client.put(f"/orders/{order_id}/items/{item.id}/status",
                                 json={"status": "delivered"}, headers=self.headers)
        self.assertEqual(served.status_code, 200, served.text)
        close = self.client.post(f"/tables/{self.table_id}/close", headers=self.headers)
        self.assertEqual(close.status_code, 200, close.text)
