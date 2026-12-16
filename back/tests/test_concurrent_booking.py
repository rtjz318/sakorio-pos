"""Booking the last table must be atomic across independent PostgreSQL sessions."""
import json
from concurrent.futures import ThreadPoolExecutor
from datetime import date, timedelta
from threading import Barrier
from uuid import uuid4

from pg_client_mixin import TestClient, app, engine
from sqlalchemy import delete
from sqlmodel import Session, select

from app import models


def test_last_table_is_assigned_to_just_one_booking():
    days = "monday tuesday wednesday thursday friday saturday sunday".split()
    with Session(engine) as session:
        tenant = models.Tenant(
            name=f"Concurrent booking {uuid4().hex[:8]}", timezone="Asia/Singapore",
            opening_hours=json.dumps({day: {"open": "10:00", "close": "22:00"} for day in days}),
        )
        session.add(tenant)
        session.flush()
        tenant_id = tenant.id
        floor = models.Floor(tenant_id=tenant_id, name="Main")
        session.add(floor)
        session.flush()
        table = models.Table(tenant_id=tenant_id, floor_id=floor.id, name="Only", seat_count=4, is_active=False)
        session.add(table)
        session.flush()
        table_id = table.id
        session.commit()

    start = Barrier(2, timeout=10)

    def book(index):
        client = TestClient(app)
        start.wait()
        return client.post("/reservations", json={
            "tenant_id": tenant_id, "party_size": 2, "customer_name": f"Party {index}",
            "customer_phone": f"+659000010{index}",
            "reservation_date": (date.today() + timedelta(days=3)).isoformat(),
            "reservation_time": "18:00",
        })

    try:
        with ThreadPoolExecutor(max_workers=2) as pool:
            responses = list(pool.map(book, (1, 2)))
        assert sorted(r.status_code for r in responses) == [200, 400]
        assert [r.json()["table_id"] for r in responses if r.is_success] == [table_id]
        with Session(engine) as session:
            stored = session.exec(select(models.Reservation.table_id).where(
                models.Reservation.tenant_id == tenant_id
            )).all()
            assert stored == [table_id]
    finally:
        with Session(engine) as session:
            for model in (models.Reservation, models.Table, models.Floor):
                session.exec(delete(model).where(model.tenant_id == tenant_id))
            session.exec(delete(models.Tenant).where(models.Tenant.id == tenant_id))
            session.commit()
