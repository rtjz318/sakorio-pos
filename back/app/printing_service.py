"""Durable receipt creation shared by order and payment workflows."""

from __future__ import annotations

from collections import defaultdict
from datetime import datetime, timezone
from uuid import uuid4

from sqlmodel import Session, select

from . import models
from .kitchen_stations_util import DRY_NOODLE_CATEGORIES, product_uses_bar_route, resolve_order_item_kds
from .order_pricing import OrderTotals, calculate_order_totals


MAX_RECEIPT_TEXT_LENGTH = 500
MAX_RECEIPT_ITEM_NAME_LENGTH = 120
MAX_RECEIPT_ITEMS = 100
MORINAGA_TENANT_ID = 3
EPSON_STATION = "P1 Epson - Other Food & Drinks"
XPRINTER_STATION = "P2 Xprinter - Ramen & Dry Ramen"
MORINAGA_ABURI_CHASHU = frozenset({
    "aburi chashu (seared)",
    "a16 aburi (seared) chashu (5 slices)",
})
RAMEN_QUICK_BITES = frozenset({
    "a1", "a2", "a3", "a4", "a5", "a6", "a7", "a8", "a11", "a13", "a16",
})


def _ramen_side(product: models.Product | None) -> bool:
    if not product:
        return False
    name = (product.name or "").strip().casefold()
    if name in MORINAGA_ABURI_CHASHU:
        return True
    # Match the whole menu code: A1 must not catch A10, A12, A14 or A15.
    if not name or (product.category or "").strip().casefold() != "quick bites":
        return False
    return name.split(maxsplit=1)[0] in RAMEN_QUICK_BITES


def is_morinaga(tenant: models.Tenant) -> bool:
    return (tenant.id == MORINAGA_TENANT_ID and not tenant.is_demo
            and tenant.name.strip().casefold() == "morinaga ramen izakaya")


def _paired_ramen_station(
    session: Session, tenant: models.Tenant, stations: list[models.KitchenStation],
) -> models.KitchenStation | None:
    """Use the staged noodle lane only after a printer has connected to it.

    A temporary disconnect must not move new tickets to a different kitchen.
    This affects new print jobs only, not KDS assignments or the existing queue.
    """
    if not is_morinaga(tenant):
        return None
    matches = [
        st for st in stations if st.display_route == "kitchen"
        and st.name.strip().casefold().replace("—", "-").replace("–", "-") == "ramen - printer 1"
    ]
    if len(matches) != 1:
        return None
    paired = session.exec(select(models.PrinterAgent.id).where(
        models.PrinterAgent.tenant_id == tenant.id,
        models.PrinterAgent.kitchen_station_id == matches[0].id,
        models.PrinterAgent.active.is_(True),
        models.PrinterAgent.last_seen_at.is_not(None),
    ).limit(1)).first()
    return matches[0] if paired is not None else None


def _apply_print_profile(payload: dict, tenant: models.Tenant, order: models.Order) -> None:
    """Only send Morinaga's stationery to its own devices. Legacy agents ignore the extra fields."""
    if not is_morinaga(tenant):
        return
    # Older tablets treat any non-paid morinaga-v1 job as a kitchen slip.
    # A distinct profile keeps their existing itemised text fallback safe.
    payload["print_profile"] = "morinaga-unpaid-v1" if payload["receipt_type"] == "UNPAID BILL" else "morinaga-v1"
    payload["order_number"] = f"#{tenant.id}-{order.id}"
    payload["order_source"] = (
        "Table QR" if order.requires_hitpay or order.bill_requested_at or order.payment_method == "hitpay"
        else "Staff POS"
    )
    # Internal payment references and staff transfer logs are not kitchen instructions.
    payload["order_notes"] = _receipt_text("\n".join(
        line for line in (order.notes or "").splitlines()
        if not line.startswith(("[PAID:", "[STAFF MOVE]"))
    ))
    if payload["receipt_type"] in ("CUSTOMER RECEIPT", "UNPAID BILL"):
        payload.update(
            address=_receipt_text(tenant.address),
            phone=_receipt_text(tenant.phone, max_length=64),
            registration=_receipt_text(tenant.cif or tenant.tax_id, max_length=64),
            logo_filename=_receipt_text(tenant.logo_filename, max_length=160),
        )


