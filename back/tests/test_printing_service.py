from datetime import datetime, timezone

from app import models
from app.printing_service import (
    EPSON_STATION,
    MAX_RECEIPT_ITEMS,
    XPRINTER_STATION,
    enqueue_customer_receipt,
    enqueue_kitchen_receipts,
    validate_receipt_payload,
)


class _Rows:
    def __init__(self, rows):
        self._rows = rows

    def all(self):
        return self._rows

    def first(self):
        return self._rows[0] if self._rows else None


class _Session:
    def __init__(self, stations, products, paired_agents=()):
        self._responses = iter((stations, products, paired_agents))
        self.added = []

    def exec(self, _statement):
        return _Rows(next(self._responses))

    def add(self, value):
        self.added.append(value)


def test_morinaga_noodle_lane_preserves_other_products_custom_stations_and_tenants():
    for tenant_id, demo, expected in [(3, False, 20), (3, True, 10), (4, False, 10)]:
        tenant = models.Tenant(id=tenant_id, name="Morinaga Ramen Izakaya", is_demo=demo,
                               default_kitchen_station_id=10)
        stations = [models.KitchenStation(id=i, tenant_id=tenant_id, name=name) for i, name in
                    [(10, "Kitchen"), (20, "Ramen — Printer 1"), (30, "Specials")]]
        products = [
            models.Product(id=i, name=name, tenant_id=tenant_id, price_cents=1000,
                           category=category, kitchen_station_id=station)
            for i, name, category, station in [
                (1, "R9", "Ramen", 10), (2, "T4", "Dry Noodle Menu", 30),
                (3, "C1", "Deep Fried Menu", None),
            ]
        ]
        session = _Session(stations, products, [99])
        jobs = enqueue_kitchen_receipts(
            session, tenant=tenant, table=models.Table(id=7, tenant_id=tenant_id, name="T1"),
            order=models.Order(id=55, tenant_id=tenant_id, table_id=7),
            lines=[{"product_id": p.id, "name": p.name, "quantity": 1} for p in products],
        )
        assert {j.payload["items"][0]["name"]: j.kitchen_station_id for j in jobs} == {
            "R9": expected, "T4": 30, "C1": 10,
        }


def test_morinaga_epson_groups_food_and_drinks_per_submission():
    tenant = models.Tenant(id=3, name="Morinaga Ramen Izakaya", is_demo=False)
    table = models.Table(id=7, tenant_id=3, name="C10")
    order = models.Order(id=55, tenant_id=3, table_id=7)
    stations = [models.KitchenStation(id=i, tenant_id=3, name=name)
                for i, name in [(10, EPSON_STATION), (20, XPRINTER_STATION)]]
    products = [models.Product(id=i, tenant_id=3, name=name, category=category,
                               price_cents=1000, kitchen_station_id=10)
                for i, name, category in [(1, "Coca-Cola", "Drinks"), (2, "C1 Chicken", "Deep Fried Menu"),
                                          (3, "Plum Wine", "Drinks"), (4, "D1 Fries", "Izakaya Menu")]]
    def send(*lines):
        return enqueue_kitchen_receipts(_Session(stations, products), tenant=tenant, table=table,
                                        order=order, lines=list(lines))

    coke, chicken, wine, fries = [{"name": p.name, "product_id": p.id, "quantity": 1} for p in products]
    wine.update(quantity=2, customization="Serving: Soda")
    food, drinks = send(coke, chicken, wine, fries)
    assert [j.payload["station_name"] for j in (food, drinks)] == ["FRIED FOOD", "DRINKS"]
    assert [i["name"] for i in food.payload["items"]] == ["C1 Chicken", "D1 Fries"]
    assert [i["name"] for i in drinks.payload["items"]] == ["Coca-Cola", "Plum Wine"]
    assert drinks.payload["items"][1]["quantity"] == 2
    assert drinks.payload["items"][1]["customization"] == "Serving: Soda"
    extra_drink, = send(wine)
    extra_food, = send(fries)
    assert extra_drink.payload["items"] == drinks.payload["items"][1:]
    assert extra_food.payload["items"] == food.payload["items"][1:]
    jobs = [food, drinks, extra_drink, extra_food]
    assert len({job.dedupe_key for job in jobs}) == 4
    assert all(job.kitchen_station_id == 10 and job.job_type == "kitchen_receipt"
               and job.payload["table_name"] == "C10" and job.payload["order_number"] == "#3-55"
               for job in jobs)


