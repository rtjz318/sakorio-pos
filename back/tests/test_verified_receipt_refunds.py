"""Phase E use cases against rollback-only PostgreSQL, with a mocked merchant."""
from datetime import date, datetime, timedelta, timezone
from unittest.mock import patch
from uuid import uuid4

import requests
from pg_client_mixin import PgClientTestCase
from sqlmodel import select

from app import models, receipt_refund_routes, security
from app.settings import settings


class TestVerifiedRefunds(PgClientTestCase):
    def setUp(self):
        super().setUp()
        tenant = models.Tenant(
            name="Morinaga refund QA", currency_code="SGD", timezone="Asia/Singapore",
            prices_include_tax=False, service_charge_percent=10,
            hitpay_mode="sandbox", hitpay_api_key="test-merchant-key",
        )
        self.session.add(tenant)
        self.session.flush()
        tax = models.Tax(tenant_id=tenant.id, name="Tax", rate_percent=9, valid_from=date(2020, 1, 1))
        self.session.add(tax)
        self.session.flush()
        tenant.default_tax_id = tax.id
        self.session.add(tenant)
        self.tenant_id = tenant.id
        self.tax_id = tax.id
        self.owner = self._account(tenant.id, models.UserRole.owner)
        self.waiter = self._account(tenant.id, models.UserRole.waiter)
        other = models.Tenant(name="Different restaurant")
        self.session.add(other)
        self.session.flush()
        self.other = self._account(other.id, models.UserRole.admin)
        self.session.commit()
        self.enterContext(patch.object(settings, "verified_refunds_tenant_id", tenant.id))
        self.enterContext(patch.object(settings, "paid_first_tenant_id", tenant.id))

    def _account(self, tenant_id, role):
        email = f"refund-qa-{uuid4().hex}@sakorio.sg"
        user = models.User(email=email, full_name="Refund QA", hashed_password="not used", tenant_id=tenant_id, role=role)
        self.session.add(user)
        self.session.flush()
        token = security.create_access_token(
            {"sub": email, "tenant_id": tenant_id, "token_version": user.token_version},
            expires_delta=timedelta(minutes=10),
        )
        return {"Authorization": f"Bearer {token}"}

    def _sale(self, *, hitpay=False, paid=True):
        floor = models.Floor(name="QA", tenant_id=self.tenant_id)
        self.session.add(floor)
        self.session.flush()
        table = models.Table(name="Q01", tenant_id=self.tenant_id, floor_id=floor.id,
                             is_active=True, activated_at=datetime.now(timezone.utc))
        product = models.Product(name="Ramen with large noodles", price_cents=1380,
                                 tenant_id=self.tenant_id, tax_id=self.tax_id)
        self.session.add_all([table, product])
        self.session.commit()
        response = self.client.post("/orders/staff", headers=self.owner, json={
            "table_id": table.id, "items": [{"product_id": product.id, "quantity": 3}],
        })
        self.assertEqual(response.status_code, 200, response.text)
        order_id = response.json()["order_id"]
        item = self.session.exec(select(models.OrderItem).where(models.OrderItem.order_id == order_id)).one()
        if paid:
            payment = self.client.put(f"/orders/{order_id}/mark-paid", headers=self.owner,
                                      json={"payment_method": "cash", "expected_total_cents": 4964})
            self.assertEqual(payment.status_code, 200, payment.text)
        charge_id = str(uuid4())
        if hitpay:
            order = self.session.get(models.Order, order_id)
            order.payment_method = "hitpay"
            order.hitpay_charge_id = charge_id
            order.refund_basis = {**order.refund_basis, "provider_mode": "sandbox"}
            self.session.add(order)
            self.session.commit()
        return order_id, item.id, charge_id

    def _preview(self, order, selection=None, headers=None):
        return self.client.post(f"/receipts/{order}/refund-preview", json=selection or {}, headers=headers or self.owner)

    def _body(self, selection, expected):
        return {**selection, "reason": "Customer refund", "request_key": str(uuid4()), "expected_cents": expected}

    def _start(self, order, body, headers=None):
        return self.client.post(f"/receipts/{order}/refunds", json=body, headers=headers or self.owner)

    def _resolve(self, order, refund, reference=None):
        return self.client.post(f"/receipts/{order}/refunds/{refund}/resolve", json={"reference": reference}, headers=self.owner)

    def _receipt(self, order):
        result = self.client.get("/orders", headers=self.owner, params={"include_refunds": "true"})
        self.assertEqual(result.status_code, 200, result.text)
        return next(receipt for receipt in result.json() if receipt["id"] == order)

    def _report(self, date_str):
        result = self.client.get("/reports/sales", headers=self.owner, params={"from_date": date_str, "to_date": date_str})
        self.assertEqual(result.status_code, 200, result.text)
        return result.json()

    def _jobs(self, order):
        return len(self.session.exec(select(models.PrintJob.id).where(models.PrintJob.order_id == order)).all())

    def test_mor_e01_verified_hitpay_partial_then_full_with_exact_gst_and_service(self):
        order, item, charge = self._sale(hitpay=True)
        original = self._receipt(order)
        paid = original["total_cents"]
        jobs = self._jobs(order)
        selection = {"item_id": item, "quantity": 1}
        preview = self._preview(order, selection).json()
        self.assertEqual((preview["subtotal_cents"], preview["service_charge_cents"], preview["tax_cents"]), (1380, 138, 136))
        self.assertEqual(paid, 4964)
        already_refunded = 0
        for choice, amount in [(selection, 1654), ({}, paid - 1654)]:
            with patch.object(receipt_refund_routes, "_hitpay_api", side_effect=[
                {"id": charge, "amount": "49.64", "refunded_amount": already_refunded / 100, "currency": "SGD", "status": "succeeded"},
                {"id": str(uuid4()), "payment_id": charge, "amount_refunded": amount / 100,
                 "total_amount": "49.64", "currency": "SGD", "status": "succeeded"},
            ]) as provider:
                body = self._body(choice, amount)
                refund = self._start(order, body)
                self.assertEqual(refund.status_code, 200, refund.text)
                self.assertEqual(refund.json()["state"], "succeeded")
                self.assertEqual(self._start(order, body).json()["id"], refund.json()["id"])
                self.assertEqual(provider.call_count, 2)
                self.assertEqual(provider.call_args.kwargs["payload"]["payment_id"], charge)
                self.assertNotEqual(provider.call_args.kwargs["key"], body["request_key"])
            already_refunded += amount
            self.assertEqual(self._receipt(order)["net_total_cents"], paid - already_refunded)
        self.assertEqual(self._preview(order).status_code, 409)
        self.assertEqual(self._jobs(order), jobs)
        self.assertEqual(self._receipt(order)["items"][0]["status"], original["items"][0]["status"])

    def test_mor_e02_timeout_does_not_repost_or_reduce_reports_until_verified(self):
        order, item, charge = self._sale(hitpay=True)
        selection = {"item_id": item, "quantity": 1}
        amount = self._preview(order, selection).json()["amount_cents"]
        body = self._body(selection, amount)
        charge_data = {"id": charge, "amount": 49.64, "refunded_amount": 0, "currency": "SGD", "status": "succeeded"}
        date_str = (datetime.now(timezone.utc) + timedelta(hours=8)).date().isoformat()
        with patch.object(receipt_refund_routes, "_hitpay_api", side_effect=[charge_data, requests.Timeout()]) as provider:
            attempt = self._start(order, body).json()
            self.assertEqual(attempt["state"], "pending")
            self.assertEqual(self._start(order, body).json()["id"], attempt["id"])
            self.assertEqual(self._start(order, self._body(selection, amount)).status_code, 409)
            self.assertEqual(provider.call_count, 2)
        self.assertEqual(self._receipt(order)["refunded_cents"], 0)
        self.assertEqual(self._report(date_str)["summary"]["total_collected_cents"], 4964)
        refund_ref = str(uuid4())
        result = {"id": refund_ref, "payment_id": charge, "amount_refunded": amount / 100,
                  "total_amount": 49.64, "currency": "SGD", "status": "succeeded"}
        with patch.object(receipt_refund_routes, "_hitpay_api", return_value={**result, "amount_refunded": 0.01}):
            self.assertEqual(self._resolve(order, attempt["id"], refund_ref).json()["state"], "pending")
        tomorrow = (datetime.now(timezone.utc) + timedelta(days=1)).replace(microsecond=0)
        with patch.object(receipt_refund_routes, "_hitpay_api", return_value={**result, "refunded_at": tomorrow.isoformat()}):
            self.assertEqual(self._resolve(order, attempt["id"], refund_ref).json()["state"], "succeeded")
        original_day = self._report(date_str)["summary"]
        self.assertEqual(original_day["total_collected_cents"], 4964 - amount)
        self.assertEqual(original_day["verified_refunds_by_date_cents"], 0)
        refund_day = (tomorrow + timedelta(hours=8)).date().isoformat()
        self.assertEqual(self._report(refund_day)["summary"]["verified_refunds_by_date_cents"], amount)

    def test_mor_e03_cash_reversal_requires_reference_and_manager(self):
        order, item, _charge = self._sale()
        selection = {"item_id": item, "quantity": 1}
        amount = self._preview(order, selection).json()["amount_cents"]
        body = self._body(selection, amount)
        self.assertEqual(self._start(order, body, self.waiter).status_code, 403)
        self.assertEqual(self._start(order, body, self.other).status_code, 404)
        self.assertEqual(self._start(order, {**body, "expected_cents": 1}).status_code, 409)
        self.assertEqual(self.client.post(f"/receipts/{order}/void", json={"reason": "Test void"}, headers=self.owner).status_code, 409)
        response = self._start(order, body)
        self.assertEqual(response.status_code, 200, response.text)
        pending = response.json()
        self.assertEqual(pending["state"], "manual_required")
        self.assertEqual(self._receipt(order)["refunded_cents"], 0)
        self.assertEqual(self._resolve(order, pending["id"]).status_code, 422)
        self.assertEqual(self._resolve(order, pending["id"], "cash-log-001").json()["state"], "succeeded")
        self.assertEqual(self._resolve(order, pending["id"], "cash-log-001").json()["state"], "succeeded")
        self.assertEqual(self._receipt(order)["refunded_cents"], amount)
        unpaid, unpaid_item, _ = self._sale(paid=False)
        self.assertEqual(self._preview(unpaid, {"item_id": unpaid_item, "quantity": 1}).status_code, 409)

    def test_refund_after_singapore_midnight_is_not_deducted_twice(self):
        order, item, _ = self._sale()
        sale = self.session.get(models.Order, order)
        sale.paid_at = datetime(2026, 12, 16, 15, 59, tzinfo=timezone.utc)
        self.session.commit()
        selection = {"item_id": item, "quantity": 1}
        pending = self._start(order, self._body(selection, 1654)).json()
        self.assertEqual(self._report("2026-12-16")["summary"]["total_collected_cents"], 4964)
        self.assertEqual(self._resolve(order, pending["id"], "cash-midnight").status_code, 200)
        refund = self.session.get(models.ReceiptRefund, pending["id"])
        refund.resolved_at = datetime(2026, 12, 16, 16, 1, tzinfo=timezone.utc)
        self.session.commit()
        before = self._report("2026-12-16")["summary"]
        after = self._report("2026-12-17")["summary"]
        both = self.client.get("/reports/sales", headers=self.owner, params={
            "from_date": "2026-12-16", "to_date": "2026-12-17",
        }).json()["summary"]
        self.assertEqual([s["total_collected_cents"] for s in (before, after, both)], [3310, 0, 3310])
        self.assertEqual([s["verified_refunds_by_date_cents"] for s in (before, after, both)], [0, 1654, 1654])

    def test_mor_e04_existing_external_refund_and_historical_charge_block(self):
        order, item, charge = self._sale(hitpay=True)
        selection = {"item_id": item, "quantity": 1}
        amount = self._preview(order, selection).json()["amount_cents"]
        with patch.object(receipt_refund_routes, "_hitpay_api", return_value={
            "id": charge, "amount": 49.64, "currency": "SGD", "refunded_amount": "1.00", "status": "succeeded",
        }) as provider:
            self.assertEqual(self._start(order, self._body(selection, amount)).status_code, 409)
            self.assertEqual(provider.call_count, 1)
        record = self.session.get(models.Order, order)
        record.hitpay_charge_id = None
        self.session.add(record)
        self.session.commit()
        self.assertEqual(self._preview(order, selection).status_code, 409)

    def test_unperformed_manual_reversal_can_be_abandoned_without_reducing_sales(self):
        order, _item, _charge = self._sale()
        amount = self._preview(order).json()["amount_cents"]
        attempt = self._start(order, self._body({}, amount)).json()
        resolved = self.client.post(
            f"/receipts/{order}/refunds/{attempt['id']}/resolve", headers=self.owner,
            json={"abandon_manual": True, "reference": "Guest kept the order"},
        )
        self.assertEqual(resolved.status_code, 200, resolved.text)
        self.assertEqual(resolved.json()["state"], "failed")
        self.assertEqual(self._receipt(order)["refunded_cents"], 0)
        self.assertEqual(self._preview(order).json()["amount_cents"], amount)