def _receipt_text(value: object, *, max_length: int = MAX_RECEIPT_TEXT_LENGTH) -> str | None:
    if value is None:
        return None
    text = str(value).replace("\x00", "").strip()
    if not text:
        return None
    return text[:max_length]


def _receipt_int(value: object, *, default: int = 0, minimum: int = 0) -> int:
    try:
        result = int(value or default)
    except (TypeError, ValueError):
        return default
    return max(minimum, result)


def validate_receipt_payload(payload: dict) -> dict:
    """Normalize a receipt payload before it is stored and leased to a printer.

    This is intentionally small and conservative: it removes null bytes, caps free text,
    keeps money/quantity fields numeric, and drops empty item names. The printer agent
    should receive boring, predictable payloads even if upstream order notes are messy.
    """
    cleaned: dict = {
        "receipt_type": _receipt_text(payload.get("receipt_type"), max_length=64) or "KITCHEN",
        "tenant_name": _receipt_text(payload.get("tenant_name"), max_length=128),
        "station_name": _receipt_text(payload.get("station_name"), max_length=128) or "Kitchen",
        "order_id": payload.get("order_id"),
        "table_name": _receipt_text(payload.get("table_name"), max_length=80) or "Counter",
        "customer_name": _receipt_text(payload.get("customer_name"), max_length=120),
        "order_notes": _receipt_text(payload.get("order_notes")),
        "submitted_at": _receipt_text(payload.get("submitted_at"), max_length=80),
        "payment_method": _receipt_text(payload.get("payment_method"), max_length=80),
        "currency_code": (_receipt_text(payload.get("currency_code"), max_length=8) or "SGD").upper(),
        "subtotal_cents": _receipt_int(payload.get("subtotal_cents")),
        "service_charge_percent": _receipt_int(payload.get("service_charge_percent")),
        "service_charge_cents": _receipt_int(payload.get("service_charge_cents")),
        "tax_cents": _receipt_int(payload.get("tax_cents")),
        "tip_cents": _receipt_int(payload.get("tip_cents")),
        "total_cents": _receipt_int(payload.get("total_cents")),
    }

    items = []
    for item in list(payload.get("items") or [])[:MAX_RECEIPT_ITEMS]:
        if not isinstance(item, dict):
            continue
        name = _receipt_text(item.get("name"), max_length=MAX_RECEIPT_ITEM_NAME_LENGTH)
        if not name:
            continue
        quantity = _receipt_int(item.get("quantity"), default=1, minimum=1)
        cleaned_item = {
            "quantity": quantity,
            "name": name,
            "notes": _receipt_text(item.get("notes")),
            "customization": _receipt_text(item.get("customization")),
            "modifiers": _receipt_text(item.get("modifiers")),
        }
        if "unit_price_cents" in item:
            unit_price_cents = _receipt_int(item.get("unit_price_cents"))
            cleaned_item["unit_price_cents"] = unit_price_cents
        if "line_total_cents" in item:
            cleaned_item["line_total_cents"] = _receipt_int(item.get("line_total_cents"))
        elif "unit_price_cents" in cleaned_item:
            cleaned_item["line_total_cents"] = cleaned_item["unit_price_cents"] * quantity
        items.append(cleaned_item)
    cleaned["items"] = items
    return cleaned


def _prep_slips(lines: list[dict], *, grouped: bool):
    """Keep different options on their own rows, even for the same dish."""
    if grouped:
        active = [line for line in lines if int(line["quantity"]) > 0]
        # Never let payload validation silently truncate an oversized round.
        for start in range(0, len(active), MAX_RECEIPT_ITEMS):
            yield active[start:start + MAX_RECEIPT_ITEMS]
    else:
        for line in lines:
            for _ in range(int(line["quantity"])):
                yield [{**line, "quantity": 1}]