def test_morinaga_separates_drinks_even_without_the_exact_station_pair():
    tenant = models.Tenant(id=3, name="Morinaga Ramen Izakaya", is_demo=False,
                           default_kitchen_station_id=10)
    products = [models.Product(id=i, tenant_id=3, name=name, category=category,
                               price_cents=500, kitchen_station_id=10)
                for i, name, category in [(1, "Sprite", "Drinks"), (2, "D1 Fries", "Izakaya Menu"),
                                          (3, "Asahi", "Drinks"), (4, "A9 Cold Tofu", "Quick Bites")]]
    for names in [(EPSON_STATION,), ("Shared kitchen", XPRINTER_STATION), ("DRINKS",), ()]:
        stations = [models.KitchenStation(id=i * 10, tenant_id=3, name=name)
                    for i, name in enumerate(names, 1)]
        food, drinks = enqueue_kitchen_receipts(
            _Session(stations, products), tenant=tenant, table=models.Table(id=7, tenant_id=3, name="C10"),
            order=models.Order(id=55, tenant_id=3, table_id=7),
            lines=[{"name": p.name, "product_id": p.id, "quantity": 1} for p in products],
        )
        assert food.kitchen_station_id == drinks.kitchen_station_id == (10 if names else None)
        assert food.dedupe_key != drinks.dedupe_key
        assert food.payload["station_name"] != "DRINKS"
        assert drinks.payload["station_name"] == "DRINKS"
        assert [row["name"] for row in food.payload["items"]] == ["D1 Fries", "A9 Cold Tofu"]
        assert [row["name"] for row in drinks.payload["items"]] == ["Sprite", "Asahi"]


def test_only_morinaga_aburi_chashu_overrides_the_epson_route():
    for tenant_id, demo, expected in [(3, False, 20), (3, True, 10), (4, False, 10)]:
        tenant = models.Tenant(id=tenant_id, name="Morinaga Ramen Izakaya", is_demo=demo)
        stations = [models.KitchenStation(id=i, tenant_id=tenant_id, name=name)
                    for i, name in [(10, EPSON_STATION), (20, XPRINTER_STATION)]]
        products = [
            models.Product(id=i, tenant_id=tenant_id, name=name, category=category,
                           price_cents=800, kitchen_station_id=10)
            for i, name, category in [
                (1, "Aburi Chashu (Seared)", "Izakaya Menu"),
                (2, "A16 Aburi (Seared) Chashu (5 Slices)", "Quick Bites"),
                (3, "A15 Spicy Negi Chashu", "Quick Bites"),
                (4, "Pork Chashu Fried Rice", "Rice"),
            ]
        ]
        jobs = enqueue_kitchen_receipts(
            _Session(stations, products), tenant=tenant,
            table=models.Table(id=7, tenant_id=tenant_id, name="C10"),
            order=models.Order(id=55, tenant_id=tenant_id, table_id=7),
            lines=[{"product_id": p.id, "name": p.name, "quantity": 1} for p in products],
        )
        assert [(i["name"], j.kitchen_station_id) for j in jobs for i in j.payload["items"]] == [
            (products[0].name, expected), (products[1].name, expected),
            (products[2].name, 10), (products[3].name, 10),
        ]


def test_morinaga_open_items_share_xprinter_slip_with_ramen_not_epson():
    tenant = models.Tenant(id=3, name="Morinaga Ramen Izakaya", is_demo=False)
    stations = [models.KitchenStation(id=i, tenant_id=3, name=name)
                for i, name in [(10, EPSON_STATION), (20, XPRINTER_STATION)]]
    products = [models.Product(id=i, tenant_id=3, name=name, category=category, price_cents=500)
                for i, name, category in [(1, "Tea", "Drinks"), (2, "Chicken", "Deep Fried Menu"),
                                          (3, "Mazesoba", "Dry Ramen"), (4, "T1", "Tsukumen & Mazesoba"),
                                          (5, "Half Rice", "Rice"), (6, "Kimchi", "Quick Bites")]]
    special = {"product_id": None, "name": "Special drink", "quantity": 2}

    def send(stations, lines):
        return enqueue_kitchen_receipts(
            _Session(stations, products), tenant=tenant, table=models.Table(id=7, tenant_id=3, name="C10"),
            order=models.Order(id=55, tenant_id=3, table_id=7), lines=lines,
        )

    menu = [{"name": p.name, "product_id": p.id, "quantity": 1} for p in products]
    jobs = send(stations, [*menu, special])
    assert len(jobs) == 3
    assert {(j.kitchen_station_id, j.payload["station_name"]): [
        (i["name"], i["quantity"]) for i in j.payload["items"]
    ] for j in jobs} == {
        (10, "DRINKS"): [("Tea", 1)],
        (10, "FRIED FOOD"): [("Chicken", 1), ("Half Rice", 1), ("Kimchi", 1)],
        (20, XPRINTER_STATION): [("Mazesoba", 1), ("T1", 1), ("Special drink", 2)],
    }
    standalone, = send(stations[1:], [special])
    assert standalone.kitchen_station_id == 20


