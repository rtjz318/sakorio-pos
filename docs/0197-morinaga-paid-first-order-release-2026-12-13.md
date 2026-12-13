# Morinaga Phase D — payment before kitchen release

13 December 2026 (Singapore). The initial implementation used the optional API setting `PAID_FIRST_TENANT_ID`. The 14 December follow-up enables the policy for the production Morinaga tenant through migration `20261214100000` when the matching API is deployed. The environment override remains useful for testing other tenants. No live payments or printer settings were changed during local development.

## Customer, cashier and kitchen

- **QR:** Guests select items and tap **Pay with HitPay**. Sakorio saves a single unpaid round, then offers HitPay. The round is labelled **Awaiting payment — not sent to kitchen**. Guests cannot choose **Pay at cashier**, and staff cannot release QR orders by recording a manual tender, even before HitPay checkout starts. No kitchen/bar tickets or customer receipt jobs are created before confirmed payment. If QR checkout is disabled or its HitPay key or webhook salt is missing, staff take separate orders in POS. A second round can be placed at the same table after the first is paid.
- **Cashier:** Save for payment from Tables, or take payment from POS. Use **Record cash received** or **Record terminal payment** only after cash is received or the physical terminal displays approval. Sakorio does not infer approval from choosing a tender. Do not collect another tender against a round with an outstanding HitPay attempt.
- **Kitchen/bar:** Unpaid rounds produce no prep tickets or jobs. Once paid, the current routing configuration produces one durable prep job per item unit. The kitchen tracks preparation independently of payment; mark items served before closing the table. Existing customers' rounds are not combined with the next party's visit.

## Verification and recovery

The order row stores the release status, hosted checkout linkage, expected amount/currency, and captured charge ID. The server verifies HitPay using the order's tenant credentials before it settles an online round. Signed webhook delivery and browser confirmation use the same locked settlement path. Settlement and print-job creation commit together; repeated confirmation does not create another release. Kitchen refresh can pick up previously committed work independently of the live notification.

**Pay with HitPay** and POS **Reopen HitPay link** open the already-saved single-use link without an extra provider status lookup. HitPay controls whether that link is still payable. Only if the link is missing or **Refresh expired link** is chosen does Sakorio look up the previous request. It matches the exact reference, amount, currency, and order. A replacement is issued only after HitPay confirms the old link is closed with no successful or in-flight payment. Replacements get distinct references (`pos-order-<order ID>-<attempt suffix>`); the initial reference is `pos-order-<order ID>`.

Missing, ambiguous, or unavailable provider results leave the order unpaid without blocking staff navigation. **Back to tables** leaves the dining session and bill open. In the merchant dashboard, check the reference, amount, and payment timestamp. Do not take another payment, reset the table, or edit database payment fields. An authenticated completion webhook is also verified with HitPay before it can recover and release a round. A late completion for a superseded or no-longer-active round requires staff reconciliation and does not print a second ticket. A POS void is not proof of a provider refund.

**Cancel order** (or removing the only remaining item) cancels an unpaid customer order in Sakorio immediately, even when HitPay is unavailable. The order leaves the active table bill but is retained for audit. After responding, Sakorio attempts to close the old HitPay link. This cleanup is best effort: the link can remain payable at HitPay if the provider cannot confirm closure, so do not reuse it. Any later confirmed payment on the cancelled order is logged for merchant reconciliation; it does not reopen the order, print, or trigger an automatic refund.

**Remove item** on an unpaid customer round also saves immediately. For a partially edited round, the API retains the old HitPay request ID, amount and reference for cleanup and reconciliation. It hides the old link and only offers a replacement at the revised total after HitPay confirms the old link is no longer payable. A payment verified against the retired checkout cannot settle the edited round, does not print and requires merchant reconciliation. Staff edits and quantity changes retain the previous synchronous verification rule. Verify actual hosted link closure in the merchant sandbox; mocked responses only prove Sakorio's handling of the result.

For a failed first checkout, look in API logs for `HitPay checkout create failed` and the order/reference. The log includes HTTP status, exception type, and recognized validation field names, not credentials or provider response bodies. A structured HTTP 422 validation rejection does not leave an unknown-payment hold. Other unclear failures stay on hold. Verify actual request creation plus one paid/recovered order in HitPay sandbox independently of the mocked regression suite before sign-off.

| Case | Local evidence |
| --- | --- |
| MOR-D01 | Unpaid QR round absent from kitchen and print queue; legacy cashier fallback and unpaid prep status change rejected. Local browser rendered the cancelled checkout return without claiming success. |
| MOR-D02 | Staff cash and terminal record after collection; kitchen release creates the expected jobs; closing is rejected before service. |
| MOR-D03 | Mocked HitPay request resume, pending status, wrong amount, capture verification, signed webhook replay, capture ID and job count. No merchant network calls. |
| MOR-D04 | Subsequent round is independent; a timeout cannot start a second checkout on the same round or convert it to cash; unpaid cancellation works during a provider timeout; late capture cannot print. |

Initial verification: 53 local PostgreSQL-backed tests passed. The 14 December follow-up passed 52 targeted local tests for checkout, legacy POS, verified refunds and printer routing. Tests verify that a QR draft cannot be settled manually, that a failed or pending payment queues no print jobs, and that verified payment replay does not create duplicate kitchen or customer receipt jobs. No physical printer or live payment was tested.

## Before activation

1. Deploy compatible API, customer web, staff web and Android builds together. The API migration `20261214100000` enables the rule only for tenant 3 when its exact restaurant name matches Morinaga and it is not a demo. Do not deploy that migration to production until the previous open bills/checkouts are settled, HitPay is ready, and there is a quiet service window. Do not copy production secrets into staging.
2. Run the [Phase D blueprint cases](0192-morinaga-december-menu-payment-printing-blueprint-2026-12-13.md) in staging with HitPay sandbox. Verify the actual payment-request and charge payloads, signed callback, redirect on mobile, delayed/duplicate delivery, pending link recovery, cashier fallback during downtime, and tenant isolation with a second test tenant. Confirm that an outage does not lead staff to double-collect.
3. At the client site, finish two-printer acceptance. Verify a paid mixed order goes to the right stations, with no physical output for an unpaid order, and that staff can reconcile a paid order if a device is offline.
4. Before cutover, resolve existing open bills, in-flight checkouts and print jobs. The migration does not rewrite or reprint any order already placed. If recovery is needed, pause new QR ordering and leave existing paid-first records and their reconciliation paths intact. Unsetting the environment override does not clear the stored tenant policy or previously created rounds.

Provider reference: [HitPay payment request status](https://docs.hitpayapp.com/apis/payment-request/get-payment-status) and [HitPay webhook events](https://docs.hitpayapp.com/apis/guide/events).
