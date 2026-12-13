"""Tenant-scoped refund workflow. Moving money and recording it are separate steps."""
from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
from typing import Annotated
from uuid import NAMESPACE_URL, UUID, uuid5

import requests
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlmodel import Session, select

from . import models
from .db import get_session
from .permissions import Permission, require_permission
from .receipt_refund_service import OPEN_REFUND_STATES, allocate_refund, verified_refunds_enabled

router = APIRouter(prefix="/receipts", tags=["Receipts"])
Manager = Annotated[models.User, Depends(require_permission(Permission.RECEIPT_REFUND))]
Database = Annotated[Session, Depends(get_session)]


class RefundSelection(BaseModel):
    item_id: int | None = Field(default=None, gt=0)
    quantity: int | None = Field(default=None, gt=0)


class RefundSubmission(RefundSelection):
    reason: str = Field(min_length=3, max_length=500)
    request_key: UUID
    expected_cents: int = Field(gt=0)


class RefundResolution(BaseModel):
    reference: str | None = Field(default=None, max_length=120)
    abandon_manual: bool = False


def refund_public(row: models.ReceiptRefund) -> dict:
    return {
        "id": row.id, "order_id": row.order_id, "item_id": row.order_item_id,
        "quantity": row.quantity, "state": row.state, "tender": row.tender,
        "currency": row.currency, "amount_cents": row.amount_cents, "reason": row.reason,
        "reference": row.provider_refund_id or row.manual_reference,
        "note": row.note, "created_by_user_id": row.created_by_user_id,
        "resolved_by_user_id": row.resolved_by_user_id,
        "created_at": row.created_at.isoformat(),
        "resolved_at": row.resolved_at.isoformat() if row.resolved_at else None,
        **{key: row.allocation[key] for key in ("subtotal_cents", "service_charge_cents", "tax_cents", "tip_cents", "tax_inclusive")},
    }


def _receipt(session, tenant_id, order_id):
    order = session.exec(select(models.Order).where(
        models.Order.id == order_id, models.Order.tenant_id == tenant_id,
        models.Order.deleted_at.is_(None),
    ).with_for_update()).first()
    if not order:
        raise HTTPException(404, "Receipt not found.")
    return order


def _attempts(session, order):
    return session.exec(select(models.ReceiptRefund).where(
        models.ReceiptRefund.tenant_id == order.tenant_id, models.ReceiptRefund.order_id == order.id,
    )).all()


def _quote(session, order, selection, attempts):
    if not verified_refunds_enabled(order.tenant_id):
        raise HTTPException(404, "Verified refunds are not enabled.")
    if not order.paid_at or order.status == models.OrderStatus.cancelled:
        raise HTTPException(409, "Only paid, non-voided receipts can be refunded.")
    if not order.refund_basis:
        raise HTTPException(409, "Historical receipt has no verified payment snapshot. Ask a manager to reconcile it against the original receipt.")
    tender = order.payment_method
    if tender not in {"cash", "terminal", "hitpay"}:
        raise HTTPException(409, "Original payment method needs reconciliation.")
    if tender == "hitpay" and not (order.hitpay_charge_id and order.refund_basis.get("provider_mode")):
        raise HTTPException(409, "No verified original HitPay charge is linked. Reconcile in the merchant dashboard.")
    if (selection.item_id is None) != (selection.quantity is None):
        raise HTTPException(422, "Select an item and quantity, or refund the full remainder.")
    if any(row.state in OPEN_REFUND_STATES for row in attempts):
        raise HTTPException(409, "Resolve the existing refund before creating another.")
    order_items = session.exec(select(models.OrderItem).where(models.OrderItem.order_id == order.id)).all()
    refunded_by_item = {str(i.id): i.refunded_quantity for i in order_items if i.refunded_quantity}
    succeeded = [row for row in attempts if row.state == "succeeded"]
    recorded_by_item: dict[str, int] = {}
    for row in succeeded:
        for key, line in row.allocation["lines"].items():
            recorded_by_item[key] = recorded_by_item.get(key, 0) + line["quantity"]
    if refunded_by_item != recorded_by_item or session.exec(select(models.ReceiptAdjustment.id).where(
        models.ReceiptAdjustment.tenant_id == order.tenant_id,
        models.ReceiptAdjustment.order_id == order.id,
        models.ReceiptAdjustment.adjustment_type == models.ReceiptAdjustmentType.receipt_void,
    )).first() is not None:
        raise HTTPException(409, "Earlier receipt adjustments need manager reconciliation before another refund.")
    refunded_cents = sum(row.amount_cents for row in succeeded)
    refunded_tip = sum(row.allocation["tip_cents"] for row in succeeded)
    try:
        allocation = allocate_refund(order.refund_basis, refunded_by_item, refunded_tip,
                                     item_id=selection.item_id, quantity=selection.quantity)
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc
    if not 0 < allocation["amount_cents"] <= order.refund_basis["paid_cents"] - refunded_cents:
        raise HTTPException(409, "No refundable amount remains for that selection.")
    return allocation, refunded_cents