def test_morinaga_groups_only_new_lines_and_keeps_distinct_bowl_instructions():
    tenant = models.Tenant(id=3, name="Morinaga Ramen Izakaya", is_demo=False)
    order = models.Order(id=55, tenant_id=3, table_id=7)
    table = models.Table(id=7, tenant_id=3, name="C1")
    def send(lines):
        return enqueue_kitchen_receipts(_Session([], []), tenant=tenant, table=table, order=order, lines=lines)

    bowl = {"name": "M1 Mazesoba Dry Noodles", "quantity": 2, "customization": "Noodle size: Regular"}
    first, = send([bowl, {**bowl, "quantity": 1, "notes": "No oil", "customization": "Noodle size: Large"}])
    assert [(i["quantity"], i["customization"], i["notes"]) for i in first.payload["items"]] == [
        (2, "Noodle size: Regular", None), (1, "Noodle size: Large", "No oil"),
    ]
    extra, = send([bowl])
    assert first.dedupe_key != extra.dedupe_key
    assert len(extra.payload["items"]) == 1
    assert len(first.payload["items"]) == 2
    oversized = send([bowl] * (MAX_RECEIPT_ITEMS + 1))
    assert [len(j.payload["items"]) for j in oversized] == [MAX_RECEIPT_ITEMS, 1]


def test_new_round_creates_one_preparation_receipt_per_ordered_unit():
    kitchen = models.KitchenStation(
        id=10, tenant_id=1, name="Main Kitchen", sort_order=1, display_route="kitchen"
    )
    bar = models.KitchenStation(
        id=20, tenant_id=1, name="Bar", sort_order=2, display_route="bar"
    )
    food = models.Product(
        id=101,
        tenant_id=1,
        name="Noodles",
        price_cents=1200,
        kitchen_station_id=kitchen.id,
    )
    drink = models.Product(
        id=202,
        tenant_id=1,
        name="Tea",
        price_cents=350,
        kitchen_station_id=bar.id,
    )
    session = _Session([kitchen, bar], [food, drink])
    tenant = models.Tenant(id=1, name="Sakorio QA")
    table = models.Table(id=7, tenant_id=1, name="Table 7")
    order = models.Order(id=55, tenant_id=1, table_id=7)

    jobs = enqueue_kitchen_receipts(
        session,
        tenant=tenant,
        table=table,
        order=order,
        lines=[
            {"product_id": food.id, "name": food.name, "quantity": 2, "notes": "No spring onion"},
            {"product_id": drink.id, "name": drink.name, "quantity": 1},
        ],
    )

    assert len(jobs) == 3
    assert [
        (
            job.payload["items"][0]["name"],
            job.kitchen_station_id,
            job.job_type,
        )
        for job in jobs
    ] == [
        ("Noodles", 10, "kitchen_receipt"),
        ("Noodles", 10, "kitchen_receipt"),
        ("Tea", 20, "bar_receipt"),
    ]
    assert all(job.order_id == 55 for job in jobs)
    assert all(job.payload["table_name"] == "Table 7" for job in jobs)
    assert all(len(job.payload["items"]) == 1 for job in jobs)
    assert all(job.payload["items"][0]["quantity"] == 1 for job in jobs)
    assert all(
        job.payload["items"]
        == [
            {
                "quantity": 1,
                "name": "Noodles",
                "notes": "No spring onion",
                "customization": None,
                "modifiers": None,
            }
        ]
        for job in jobs[:2]
    )
    assert len({job.dedupe_key for job in jobs}) == 3
    assert session.added == jobs


