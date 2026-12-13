# Morinaga Phase D — payment before kitchen release

13 December 2026 (Singapore). The initial implementation used the optional API setting `PAID_FIRST_TENANT_ID`. The 14 December follow-up enables the policy for the production Morinaga tenant through migration `20261214100000` when the matching API is deployed. The environment override remains useful for testing other tenants. No live payments or printer settings were changed during local development.

## Customer, cashier and kitchen

- **QR:** Guests select items and tap **Pay with HitPay**. Sakorio saves a single unpaid round, then offers HitPay. The round is labelled **Awaiting payment — not sent to kitchen**. Guests cannot choose **Pay at cashier**, and staff cannot release QR orders by recording a manual tender, even before HitPay checkout starts. No kitchen/bar tickets or customer receipt jobs are created before confirmed payment. If QR checkout is disabled or its HitPay key or webhook salt is missing, staff take separate orders in POS. A second round can be placed at the same table after the first is paid.
- **Cashier:** Save for payment from Tables, or take payment from POS. Use **Record cash received** or **Record terminal payment** only after cash is received or the physical terminal displays approval. Sakorio does not infer approval from choosing a tender. Do not collect another tender against a round with an outstanding HitPay attempt.
- **Kitchen/bar:** Unpaid rounds produce no prep tickets or jobs. Once paid, the current routing configuration produces one durable prep job per item unit. The kitchen tracks preparation independently of payment; mark items served before closing the table. Existing customers' rounds are not combined with the next party's visit.

## Verification and recovery

The order row stores the release status, hosted checkout linkage, expected amount/currency, and captured charge ID. The server verifies HitPay using the order's tenant credentials before it settles an online round. Signed webhook delivery and browser confirmation use the same locked settlement path. Settlement and print-job creation commit together; repeated confirmation does not create another release. Kitchen refresh can pick up previously committed work independently of the live notification.

If a create request times out before Sakorio receives its request ID, staff must check the merchant dashboard for `pos-order-<order ID>`; do not charge again, reset the table, or clear payment fields to work around the hold. A verifiably expired/cancelled linked checkout can be cancelled in the guest UI and replaced with a new round. A late confirmed capture for a cancelled or no-longer-active round is flagged in API logs for manual reconciliation and does not print. There is no operator reconciliation screen for unknown attempts in this phase. Phase E covers staff refunds; a POS void is not proof of a provider refund.

| Case | Local evidence |
| --- | --- |
| MOR-D01 | Unpaid QR round absent from kitchen and print queue; legacy cashier fallback and unpaid prep status change rejected. Local browser rendered the cancelled checkout return without claiming success. |
| MOR-D02 | Staff cash and terminal record after collection; kitchen release creates the expected jobs; closing is rejected before service. |
| MOR-D03 | Mocked HitPay request resume, pending status, wrong amount, capture verification, signed webhook replay, capture ID and job count. No merchant network calls. |
| MOR-D04 | Subsequent round is independent; a timeout cannot start a second checkout or convert to cash; verified expiry can cancel; late capture cannot print. |

Initial verification: 53 local PostgreSQL-backed tests passed. The 14 December follow-up passed 52 targeted local tests for checkout, legacy POS, verified refunds and printer routing. Tests verify that a QR draft cannot be settled manually, that a failed or pending payment queues no print jobs, and that verified payment replay does not create duplicate kitchen or customer receipt jobs. No physical printer or live payment was tested.

## Before activation

1. Deploy compatible API, customer web, staff web and Android builds together. The API migration `20261214100000` enables the rule only for tenant 3 when its exact restaurant name matches Morinaga and it is not a demo. Do not deploy that migration to production until the previous open bills/checkouts are settled, HitPay is ready, and there is a quiet service window. Do not copy production secrets into staging.
2. Run the [Phase D blueprint cases](0192-morinaga-december-menu-payment-printing-blueprint-2026-12-13.md) in staging with HitPay sandbox. Verify the actual payment-request and charge payloads, signed callback, redirect on mobile, delayed/duplicate delivery, pending link recovery, cashier fallback during downtime, and tenant isolation with a second test tenant. Confirm that an outage does not lead staff to double-collect.
3. At the client site, finish two-printer acceptance. Verify a paid mixed order goes to the right stations, with no physical output for an unpaid order, and that staff can reconcile a paid order if a device is offline.
4. Before cutover, resolve existing open bills, in-flight checkouts and print jobs. The migration does not rewrite or reprint any order already placed. If recovery is needed, pause new QR ordering and leave existing paid-first records and their reconciliation paths intact. Unsetting the environment override does not clear the stored tenant policy or previously created rounds.

Provider reference: [HitPay payment request status](https://docs.hitpayapp.com/apis/payment-request/get-payment-status) and [HitPay webhook events](https://docs.hitpayapp.com/apis/guide/events).
