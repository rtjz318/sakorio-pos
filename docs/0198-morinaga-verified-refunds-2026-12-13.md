# Morinaga Phase E — staff refunds

Status: implemented on the development branch. The money-moving workflow defaults off. No live merchant call, payment, refund, deployment or printer setting change was made during development.

## Staff procedure

1. An owner or administrator opens **Receipts** and finds the paid table receipt. Choose **Refund item** and the quantity, or **Refund remaining balance**. Preview the original tender and payment, previously confirmed refunds, item/service/GST allocation, and the proposed total. Enter a clear reason.
2. **HitPay:** submit once. A confirmed result is recorded against the original charge. If it remains **Pending**, check the existing attempt from Receipts; use the HitPay refund ID from the merchant dashboard if Sakorio did not receive one. Never submit a second refund to resolve an uncertain result. A known rejection is recorded only when HitPay identifies the matching refund and confirms failure; an ambiguous network error or mismatch stays pending.
3. **Cash or external terminal:** prepare the reversal in Sakorio, return the money using the original tender, then record an auditable cash-log or terminal reversal reference. No card numbers or bank details. If nothing was returned and the reversal is no longer needed, a manager can cancel the manual intent with a reason. Pending/manual attempts do not change the receipt or sales.
4. The original receipt and kitchen tickets stay intact. Refund approval does not cancel preparation, print a second ticket, or put stock back. Notify the kitchen separately where relevant. Do not use **Void** to handle an already paid receipt in verified mode. Ordinary waiters do not have the money-movement permission.

## Developer notes

- `receipt_refund_service.py` allocates amounts from a paid-order snapshot, including tax-inclusive treatment, service charge, historical quantities, cent rounding and optionally the remaining tip on a full refund. Catalog price and tax settings are not reread for the refund quote. There is no speculative historical backfill.
- `receipt_refund_routes.py` uses the tenant-scoped **receipt:refund** permission, validates the reviewed amount, and serializes new attempts on the order. A persisted open attempt blocks additional refunds, including a replay with a new key. Replaying the same key returns the original intent; the provider call is not repeated. The provider idempotency key is scoped to the original charge; the workflow does not rely on that protection being enabled in production. Pending attempts survive a process crash.
- The merchant charge is read before submission and compared with the captured total, currency and previously refunded balance; a mismatch, including an external refund not recorded in Sakorio, blocks a second reversal. Provider results must match the charge, refund ID, refund amount and currency. Recovery uses only a read of the existing provider refund, not another money-moving call. A pending HitPay attempt with **no** merchant refund ID needs manager/provider support; it must not be cleared only because it is old.
- Receipt balances and Reports net collections for the **original sale date** reflect confirmed refund allocations. **Refunds by confirmation date** is a separate reconciliation figure, not a second deduction. Legacy accounting adjustments remain distinct; historical receipts without a trustworthy paid snapshot or original HitPay charge require manual reconciliation. Do not use the prelaunch sales-reset script to remove refund audit records.
- API references: [Create refund](https://docs.hitpayapp.com/apis/refund/refund), [Get refund detail](https://docs.hitpayapp.com/apis/refund/refund-details), and [HitPay OpenAPI charge detail](https://docs.hitpayapp.com/openapi.json).

## Acceptance

Local verification: 56 PostgreSQL-backed tests passed with mocked HitPay, including existing payment, cashier, receipt, reports, routing and route-authorization regressions. Angular production compilation passed with existing style budget/CommonJS warnings. Local landing and database health returned HTTP 200; an unauthenticated refund preview returned HTTP 401. This was not a live or sandbox merchant transaction, nor an authenticated browser/tablet walkthrough.

| Case | Local coverage |
| --- | --- |
| MOR-E01 | Item refund for a customized-price ramen, followed by refunding the remainder. Original SGD 49.64 reconciles to SGD 16.54 + SGD 33.10. No kitchen state or print-job change. |
| MOR-E02 | Stale quote, replay, separate duplicate while pending, uncertain provider response, wrong provider amount, and later verification. Reports net the original sale date and expose confirmation-date refunds separately. |
| MOR-E03 | Owner/admin only; waiter and second tenant rejected. Manual cash reversal requires a unique reference; an unperformed manual attempt can be cancelled without reducing sales. Unpaid receipts cannot be refunded. |
| MOR-E04 | Earlier external refund and missing historical charge block new automated money movement. |

## Before enabling

1. Apply migration `20261213150000` with a compatible API and staff web/tablet build. Leave `VERIFIED_REFUNDS_TENANT_ID` unset in production. Enable only for the intended staging tenant with a sandbox merchant.
2. Run the [Phase E blueprint cases](0192-morinaga-december-menu-payment-printing-blueprint-2026-12-13.md) on a real browser and the client tablet. Exercise partial and remaining refunds for each enabled HitPay tender; compare the returned charge/refund IDs and exact cents with the merchant dashboard. Confirm cash/terminal evidence entry, duplicate taps, concurrent staff, network failure, and a refund that posts on a different date.
3. At rollout, verify the live tenant ID and manager access. Do not automatically refund historical orders with missing evidence. If pausing, stop new attempts via the flag but continue reconciling existing attempts. No bulk resend or destructive reset.
