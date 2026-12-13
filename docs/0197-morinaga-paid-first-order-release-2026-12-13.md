# Morinaga Phase D — payment before kitchen release

13 December 2026 (Singapore). Implemented behind the API setting `PAID_FIRST_TENANT_ID`, which is unset by default. This phase does not enable the setting in production, collect real payments, change the catalog, or change either physical printer.

## Customer, cashier and kitchen

- **QR:** Guests select items and tap **Pay Now**. Sakorio saves a single unpaid round, then offers HitPay. The round is labelled **Awaiting payment — not sent to kitchen**. The old **Pay at cashier** option is unavailable in this mode. If new QR checkout is disabled or cannot be configured, staff take new orders in POS. A second round can be placed at the same table after the first is paid.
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

Verification: 53 local PostgreSQL-backed tests passed, covering Phase D plus checkout, legacy POS, lunch pricing, printer routing and route-policy regressions. The Angular production build passed; the existing component style budget and QR-library CommonJS warnings remain. The browser check was a local route smoke test, not a paid end-to-end browser transaction.

## Before activation

1. Deploy compatible API, customer web, staff web and Android builds with the flag off. Apply migration `20261213130000`. Verify the actual Morinaga tenant ID, deployed versions and merchant environment; do not copy production secrets into staging.
2. Run the [Phase D blueprint cases](0192-morinaga-december-menu-payment-printing-blueprint-2026-12-13.md) in staging with HitPay sandbox. Verify the actual payment-request and charge payloads, signed callback, redirect on mobile, delayed/duplicate delivery, pending link recovery, cashier fallback during downtime, and tenant isolation with a second test tenant. Confirm that an outage does not lead staff to double-collect.
3. At the client site, finish two-printer acceptance. Verify a paid mixed order goes to the right stations, with no physical output for an unpaid order, and that staff can reconcile a paid order if a device is offline.
4. Before the cutover, resolve existing open bills, in-flight checkouts and print jobs. Activate the flag only for the verified Morinaga tenant. If recovery is needed, pause new ordering and leave existing paid-first records and their reconciliation paths intact. Unsetting the flag alone does not change previously created rounds and is not a safe way to reopen unrestricted QR ordering mid-pilot.

Provider reference: [HitPay payment request status](https://docs.hitpayapp.com/apis/payment-request/get-payment-status) and [HitPay webhook events](https://docs.hitpayapp.com/apis/guide/events).