def _hitpay_api(tenant, mode, path, *, payload=None, key=None):
    # No global/demo credential fallback for money movement.
    secret = (tenant.hitpay_api_key or "").strip()
    if not secret or mode not in {"live", "sandbox"} or (tenant.hitpay_mode or "sandbox").strip().lower() != mode or (tenant.is_demo and mode != "sandbox"):
        raise ValueError("Original merchant configuration is unavailable.")
    host = "api.hit-pay.com" if mode == "live" else "api.sandbox.hit-pay.com"
    headers = {"X-BUSINESS-API-KEY": secret, "Accept": "application/json"}
    if key:
        headers["Idempotency-Key"] = key
    response = requests.request("POST" if payload else "GET", f"https://{host}/v1/{path}",
                                json=payload, headers=headers, timeout=8, allow_redirects=False)
    if not 200 <= response.status_code < 300:
        raise ValueError("Merchant returned a non-success response.")
    data = response.json()
    if not isinstance(data, dict):
        raise ValueError("Unexpected merchant response.")
    return data


def _money_cents(value):
    try:
        amount = Decimal(str(value)) * 100
        if amount.is_finite() and amount == amount.to_integral_value():
            return int(amount)
    except (InvalidOperation, ValueError, OverflowError):
        pass
    return None


def _uuid(value):
    try:
        return str(UUID(str(value)))
    except (TypeError, ValueError):
        return None


def _success(session, order, row, actor, *, settled_at=None):
    now = settled_at or datetime.now(timezone.utc)
    for item_key, part in row.allocation["lines"].items():
        item = session.get(models.OrderItem, int(item_key))
        if not item or item.order_id != order.id or item.refunded_quantity + part["quantity"] > item.quantity:
            raise HTTPException(409, "Receipt lines need reconciliation before recording this refund.")
        item.refunded_quantity += part["quantity"]
        session.add(item)
        session.add(models.ReceiptAdjustment(
            tenant_id=order.tenant_id, order_id=order.id, order_item_id=item.id,
            adjustment_type=models.ReceiptAdjustmentType.item_refund, quantity=part["quantity"],
            amount_cents=part["amount_cents"], reason=row.reason, created_by_user_id=actor, created_at=now,
        ))
    if row.allocation["tip_cents"]:
        session.add(models.ReceiptAdjustment(
            tenant_id=order.tenant_id, order_id=order.id, adjustment_type=models.ReceiptAdjustmentType.item_refund,
            amount_cents=row.allocation["tip_cents"], reason=row.reason, created_by_user_id=actor, created_at=now,
        ))
    row.state, row.note, row.resolved_at, row.resolved_by_user_id = "succeeded", None, now, actor