def enqueue_kitchen_receipts(
    session: Session,
    *,
    tenant: models.Tenant,
    table: models.Table,
    order: models.Order,
    lines: list[dict],
    staff_round_id: str | None = None,
) -> list[models.PrintJob]:
    """Print only this submission, grouped by station for Morinaga and per unit elsewhere."""
    if not lines or order.id is None:
        return []

    stations = session.exec(
        select(models.KitchenStation).where(models.KitchenStation.tenant_id == tenant.id)
    ).all()
    station_by_id = {station.id: station for station in stations if station.id is not None}
    product_ids = {int(line["product_id"]) for line in lines if line.get("product_id") is not None}
    products = (
        session.exec(
            select(models.Product).where(
                models.Product.tenant_id == tenant.id,
                models.Product.id.in_(product_ids),
            )
        ).all()
        if product_ids
        else []
    )
    product_by_id = {product.id: product for product in products if product.id is not None}
    noodles = {
        product.id for product in products
        if (product.category or "").strip().casefold() in DRY_NOODLE_CATEGORIES | {"ramen"}
    }
    # Once commissioned, the two physical destinations do not depend on which
    # tablet is online. Cover new products as well as the migrated catalogue.
    morinaga = is_morinaga(tenant)
    lanes = {s.name: s for s in stations} if morinaga else {}
    split = EPSON_STATION in lanes and XPRINTER_STATION in lanes
    ramen = _paired_ramen_station(session, tenant, stations) if noodles and not split else None
    # Catalog checkout may create a linked Product with no local category.
    # Recover the menu classification in one lookup, without changing the product.
    uncategorized = [p.id for p in products if not (p.category or "").strip()]
    catalog_drinks = set()
    if morinaga and uncategorized:
        linked = session.exec(
            select(models.TenantProduct.product_id, models.ProductCatalog)
            .join(models.ProductCatalog, models.ProductCatalog.id == models.TenantProduct.catalog_id)
            .where(models.TenantProduct.tenant_id == tenant.id,
                   models.TenantProduct.product_id.in_(uncategorized))
        ).all()
        catalog_drinks = {pid for pid, catalog in linked if product_uses_bar_route(catalog)}

    grouped: dict[tuple[int | None, str, str], list[dict]] = defaultdict(list)
    for line in lines:
        product = product_by_id.get(line.get("product_id"))
        # Selected sides and staff Open Items belong to the ramen cook,
        # even if the Epson station is being reconfigured.
        open_item = "product_id" in line and line["product_id"] is None
        if XPRINTER_STATION in lanes and (
            open_item or _ramen_side(product) or (split and product and product.id in noodles)
        ):
            grouped[(lanes[XPRINTER_STATION].id, XPRINTER_STATION, "kitchen")].append(line)
            continue
        if split:
            station_id, label, route = lanes[EPSON_STATION].id, "FRIED FOOD", "kitchen"
        else:
            station_id, station_name, route = resolve_order_item_kds(product, tenant, station_by_id)
            if (ramen and product and product.id in noodles and route == "kitchen"
                    and (station_id is None or (station_name or "").strip().casefold() == "kitchen")):
                station_id, station_name = ramen.id, ramen.name
            label = station_name or ("Bar" if route == "bar" else "Kitchen")
        # The physical destination can be shared. Always reserve a distinct cut
        # for drinks, including during single-printer setup or station renames.
        if morinaga:
            if product_uses_bar_route(product) or (product and product.id in catalog_drinks):
                label = "DRINKS"
            elif label in (EPSON_STATION, "DRINKS"):
                label = "FRIED FOOD"
        grouped[(station_id, label, route)].append(line)

    batch_id = staff_round_id or ("paid-release" if order.payment_before_prep else uuid4().hex)
    created_at = datetime.now(timezone.utc)
    jobs: list[models.PrintJob] = []
    sequence = 0
    # Keep food ahead of drinks even when the guest selected drinks first.
    groups = sorted(grouped, key=lambda key: key[1] == "DRINKS") if morinaga else grouped
    for station_id, station_name, route in groups:
        station_lines = grouped[(station_id, station_name, route)]
        for items in _prep_slips(station_lines, grouped=morinaga):
            sequence += 1
            job = models.PrintJob(
                tenant_id=tenant.id,
                order_id=order.id,
                kitchen_station_id=station_id,
                job_type="bar_receipt" if route == "bar" else "kitchen_receipt",
                dedupe_key=(
                    f"order:{order.id}:batch:{batch_id}:"
                    f"station:{station_id or route}:item:{sequence}"
                ),
                payload=validate_receipt_payload({
                    "receipt_type": "BAR" if route == "bar" else "KITCHEN",
                    "tenant_name": tenant.name,
                    "station_name": station_name,
                    "order_id": order.id,
                    "table_name": table.name,
                    "customer_name": order.customer_name,
                    "order_notes": order.notes,
                    "submitted_at": created_at.isoformat(),
                    "items": items,
                }),
            )
            _apply_print_profile(job.payload, tenant, order)
            session.add(job)
            jobs.append(job)
    return jobs


