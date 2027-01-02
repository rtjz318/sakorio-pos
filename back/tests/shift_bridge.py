"""Isolated browser integration driver. Run through test-service-shifts.cjs only."""
import datetime as dt
import hashlib
import hmac
import json
import sys
import traceback
from concurrent.futures import ThreadPoolExecutor
from uuid import uuid4
from zoneinfo import ZoneInfo

from fastapi.testclient import TestClient
from sqlalchemy import event
from sqlmodel import Session, select

import service_journeys as fixture
from dinner_bridge import a, db, m, rpc, send

SGT = ZoneInfo("Asia/Singapore")
clock = dt.datetime.now(SGT)


class Clock(dt.datetime):
    @classmethod
    def now(cls, tz=None):
        return clock.astimezone(tz) if tz else clock.replace(tzinfo=None)


# Only change the isolated service clock. JWT and printer leases use real time.
a.datetime = Clock


@event.listens_for(m.Order, "init")
def align_order_clock(target, args, kwargs):
    # The model factory otherwise uses wall time even for a future table activation.
    # A second QR round would then put the first round before its own table visit.
    kwargs.setdefault("created_at", Clock.now(dt.timezone.utc))


with Session(db.engine) as s:
    for name, sub, price in [("Asahi", "Beer", 900), ("Plum Wine", "Plum Wine", 1100),
                             ("Premium Beer", "Beer", 1200), ("Calpis Soda", "Soft Drinks", 380)]:
        s.add(m.Product(tenant_id=3, category="Drinks", name=name, subcategory=sub,
                        price_cents=price, kitchen_station_id=2, tax_id=s.get(m.Tenant, 3).default_tax_id))
    s.commit()


def checkout(**kw):
    key = uuid4().hex
    assert kw["currency"] == "SGD"
    fixture.provider[key] = dict(id=key, reference_number=a._hitpay_checkout_reference(kw["order"]),
                                 amount="%.2f" % (kw["amount_cents"] / 100), currency="SGD",
                                 status="pending", payments=[])
    return dict(id=key, url=f"https://checkout.sandbox.hit-pay.com/payment-request/{key}/checkout")


a._hitpay_create_payment_request = checkout


def dispatch(d):
    global clock
    if "clock" in d:
        clock = dt.datetime.combine(dt.datetime.now(SGT).date(), dt.time.fromisoformat(d["clock"]), SGT)
        return True
    if "approve" in d:
        rec = fixture.provider[d["approve"]]
        assert rec["amount"] == "%.2f" % (d["total"] / 100)
        rec.update(status="completed", payments=[dict(id="paid-" + rec["id"], status="succeeded",
                                                       amount=rec["amount"], currency="SGD")])
        payload = json.dumps(rec).encode()
        headers = {"Content-Type": "application/json", "Hitpay-Event-Type": "payment_request.completed",
                   "Hitpay-Signature": hmac.new(b"stub-salt", payload, hashlib.sha256).hexdigest()}
        for _ in range(d["times"]):
            r = TestClient(a.app).post("/payments/hitpay/webhook", content=payload, headers=headers)
            assert r.status_code == 200, r.text[:120]
        return rec["reference_number"]
    if d.get("sales"):
        with Session(db.engine) as s:
            return [dict(id=o.id, table=o.table_id, method=o.payment_method,
                         paid=bool(o.paid_at), released=bool(o.prep_released_at),
                         lines=[[line.product_name, line.quantity, line.price_cents,
                                 line.customization_summary or ""] for line in o.items if a._order_item_is_active(line)])
                    for o in s.exec(select(m.Order).order_by(m.Order.id))]
    return rpc(d)


def handle(d):
    try:
        send(seq=d["seq"], result=dispatch(d))
    except Exception as error:
        traceback.print_exc(limit=4)
        send(seq=d["seq"], error=type(error).__name__)


with ThreadPoolExecutor(max_workers=12) as pool:
    for line in sys.stdin:
        pool.submit(handle, json.loads(line))
