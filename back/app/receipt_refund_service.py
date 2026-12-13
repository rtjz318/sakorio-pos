"""Refund allocation from the paid snapshot; never reprice historical items."""
from . import models
from .order_pricing import calculate_order_totals, order_uses_tax_inclusive_prices, percentage_cents
from .settings import settings

OPEN_REFUND_STATES = ("pending", "manual_required")
COMPONENTS = ("subtotal_cents", "service_charge_cents", "tax_cents", "tip_cents")


def verified_refunds_enabled(tenant_id: int | None) -> bool:
    return tenant_id is not None and tenant_id == settings.verified_refunds_tenant_id


def snapshot_refund_basis(order, tenant, items, *, currency=None, provider_mode=None):
    """Record exact component budgets against the immutable paid quantities."""
    active = sorted(
        (i for i in items if i.id and i.quantity > 0 and not i.removed_by_customer
         and i.removed_by_user_id is None and i.status != models.OrderItemStatus.cancelled),
        key=lambda i: i.id,
    )
    totals = calculate_order_totals(active, tenant=tenant, order=order)
    inclusive = order_uses_tax_inclusive_prices(order, tenant)
    lines = {}
    cumulative = 0
    service_allocated = 0
    tax_allocated = 0
    sale_tax = [
        min(i.quantity * i.price_cents, max(0, i.tax_amount_cents or 0)) if inclusive
        else percentage_cents(i.quantity * i.price_cents, i.tax_rate_percent or 0)
        for i in active
    ]
    service_tax = 0 if inclusive else max(0, totals.tax_cents - sum(sale_tax))
    for item, line_tax in zip(active, sale_tax):
        cumulative += item.quantity * item.price_cents
        service_end = totals.service_charge_cents * cumulative // max(1, totals.subtotal_cents)
        tax_end = service_tax * service_end // max(1, totals.service_charge_cents)
        lines[str(item.id)] = {
            "quantity": item.quantity,
            "subtotal_cents": item.quantity * item.price_cents,
            "service_charge_cents": service_end - service_allocated,
            "tax_cents": line_tax + tax_end - tax_allocated,
        }
        service_allocated, tax_allocated = service_end, tax_end
    order.refund_basis = {
        "version": 1,
        "lines": lines,
        "tax_inclusive": inclusive,
        "tip_cents": totals.tip_cents,
        "paid_cents": totals.total_cents,
        "currency": currency or (tenant.currency_code or "SGD").upper(),
        "provider_mode": provider_mode,
    }


def allocate_refund(basis, refunded_by_item, refunded_tip_cents, *, item_id=None, quantity=None):
    """Allocate successive units by cumulative share, including all residual cents."""
    lines = {}
    totals = dict.fromkeys(COMPONENTS, 0)
    for key, line in basis["lines"].items():
        if item_id is not None and key != str(item_id):
            continue
        old = refunded_by_item.get(key, 0)
        sold = line["quantity"]
        take = sold - old if item_id is None else quantity
        if take is None or take < 0 or old + take > sold:
            raise ValueError("That quantity is no longer refundable.")
        if not take:
            continue
        allocation = {"quantity": take}
        for field in COMPONENTS[:-1]:
            allocated = line[field] * (old + take) // sold - line[field] * old // sold
            allocation[field] = allocated
            totals[field] += allocated
        allocation["amount_cents"] = (
            allocation["subtotal_cents"] + allocation["service_charge_cents"]
            + (0 if basis["tax_inclusive"] else allocation["tax_cents"])
        )
        lines[key] = allocation
    if item_id is not None and not lines:
        raise ValueError("This item is not on the original paid receipt.")
    if item_id is None:
        totals["tip_cents"] = max(0, basis["tip_cents"] - refunded_tip_cents)
    return {
        **totals, "lines": lines, "tax_inclusive": basis["tax_inclusive"],
        "amount_cents": sum(line["amount_cents"] for line in lines.values()) + totals["tip_cents"],
    }