def _provider_result(session, order, row, data, actor, *, expected_id=None):
    refund_id = _uuid(data.get("id"))
    valid = (
        refund_id and (not expected_id or refund_id == expected_id)
        and _uuid(data.get("payment_id")) == row.payment_id
        and _money_cents(data.get("amount_refunded")) == row.amount_cents
        and _money_cents(data.get("total_amount")) == order.refund_basis["paid_cents"]
        and str(data.get("currency") or "").upper() == row.currency
    )
    if not valid:
        row.note = "Provider response did not match this refund. Verify it in the merchant dashboard; do not retry."
        return
    # Refuse a refund already attached to a different attempt.
    if session.exec(select(models.ReceiptRefund.id).where(
        models.ReceiptRefund.tenant_id == row.tenant_id, models.ReceiptRefund.provider_mode == row.provider_mode,
        models.ReceiptRefund.provider_refund_id == refund_id, models.ReceiptRefund.id != row.id,
    )).first() is not None:
        row.note = "This provider refund ID was already recorded."
        return
    row.provider_refund_id = refund_id
    state = data.get("status")
    if state == "succeeded":
        try:
            settled_at = datetime.fromisoformat(str(data.get("refunded_at")).replace("Z", "+00:00"))
            if settled_at.utcoffset() is None:
                settled_at = None
        except ValueError:
            settled_at = None
        _success(session, order, row, actor, settled_at=settled_at)
    elif state in {"failed", "cancelled", "canceled"}:
        row.state, row.note = "failed", "HitPay confirmed that this refund did not succeed."
        row.resolved_at, row.resolved_by_user_id = datetime.now(timezone.utc), actor
    else:
        row.note = "HitPay has not confirmed the refund yet."


@router.post("/{order_id}/refund-preview")
def preview_refund(order_id: int, body: RefundSelection, user: Manager, session: Database):
    order = _receipt(session, user.tenant_id, order_id)
    allocation, refunded = _quote(session, order, body, _attempts(session, order))
    return {**allocation, "paid_cents": order.refund_basis["paid_cents"], "refunded_cents": refunded,
            "tender": order.payment_method, "currency": order.refund_basis["currency"]}


@router.post("/{order_id}/refunds")
def start_refund(order_id: int, body: RefundSubmission, user: Manager, session: Database):
    order = _receipt(session, user.tenant_id, order_id)
    attempts = _attempts(session, order)
    reason = body.reason.strip()
    if len(reason) < 3:
        raise HTTPException(422, "Enter a refund reason.")
    key = str(body.request_key)
    existing = next((row for row in attempts if row.request_key == key), None)
    if existing:
        if (existing.order_item_id, existing.quantity, existing.reason, existing.amount_cents) != (
            body.item_id, body.quantity, reason, body.expected_cents,
        ):
            raise HTTPException(409, "This refund key belongs to a different request.")
        return refund_public(existing)
    allocation, refunded = _quote(session, order, body, attempts)
    if body.expected_cents != allocation["amount_cents"]:
        raise HTTPException(409, "Refund amount changed. Preview it again.")
    tender, basis = order.payment_method, order.refund_basis
    payment_id = _uuid(order.hitpay_charge_id) if tender == "hitpay" else None
    tenant = session.get(models.Tenant, order.tenant_id)
    if tender == "hitpay":
        if not payment_id:
            raise HTTPException(409, "Original HitPay charge needs reconciliation.")
        try:
            charge = _hitpay_api(tenant, basis["provider_mode"], f"charges/{payment_id}")
        except (ValueError, requests.RequestException) as exc:
            raise HTTPException(502, "Could not verify the original payment with HitPay. No refund was submitted.") from exc
        if (_uuid(charge.get("id")) != payment_id
            or _money_cents(charge.get("amount")) != basis["paid_cents"]
            or str(charge.get("currency") or "").upper() != basis["currency"]
            or _money_cents(charge.get("refunded_amount")) != refunded
            or charge.get("status") not in {"succeeded", "completed", "paid", "partially_refunded"}):
            raise HTTPException(409, "HitPay and Sakorio balances differ. Reconcile before issuing another refund.")
    row = models.ReceiptRefund(
        order_id=order.id, tenant_id=order.tenant_id, request_key=key, tender=tender,
        currency=basis["currency"], payment_id=payment_id, provider_mode=basis.get("provider_mode"),
        state="pending" if tender == "hitpay" else "manual_required", order_item_id=body.item_id,
        quantity=body.quantity, allocation=allocation, amount_cents=allocation["amount_cents"],
        reason=reason, created_by_user_id=user.id,
    )
    session.add(row)
    session.commit()  # No provider POST without a durable local intent.
    if tender == "hitpay":
        refund_id = row.id
        try:
            data = _hitpay_api(tenant, basis["provider_mode"], "refund", payload={
                "payment_id": payment_id, "amount": float(Decimal(row.amount_cents) / 100),
            }, key=str(uuid5(NAMESPACE_URL, f"sakorio-refund:{payment_id}:{key}")))
        except (ValueError, requests.RequestException):
            data = None
        order = _receipt(session, user.tenant_id, order_id)
        row = session.get(models.ReceiptRefund, refund_id, populate_existing=True)
        if row.state == "pending":
            if data is None:
                row.note = "HitPay outcome is unknown. Reconcile in the merchant dashboard; do not retry."
            else:
                _provider_result(session, order, row, data, user.id, expected_id=row.provider_refund_id)
            session.add(row)
            session.commit()
    return refund_public(row)