def enqueue_customer_receipt(
    session: Session,
    *,
    tenant: models.Tenant,
    table: models.Table | None,
    order: models.Order,
    unpaid_bill: bool = False,
    refresh_pending_bill: bool = False,
    combined_orders: list[models.Order] | None = None,
) -> models.PrintJob | None:
    """Queue an unpaid bill or the tenant's paid copies on the customer printer route."""
    if order.id is None:
        return None

    kind = "customer-unpaid-bill" if unpaid_bill else "customer-receipt"
    dedupe_key = f"order:{order.id}:{kind}"
    restaurant_key = f"order:{order.id}:restaurant-receipt"
    print_restaurant_copy = bool(not unpaid_bill and tenant.print_restaurant_receipt_copy)
    keys = (dedupe_key, restaurant_key) if print_restaurant_copy else (dedupe_key,)
    existing = {job.dedupe_key: job for job in session.exec(
        select(models.PrintJob).where(
            models.PrintJob.tenant_id == tenant.id,
            models.PrintJob.dedupe_key.in_(keys),
        )
    ).all()}

    def add_restaurant_copy(customer_job: models.PrintJob) -> None:
        if print_restaurant_copy and restaurant_key not in existing:
            session.add(models.PrintJob(
                tenant_id=tenant.id,
                order_id=customer_job.order_id,
                job_type="customer_receipt",
                created_at=customer_job.created_at,
                dedupe_key=restaurant_key,
                payload={**customer_job.payload, "station_name": "Restaurant Copy"},
            ))

    customer_job = existing.get(dedupe_key)
    if customer_job and not (unpaid_bill and refresh_pending_bill):
        add_restaurant_copy(customer_job)
        return customer_job

    if combined_orders:
        items = [item for part in combined_orders for item in sorted(part.items, key=lambda i: i.id)]
    else:
        items = session.exec(
            select(models.OrderItem).where(models.OrderItem.order_id == order.id).order_by(models.OrderItem.id)
        ).all()
    active_items = [
        item
        for item in items
        if not item.removed_by_customer
        and item.removed_by_user_id is None
        and item.status != models.OrderItemStatus.cancelled
    ]
    if not active_items:
        return None

    if combined_orders:
        # Add the original rounded amounts. Repricing the merged lines can change GST by a cent.
        parts = [calculate_order_totals(o.items, tenant=tenant, order=o) for o in combined_orders]
        totals = OrderTotals(
            subtotal_cents=sum(p.subtotal_cents for p in parts),
            service_charge_percent=parts[0].service_charge_percent,
            service_charge_cents=sum(p.service_charge_cents for p in parts),
            tax_cents=sum(p.tax_cents for p in parts),
            service_tax_cents=sum(p.service_tax_cents for p in parts),
            tip_cents=sum(p.tip_cents for p in parts),
            total_cents=sum(p.total_cents for p in parts),
        )
    else:
        totals = calculate_order_totals(active_items, tenant=tenant, order=order)
    currency = (tenant.currency_code or "SGD").upper()
    submitted_at = (order.bill_requested_at if unpaid_bill else order.paid_at) or datetime.now(timezone.utc)
    job = models.PrintJob(
        tenant_id=tenant.id,
        order_id=order.id,
        kitchen_station_id=None,
        job_type="customer_receipt",
        dedupe_key=dedupe_key,
        payload=validate_receipt_payload(
            {
                "receipt_type": "UNPAID BILL" if unpaid_bill else "CUSTOMER RECEIPT",
                "tenant_name": tenant.name,
                # Older tablet builds print the heading and station line even when
                # they do not know the unpaid bill format. Keep the amount visible.
                "station_name": (f"AMOUNT DUE: {currency} {totals.total_cents // 100}.{totals.total_cents % 100:02d}"
                                 if unpaid_bill else "Customer Copy"),
                "order_id": order.id,
                "table_name": table.name if table else "Counter",
                "customer_name": order.customer_name,
                "order_notes": order.notes,
                "submitted_at": submitted_at.isoformat(),
                "payment_method": None if unpaid_bill else order.payment_method,
                "currency_code": currency,
                "subtotal_cents": totals.subtotal_cents,
                "service_charge_percent": totals.service_charge_percent,
                "service_charge_cents": totals.service_charge_cents,
                "tax_cents": totals.tax_cents,
                "tip_cents": totals.tip_cents,
                "total_cents": totals.total_cents,
                "items": [
                    {
                        "quantity": item.quantity,
                        "name": item.product_name,
                        "unit_price_cents": item.price_cents,
                        "line_total_cents": item.price_cents * item.quantity,
                        "notes": item.notes,
                        "customization": item.customization_summary,
                        "modifiers": item.line_modifiers_summary,
                    }
                    for item in active_items
                ],
            }
        ),
    )
    _apply_print_profile(job.payload, tenant, order)
    if combined_orders:
        job.payload["order_number"] = " + ".join(f"#{o.id}" for o in combined_orders)
        job.payload["order_ids"] = [o.id for o in combined_orders]
    if job.payload.get("print_profile"):
        rates = {item.tax_rate_percent for item in active_items}
        job.payload.update(
            service_tax_cents=totals.service_tax_cents,
            tax_rate_percent=next(iter(rates)) if len(rates) == 1 else None,
            tax_included=order.prices_include_tax_applied is not False,
        )
    # Both have the same timestamp; insertion order breaks the tie when leasing.
    if customer_job:
        customer_job.payload = job.payload
        return customer_job
    add_restaurant_copy(job)
    session.add(job)
    return job


