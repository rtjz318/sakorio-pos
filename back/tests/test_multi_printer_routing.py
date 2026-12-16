"""PostgreSQL routing coverage for one tablet with two station printer profiles."""

from __future__ import annotations

import hashlib
from datetime import datetime, timedelta, timezone

from pg_client_mixin import PgClientTestCase
from sqlmodel import select

from app import models


class TestMultiPrinterRouting(PgClientTestCase):
    def setUp(self) -> None:
        super().setUp()
        tenant = models.Tenant(name="Two Printer Ramen", print_restaurant_receipt_copy=True)
        self.session.add(tenant)
        self.session.commit()
        self.session.refresh(tenant)

        ramen_station = models.KitchenStation(
            tenant_id=tenant.id,
            name="Ramen — Printer 1",
            display_route="kitchen",
        )
        other_station = models.KitchenStation(
            tenant_id=tenant.id,
            name="Other Food & Drinks — Printer 2",
            display_route="kitchen",
        )
        table = models.Table(tenant_id=tenant.id, name="T01")
        self.session.add(ramen_station)
        self.session.add(other_station)
        self.session.add(table)
        self.session.commit()
        self.session.refresh(ramen_station)
        self.session.refresh(other_station)
        self.session.refresh(table)

        order = models.Order(tenant_id=tenant.id, table_id=table.id)
        self.session.add(order)
        self.session.commit()
        self.session.refresh(order)
        self.order_id = order.id

        self.ramen_token = "ramen-printer-token"
        self.other_token = "other-printer-token"
        self.session.add(
            models.PrinterAgent(
                tenant_id=tenant.id,
                name="Printer 1",
                token_hash=_hash(self.ramen_token),
                kitchen_station_id=ramen_station.id,
                receives_customer_receipts=False,
            )
        )
        self.session.add(
            models.PrinterAgent(
                tenant_id=tenant.id,
                name="Printer 2",
                token_hash=_hash(self.other_token),
                kitchen_station_id=other_station.id,
                receives_customer_receipts=True,
            )
        )
        self.session.add(
            models.PrintJob(
                tenant_id=tenant.id,
                order_id=order.id,
                kitchen_station_id=ramen_station.id,
                job_type="kitchen_receipt",
                dedupe_key=f"routing:{order.id}:ramen",
                payload={"station_name": ramen_station.name, "items": [{"name": "Ramen"}]},
            )
        )
        self.session.add(
            models.PrintJob(
                tenant_id=tenant.id,
                order_id=order.id,
                kitchen_station_id=other_station.id,
                job_type="kitchen_receipt",
                dedupe_key=f"routing:{order.id}:fried",
                payload={"station_name": other_station.name, "items": [{"name": "Karaage"}]},
            )
        )
        for copy in ("Customer Copy", "Restaurant Copy"):
            self.session.add(models.PrintJob(
                tenant_id=tenant.id, order_id=order.id, job_type="customer_receipt",
                dedupe_key=f"routing:{order.id}:{copy}",
                payload={"receipt_type": "CUSTOMER RECEIPT", "station_name": copy, "items": [{"name": "Ramen"}]},
            ))
        self.session.add(models.PrintJob(
            tenant_id=tenant.id, order_id=order.id, job_type="customer_receipt",
            dedupe_key=f"routing:{order.id}:unpaid",
            payload={"receipt_type": "UNPAID BILL", "station_name": "AMOUNT DUE: SGD 12.80"},
        ))
        self.session.commit()

    def test_printer_two_gets_other_station_and_customer_receipt_only(self) -> None:
        response = self.client.post(
            "/printer-agent/jobs/lease?limit=5",
            headers={"X-Printer-Agent-Token": self.other_token},
        )
        self.assertEqual(response.status_code, 200, response.text)
        jobs = response.json()
        self.assertEqual({job["job_type"] for job in jobs}, {"kitchen_receipt", "customer_receipt"})
        self.assertEqual(len(jobs), 4)
        self.assertEqual({job["payload"]["station_name"] for job in jobs if job["payload"].get("receipt_type") == "CUSTOMER RECEIPT"},
                         {"Customer Copy", "Restaurant Copy"})
        self.assertEqual(sum(job["payload"].get("receipt_type") == "UNPAID BILL" for job in jobs), 1)
        self.assertNotIn("Ramen — Printer 1", {job["payload"]["station_name"] for job in jobs})

        ramen_response = self.client.post(
            "/printer-agent/jobs/lease?limit=5",
            headers={"X-Printer-Agent-Token": self.ramen_token},
        )
        self.assertEqual(ramen_response.status_code, 200, ramen_response.text)
        ramen_jobs = ramen_response.json()
        self.assertEqual(len(ramen_jobs), 1)
        self.assertEqual(ramen_jobs[0]["payload"]["station_name"], "Ramen — Printer 1")

    def test_offline_station_does_not_block_paid_copies_indefinitely_or_delay_unpaid_bill(self):
        copies = self.session.exec(select(models.PrintJob).where(
            models.PrintJob.order_id == self.order_id,
            models.PrintJob.job_type == "customer_receipt",
        )).all()
        paid = [job for job in copies if job.payload["receipt_type"] == "CUSTOMER RECEIPT"]
        for job in paid:
            job.payload = {**job.payload, "print_profile": "morinaga-v1"}
        self.session.commit()
        headers = {"X-Printer-Agent-Token": self.other_token}
        first = self.client.post("/printer-agent/jobs/lease", headers=headers).json()
        self.assertEqual([job["payload"].get("receipt_type") for job in first], [None, "UNPAID BILL"])
        for job in paid:
            job.created_at = datetime.now(timezone.utc) - timedelta(seconds=61)
        self.session.commit()
        fallback = self.client.post("/printer-agent/jobs/lease", headers=headers).json()
        self.assertEqual({job["id"] for job in fallback}, {job.id for job in paid})


def _hash(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


if __name__ == "__main__":
    import unittest

    unittest.main()