@router.post("/{order_id}/refunds/{refund_id}/resolve")
def resolve_refund(order_id: int, refund_id: int, body: RefundResolution, user: Manager, session: Database):
    order = _receipt(session, user.tenant_id, order_id)
    row = next((attempt for attempt in _attempts(session, order) if attempt.id == refund_id), None)
    if not row:
        raise HTTPException(404, "Refund not found.")
    if row.state not in OPEN_REFUND_STATES:
        return refund_public(row)
    reference = (body.reference or "").strip()
    if body.abandon_manual:
        if row.state != "manual_required" or len(reference) < 3:
            raise HTTPException(409, "Only an unperformed manual reversal can be cancelled. Enter a reason.")
        row.state = "failed"
        row.note = f"Manager confirmed no money was returned: {reference}"
        row.resolved_at, row.resolved_by_user_id = datetime.now(timezone.utc), user.id
        session.add(row)
        session.commit()
        return refund_public(row)
    if row.state == "manual_required":
        if len(reference) < 3:
            raise HTTPException(422, "Enter a unique reference after returning the money.")
        if session.exec(select(models.ReceiptRefund.id).where(
            models.ReceiptRefund.tenant_id == row.tenant_id, models.ReceiptRefund.tender == row.tender,
            models.ReceiptRefund.manual_reference == reference,
        )).first() is not None:
            raise HTTPException(409, "This reversal reference is already recorded.")
        row.manual_reference = reference
        _success(session, order, row, user.id)
    else:
        if not row.note and not row.provider_refund_id and datetime.now(timezone.utc) - row.created_at < timedelta(seconds=30):
            raise HTTPException(409, "HitPay submission is still in progress. Check again shortly.")
        provider_id = row.provider_refund_id or _uuid(reference)
        if not provider_id:
            raise HTTPException(422, "Enter the refund ID from the HitPay merchant dashboard.")
        try:
            data = _hitpay_api(session.get(models.Tenant, row.tenant_id), row.provider_mode, f"refund/{provider_id}")
        except (ValueError, requests.RequestException) as exc:
            raise HTTPException(502, "Could not verify the HitPay refund. Do not retry the payment reversal.") from exc
        _provider_result(session, order, row, data, user.id, expected_id=provider_id)
    session.add(row)
    session.commit()
    return refund_public(row)
