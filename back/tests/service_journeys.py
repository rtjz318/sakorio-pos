"""Service journeys 201–300. Run in pos-back with a fresh dinnerqaNN DB_NAME.
Usage: PYTHONPATH=/app python tests/service_journeys.py [case numbers...]
No external provider or printer traffic. The bridge creates its own fixture database.
"""
import hashlib
import hmac
import json
import sys
from collections import Counter
from uuid import uuid4

import requests
from fastapi.testclient import TestClient
from sqlmodel import Session, select

import dinner_bridge as b
from dinner_bridge import a, db, m

provider = {}
offline = False


def hosted(**kw):
    assert kw["currency"] == "SGD"
    key = "fixture-" + str(len(provider) + 1)
    provider[key] = dict(id=key, reference_number=a._hitpay_checkout_reference(kw["order"]),
                         amount="%.2f" % (kw["amount_cents"] / 100), currency="SGD",
                         status="pending", payments=[])
    return dict(id=key, url=f"https://checkout.sandbox.hit-pay.com/payment-request/{key}/checkout")


def retrieve(**kw):
    rec = provider[kw["request_id"]]
    if offline and rec["status"] == "pending":
        raise requests.Timeout()
    return rec


a.publish_order_update = lambda *args, **kw: None
a._hitpay_create_payment_request = hosted
a._hitpay_retrieve_payment_request = retrieve
a._hitpay_delete_incomplete_request = lambda **kw: not offline
with Session(db.engine) as session:
    questions = {(q.product_id, q.label): str(q.id) for q in session.exec(select(m.ProductQuestion))}
    names = {p.id: p.name for p in session.exec(select(m.Product))}