def test_ten_ordered_units_create_ten_prep_receipts_plus_customer_receipt():
    kitchen = models.KitchenStation(
        id=10, tenant_id=1, name="Main Kitchen", sort_order=1, display_route="kitchen"
    )
    food = models.Product(
        id=101,
        tenant_id=1,
        name="Noodles",
        price_cents=1200,
        kitchen_station_id=kitchen.id,
    )
    tenant = models.Tenant(id=1, name="Sakorio QA")
    table = models.Table(id=1, tenant_id=1, name="Table 1")
    order = models.Order(
        id=99,
        tenant_id=1,
        table_id=1,
        status=models.OrderStatus.pending,
    )
    session = _Session([kitchen], [food])

    jobs = enqueue_kitchen_receipts(
        session,
        tenant=tenant,
        table=table,
        order=order,
        lines=[{"product_id": food.id, "name": food.name, "quantity": 10}],
    )

    assert len(jobs) == 10
    assert all(job.job_type == "kitchen_receipt" for job in jobs)
    assert all(
        job.payload["items"]
        == [
            {
                "quantity": 1,
                "name": "Noodles",
                "notes": None,
                "customization": None,
                "modifiers": None,
            }
        ]
        for job in jobs
    )
    assert session.added == jobs

    order.status = models.OrderStatus.paid
    order.paid_at = datetime.now(timezone.utc)
    assert len({job.dedupe_key for job in jobs}) == 10

    customer_session = _Session(
        [],
        [
            models.OrderItem(
                id=1,
                order_id=99,
                product_id=101,
                product_name="Noodles",
                quantity=10,
                price_cents=1200,
            )
        ],
    )
    customer_job = enqueue_customer_receipt(
        customer_session,
        tenant=tenant,
        table=table,
        order=order,
    )

    assert customer_job is not None
    assert customer_job.job_type == "customer_receipt"
    assert customer_job.payload["items"][0]["quantity"] == 10
    assert customer_session.added == [customer_job]
    assert len(jobs) + len(customer_session.added) == 11


def test_empty_round_does_not_create_receipt():
    session = _Session([], [])
    jobs = enqueue_kitchen_receipts(
        session,
        tenant=models.Tenant(id=1, name="Sakorio QA"),
        table=models.Table(id=1, tenant_id=1, name="Table 1"),
        order=models.Order(id=99, tenant_id=1, table_id=1),
        lines=[],
    )

    assert jobs == []
    assert session.added == []


def test_paid_order_creates_one_customer_receipt_with_totals():
    noodles = models.OrderItem(
        id=1,
        order_id=55,
        product_id=101,
        product_name="Noodles",
        quantity=2,
        price_cents=1200,
        customization_summary="Spice: medium",
    )
    tea = models.OrderItem(
        id=2,
        order_id=55,
        product_id=202,
        product_name="Tea",
        quantity=1,
        price_cents=350,
    )
    session = _Session([], [noodles, tea])
    tenant = models.Tenant(id=1, name="Sakorio QA", currency_code="SGD")
    table = models.Table(id=7, tenant_id=1, name="Table 7")
    order = models.Order(
        id=55,
        tenant_id=1,
        table_id=7,
        status=models.OrderStatus.paid,
        paid_at=datetime.now(timezone.utc),
        payment_method="terminal",
        tip_amount_cents=240,
    )

    job = enqueue_customer_receipt(
        session,
        tenant=tenant,
        table=table,
        order=order,
    )

    assert job is not None
    assert job.job_type == "customer_receipt"
    assert job.kitchen_station_id is None
    assert job.dedupe_key == "order:55:customer-receipt"
    assert job.payload["subtotal_cents"] == 2750
    assert job.payload["tip_cents"] == 240
    assert job.payload["total_cents"] == 2990
    assert job.payload["payment_method"] == "terminal"
    assert [item["name"] for item in job.payload["items"]] == ["Noodles", "Tea"]
    assert [item["line_total_cents"] for item in job.payload["items"]] == [2400, 350]