def revise_unpaid_print_queue(session: Session, tenant: models.Tenant, table: models.Table | None,
                              order: models.Order, removed: list[models.OrderItem], *, empty: bool) -> None:
    """Edit only outstanding slips, under the same transaction as the staff removal."""
    jobs = session.exec(select(models.PrintJob).where(
        models.PrintJob.tenant_id == order.tenant_id, models.PrintJob.order_id == order.id,
        models.PrintJob.held_for_review.is_(False),
    ).order_by(models.PrintJob.id).with_for_update()).all()
    if not jobs:
        return
    # Existing print payloads have no line IDs. Consume one matching row per
    # removed line (per unit outside Morinaga), including its exact options.
    lines = [{
        "name": item.product_name, "quantity": item.quantity, "notes": item.notes,
        "customization": item.customization_summary, "modifiers": item.line_modifiers_summary,
    } for item in removed]
    targets = []
    if not empty:
        for slip in _prep_slips(lines, grouped=is_morinaga(tenant)):
            targets.extend(validate_receipt_payload({"items": slip})["items"])
    for job in jobs:
        bill = job.dedupe_key == f"order:{order.id}:customer-unpaid-bill"
        if not bill and job.job_type not in ("kitchen_receipt", "bar_receipt"):
            continue
        rows = list(job.payload.get("items", []))
        if not empty and not bill:
            for row in list(rows):
                if row in targets:
                    targets.remove(row)
                    rows.remove(row)
            if rows == job.payload.get("items"):
                continue
        if job.status == models.PrintJobStatus.completed:
            continue
        if job.status == models.PrintJobStatus.leased:
            # The agent may already be printing. Accept its ACK, but never retry stale content.
            job.held_for_review = True
            job.last_error = "Order changed by staff during printing. Check with the kitchen."
        elif empty or (not bill and not rows):
            session.delete(job)
        elif bill:
            enqueue_customer_receipt(session, tenant=tenant, table=table, order=order,
                                     unpaid_bill=True, refresh_pending_bill=True)
        else:
            job.payload = {**job.payload, "items": rows}