def total(lines):
    amounts = [x[1] * x[0]["quantity"] for x in lines]
    service = (sum(amounts) + 5) // 10
    return sum(amounts) + service + sum((n * 9 + 50) // 100 for n in amounts + [service])


def menu(i, lunch):
    def item(pid, base, size=None, topping=None, qty=1):
        answers = {}
        unit = base
        if size:
            answers[questions[pid, "Portion" if pid == 3 else "Noodle size"]] = size
            unit += {"Large": 100, "Extra Large": 200, "4 pcs": 500}.get(size, 0)
        if topping:
            answers[questions[pid, "Additional toppings"]] = [topping]
            unit += 100 if topping == "Spring onion" else 200
        return (dict(product_id=pid, quantity=qty, expected_base_price_cents=base,
                     customization_answers=answers), unit, names[pid], [v for v in (size, topping) if v])

    large = "Free Upsize" if lunch else "Large"
    drink = 200 if lunch else 280
    return [
        [item(1, 1380, large, "Spring onion")],
        [item(2, 1480, large, "Boiled seasoned egg"), item(4, drink)],
        [item(3, 600, "4 pcs"), item(6, drink, qty=2)],
        [item(8, 1280, large), item(3, 600, "2 pcs")],
        [item(1, 1380, "Regular"), item(2, 1480, large), item(4, drink)],
        [item(1, 1380, "Extra Large", "Kimchi"), item(6, drink)],
        [item(8, 1280, "Large", "Spring onion"), item(4, drink), item(7, 1000)],
        [item(2, 1480, "Extra Large", qty=2), item(3, 600, "4 pcs")],
        [item(4, drink), item(6, drink), item(3, 600, "2 pcs")],
        [item(1, 1380, "Large"), item(8, 1280, "Extra Large"), item(3, 600, "2 pcs"), item(4, drink)],
    ][i]


def drain():
    jobs = []
    for lane in (1, 0, 1, 0):
        while batch := b.rpc({"lane": lane}):
            for job in batch:
                jobs.append((lane, job["payload"]))
                b.rpc(dict(lane=lane, finish=job["id"], token=job["lease_token"]))
    return jobs


def run(n):
    global offline
    flow, variant = divmod(n - 201, 10)
    lunch = variant < 5 and flow != 8
    online = flow < 4 or flow == 9
    offline = flow == 1
    tab = b.tabs[(n - 201) % 20]
    guest = TestClient(a.app, client=(f"192.0.2.{n-200}", 11000))
    url = f"/menu/{tab.token}"
    owner = dict(session_id=uuid4().hex, qr_access=a._sign_public_table_qr_access(tab.token))

    def call(method, path, body=None, *, staff=False, status=200, **kwargs):
        if staff:
            kwargs["headers"] = b.auth
        response = guest.request(method, path, json=body, **kwargs)
        assert response.status_code == status, (n, method, path.split("/")[-1], response.status_code, response.text[:220])
        return response.json() if response.content else None

    mode = "lunch" if lunch else "dinner"
    call("PUT", "/tenant/service-settings/lunch-specials", {"mode": "force_" + mode}, staff=True)
    call("PUT", "/tenant/service-settings/customer-online-payment", {"enabled": online}, staff=True)
    call("GET", url, params=owner)
    lines = menu(variant, lunch)
    extra = [({"product_id": 5, "quantity": 1}, 500, names[5], [])]
    expected = total(lines)
    method = "cash" if variant % 2 else "card_terminal"
    jobs = []

    def save(basket, who=owner, **opts):
        data = dict(**who, idempotency_key=uuid4().hex, items=[x[0] for x in basket], **opts)
        return call("POST", url + "/order", data)["order_id"]

    def link(oid):
        result = call("POST", f"/orders/{oid}/create-hitpay-payment-request", owner,
                      params={"table_token": tab.token})
        return provider[result["hitpay_payment_request_id"]]

    def remove(oid, staff=False):
        with Session(db.engine) as s:
            iid = s.exec(select(m.OrderItem.id).where(m.OrderItem.order_id == oid,
                                                       m.OrderItem.product_id == 5)).one()
        path = f"/orders/{oid}/items/{iid}" if staff else f"{url}/order/{oid}/items/{iid}"
        call("DELETE", path, staff=staff, params={} if staff else owner)

    def settle(oid):
        call("PUT", f"/orders/{oid}/mark-paid",
             dict(payment_method=method, expected_total_cents=expected), staff=True)

    if flow < 4:
        method = "hitpay"
        oid = save(lines + extra if flow in (1, 2) else lines)
        rec = link(oid)
        assert not drain()
        if flow in (1, 2):
            if flow == 1:
                remove(oid)
            else:
                view = call("GET", url + "/order", params=owner)["order"]
                data = dict(**owner, replace_order_id=oid, replace_revision=view["revision"],
                            items=[x[0] for x in lines], idempotency_key=uuid4().hex)
                call("POST", url + "/order", data | {"replace_revision": "old"}, status=409)
                new = call("POST", url + "/order", data)["order_id"]
                assert new != oid and call("POST", url + "/order", data)["order_id"] == new
                oid = new
            old, rec = rec, link(oid)
            assert old["id"] != rec["id"] and not drain()
        params = {"table_token": tab.token, "checkout": rec["reference_number"]}
        confirm = f"/orders/{oid}/confirm-hitpay-payment"
        if flow == 3:
            assert call("GET", f"/orders/{oid}/hitpay-status", params=params)["status"] == "pending"
            assert not drain()
        assert rec["amount"] == "%.2f" % (expected / 100)
        rec.update(status="completed", payments=[dict(id="paid-" + rec["id"], status="succeeded",
                                                     amount=rec["amount"], currency="SGD")])
        if flow == 3:
            call("POST", confirm, params=params)
        else:
            payload = json.dumps(rec).encode()
            heads = {"Content-Type": "application/json", "Hitpay-Event-Type": "payment_request.completed",
                     "Hitpay-Signature": hmac.new(b"stub-salt", payload, hashlib.sha256).hexdigest()}
            for _ in range(2 if flow == 0 else 1):
                call("POST", "/payments/hitpay/webhook", content=payload, headers=heads)
        ids = [oid]
    elif flow == 4:
        ids = [save(lines, counter_checkout=True),
               save(extra, owner | {"session_id": uuid4().hex}, counter_checkout=True)]
        jobs += drain()
        expected += total(extra)
        body = dict(payment_method=method, checkout_id=str(uuid4()), expected_total_cents=expected,
                    orders=[dict(order_id=i, total_cents=total(part)) for i, part in zip(ids, (lines, extra))])
        for replay in (False, True):
            result = call("PUT", f"/tables/{tab.id}/counter-payment", body, staff=True)
            assert bool(result.get("duplicate")) == replay and result["total_cents"] == expected
        lines += extra
    elif flow in (5, 6):
        if flow == 6:
            first = save(extra)
            path = f"/tables/{tab.id}/abandoned-carts"
            preview = call("GET", path, staff=True)
            second = save(lines, owner | {"session_id": uuid4().hex})
            call("POST", path, {"revision": preview["revision"]}, status=409, staff=True)
            new = call("GET", path, staff=True)
            cleared = call("POST", path, {"revision": new["revision"]}, staff=True)
            assert cleared["cleared_order_ids"] == [first, second] and not drain()
        oid = save(lines + extra if flow == 5 else lines, counter_checkout=True)
        if flow == 5:
            remove(oid, staff=True)
        jobs += drain()
        ids = [oid]
        settle(oid)
    elif flow == 8:
        oid = None
        for part in (lines, extra):
            body = dict(table_id=tab.id, bill_id=oid, round_id=str(uuid4()), items=[x[0] for x in part])
            held = call("POST", "/orders/staff/hold", body, staff=True)
            assert not oid or oid == held["order_id"]
            oid = held["order_id"]
            assert call("POST", "/orders/staff/hold", body, staff=True)["duplicate"]
            jobs += drain()
        ids = [oid]
        lines += extra
        expected = total(lines)
        settle(oid)
    else:
        if flow == 9:
            draft = save(extra)
            link(draft)
        else:
            price = 325 + variant * 15
            lines.append((dict(source="open_item", name="Chef special", price_cents=price, quantity=1),
                          price, "Chef special", []))
            expected = total(lines)
        assert not drain()
        body = dict(table_id=tab.id, items=[x[0] for x in lines])
        if flow == 9:
            body.update(qr_order_id=draft, checkout_id=str(uuid4()), payment_method=method,
                        expected_total_cents=expected)
            oid = call("POST", "/orders/staff/checkout", body, staff=True)["order_id"]
            replay = call("POST", "/orders/staff/checkout", body, staff=True)
            assert replay["duplicate"] and replay["order_id"] == oid != draft
        else:
            oid = call("POST", "/orders/staff", body, staff=True)["order_id"]
            assert not drain()
            settle(oid)
        ids = [oid]
        if flow == 9:
            with Session(db.engine) as s:
                other = s.get(m.Order, draft)
                assert not other.paid_at and not other.prep_released_at
            remove(draft, staff=True)

    jobs += drain()
    copies = [(lane, p) for lane, p in jobs if p["receipt_type"] == "CUSTOMER RECEIPT"]
    assert sorted(p["station_name"] for _, p in copies) == ["Customer Copy", "Restaurant Copy"]
    assert all(lane == 0 and p["total_cents"] == expected for lane, p in copies)
    prep = [(lane, p) for lane, p in jobs if p["receipt_type"] == "KITCHEN"]
    unpaid = [(lane, p) for lane, p in jobs if p["receipt_type"] == "UNPAID BILL"]
    assert len(unpaid) == {4: 2, 5: 1, 6: 1}.get(flow, 0)
    assert all(lane == 0 for lane, _ in unpaid)
    if unpaid:
        assert sum(p["total_cents"] for _, p in unpaid) == expected
    want = Counter((int(x.get("product_id") not in (1, 2, 8, None)), name)
                   for x, _, name, _ in lines for _ in range(x["quantity"]))
    got = Counter((lane, x.get("name") or x.get("product_name")) for lane, p in prep
                  for x in p["items"] for _ in range(x["quantity"]))
    assert got == want, (n, got, want)
    with Session(db.engine) as s:
        for oid in ids:
            order = s.get(m.Order, oid)
            assert order.paid_at and order.prep_released_at and order.table_id == tab.id
            assert order.payment_method == ("terminal" if method == "card_terminal" else method)
        assert s.get(m.Table, tab.id).token == tab.token
    return dict(id=n, mode=mode, table=tab.id, orders=ids, method=method, total=expected,
                basket=[[name, x["quantity"], opts] for x, _, name, opts in lines],
                tickets=[p["station_name"] for _, p in jobs])


if __name__ == "__main__":
    results = []
    for n in (list(map(int, sys.argv[1:])) or range(201, 301)):
        assert 201 <= n <= 300
        result = run(n)
        results.append(result)
        print(json.dumps(result), flush=True)
    audit = b.rpc({"audit": True})
    assert audit["count"] == sum(len(r["orders"]) for r in results), audit["count"]
    assert audit["cents"] == sum(r["total"] for r in results), audit["cents"]
    assert all(j["done"] for j in audit["jobs"])
    print("PASS", len(results), audit["count"], audit["cents"], len(audit["jobs"]))