def test_customer_receipt_prints_morinaga_service_charge_and_gst():
    item = models.OrderItem(
        id=1,
        order_id=56,
        product_id=101,
        product_name="Ramen",
        quantity=1,
        price_cents=500,
        tax_id=9,
        tax_rate_percent=9,
        tax_amount_cents=45,
    )
    session = _Session([], [item])
    tenant = models.Tenant(
        id=3,
        name="Morinaga Ramen Izakaya",
        currency_code="SGD",
        service_charge_percent=10,
        prices_include_tax=False,
        default_tax_id=9,
    )
    order = models.Order(
        id=56,
        tenant_id=3,
        table_id=7,
        status=models.OrderStatus.paid,
        payment_method="terminal",
        notes="No onions\n[PAID: internal-reference]",
        service_charge_percent_applied=10,
        prices_include_tax_applied=False,
    )

    job = enqueue_customer_receipt(
        session,
        tenant=tenant,
        table=models.Table(id=7, tenant_id=3, name="T07"),
        order=order,
    )

    assert job is not None
    assert job.payload["subtotal_cents"] == 500
    assert job.payload["service_charge_percent"] == 10
    assert job.payload["service_charge_cents"] == 50
    assert job.payload["tax_cents"] == 50
    assert job.payload["tax_rate_percent"] == 9
    assert job.payload["service_tax_cents"] == 5
    assert job.payload["order_notes"] == "No onions"
    assert job.payload["order_number"] == "#3-56"
    assert job.payload["total_cents"] == 600


def test_customer_receipt_is_idempotent():
    existing = models.PrintJob(
        id=9,
        tenant_id=1,
        order_id=55,
        job_type="customer_receipt",
        dedupe_key="order:55:customer-receipt",
        payload={},
    )
    session = _Session([existing], [])
    job = enqueue_customer_receipt(
        session,
        tenant=models.Tenant(id=1, name="Sakorio QA"),
        table=models.Table(id=7, tenant_id=1, name="Table 7"),
        order=models.Order(id=55, tenant_id=1, table_id=7),
    )

    assert job is existing
    assert session.added == []


def test_paid_receipt_copies_are_idempotent_even_if_enqueue_is_called_again():
    customer = models.PrintJob(tenant_id=1, order_id=55, dedupe_key="order:55:customer-receipt",
                               payload={"station_name": "Customer Copy", "total_cents": 1500})
    restaurant = models.PrintJob(tenant_id=1, order_id=55, dedupe_key="order:55:restaurant-receipt",
                                 payload={**customer.payload, "station_name": "Restaurant Copy"})
    tenant = models.Tenant(id=1, name="Receipt QA", print_restaurant_receipt_copy=True)
    order = models.Order(id=55, tenant_id=1, table_id=7)
    for existing in ([customer], [customer, restaurant]):
        session = _Session(existing, [])
        assert enqueue_customer_receipt(session, tenant=tenant, table=None, order=order) is customer
        assert [job.dedupe_key for job in session.added] == ([] if len(existing) == 2 else [restaurant.dedupe_key])
        assert all(job.payload == restaurant.payload for job in session.added)


def test_receipt_payload_contract_sanitizes_messy_printer_data():
    payload = validate_receipt_payload(
        {
            "receipt_type": " CUSTOMER RECEIPT\x00 ",
            "station_name": " Cashier\x00 ",
            "table_name": "",
            "customer_name": " Rick\x00 ",
            "order_notes": "A" * 700,
            "currency_code": "sgd",
            "subtotal_cents": "1200",
            "tip_cents": "-50",
            "total_cents": "not-a-number",
            "items": [
                {
                    "quantity": "2",
                    "name": "  Dumpling\x00 ",
                    "unit_price_cents": "600",
                    "notes": " No chilli\x00 ",
                },
                {"quantity": 1, "name": "   "},
                "bad row",
            ],
        }
    )

    assert payload["receipt_type"] == "CUSTOMER RECEIPT"
    assert payload["station_name"] == "Cashier"
    assert payload["table_name"] == "Counter"
    assert payload["customer_name"] == "Rick"
    assert len(payload["order_notes"]) == 500
    assert payload["currency_code"] == "SGD"
    assert payload["subtotal_cents"] == 1200
    assert payload["tip_cents"] == 0
    assert payload["total_cents"] == 0
    assert payload["items"] == [
        {
            "quantity": 2,
            "name": "Dumpling",
            "notes": "No chilli",
            "customization": None,
            "modifiers": None,
            "unit_price_cents": 600,
            "line_total_cents": 1200,
        }
    ]


def test_receipt_payload_contract_caps_items_for_printer_safety():
    payload = validate_receipt_payload(
        {
            "items": [
                {
                    "quantity": 1,
                    "name": f"Item {index}",
                }
                for index in range(MAX_RECEIPT_ITEMS + 5)
            ]
        }
    )

    assert len(payload["items"]) == MAX_RECEIPT_ITEMS
    assert payload["items"][0]["name"] == "Item 0"
    assert payload["items"][-1]["name"] == f"Item {MAX_RECEIPT_ITEMS - 1}"
