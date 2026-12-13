# Morinaga Phase C — lunch drink pricing and rollout

13 December 2026 (Singapore). Phase B hardware acceptance is deferred to the client site; neither printer settings nor live payment settings were changed in this phase.

## Pricing rule

Oolong Tea, Green Tea, Coca-Cola, Coca-Cola Zero, Sprite and Bottled Water cost **SGD 2.00** from **10:00 inclusive to 16:00 exclusive, Asia/Singapore**, and **SGD 2.80** otherwise. Calpis and alcoholic drinks are outside the promotion. These are base prices before service charge and GST. The rule uses the server clock and integer cents; it does not update the editable base prices or require a scheduled task. Targets are the six canonical December product names in the opted-in tenant, with a $2.80 base-price guard. Review the list if a drink is renamed or repriced.

The QR menu, public browse menu, cashier POS and Tables read effective prices from the same resolver. Catalog editing still displays the base price. Open menus refresh at the next server-reported price boundary. If a cart was built at an old price the server rejects it with `MENU_PRICE_CHANGED`; the UI refreshes the draft and requires a second action to send. An existing order line keeps its accepted unit price, and identical items at different prices do not merge. HitPay and receipts continue using stored order amounts; they do not rerun the current lunch rule against an accepted order or an existing payment request.

## Verification and activation

- 59 local Docker tests passed: pricing boundary and tenant-scope coverage, public and staff catalog parity, stale/missing price rejection, order lines across 16:00, and existing menu, payment, cashier and customization regressions.
- Angular production-static build and local hot-reload compilation passed. Browser smoke verified local landing/version and public route rendering; no local demo catalog was present for that public route smoke. Full priced browser/tablet validation still belongs to the pilot. No live sales or test payments were submitted.
- The rule **defaults off**. Before setting `MORINAGA_LUNCH_PRICING_TENANT_ID=3` on the Sakorio API, confirm tenant 3 is Morinaga and all six live base prices are $2.80. Deploy the matching customer and staff web builds and update the installed Android staff bundle first; an old client does not acknowledge the effective price and would be blocked from submitting those drinks after activation.
- In the browser and on the installed client, exercise the boundary cases in the [blueprint](0192-morinaga-december-menu-payment-printing-blueprint-2026-12-13.md) with an isolated test table or sandbox. Include a draft held across 16:00, a second round on an already-open lunch bill, and one noneligible item. Check the accepted price through the bill and payment amount. With Morinaga's 10% service and 9% GST, a single $2.00 drink is $2.40 and a single $2.80 drink is $3.36.
- Rollback: unset the tenant option on the API and refresh open order clients. The base catalog is untouched; accepted line prices and payment amounts stay as recorded. Resolve any pending payment with its existing reference. Do not resubmit or reprice existing orders.
