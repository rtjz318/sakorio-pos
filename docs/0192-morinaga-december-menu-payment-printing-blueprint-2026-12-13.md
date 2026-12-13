# Morinaga Ramen Izakaya — December menu and paid-first service blueprint

**Date:** 13 December 2026 (Singapore) · **Status:** implementation brief, not deployed or live-tested as part of this task.

**Target:** the existing Morinaga restaurant (previous deployment record: tenant 3), not the demo or other Sakorio restaurants. Confirm tenant identity in the staff UI and deployment configuration before any write.

**Sources:** the 11 menu photos supplied on 13 December; the Sakorio `development` checkout at `932f6cd0`; official HitPay references linked below. The photos supply menu data. Operating decisions come from the owner's request and the decision log in this document.

**Phase A follow-up:** [Live catalog dry run and owner decisions](0193-morinaga-catalog-replacement-dry-run-2026-12-13.md). That follow-up supersedes pending assumptions about bottled water, Kaedama and pictured drink offers below, and clarifies the $155 bottle match.

## 1. What needs to work at the restaurant

1. QR guests and staff see only the December menu. Old products disappear from new sales, but past bills, orders, sales reports and refund records remain intact.
2. A guest selects a ramen, chooses noodle size and eligible toppings, sees the full price, then selects **Pay & place order**. No customer **Pay at counter**, **Pay at cashier**, or request-payment substitute. Staff POS may still take cash/terminal **before** releasing the order, if the restaurant keeps those staff tenders. A failed online checkout must never silently submit food or create a counter payment request.
3. Kitchen and bar see only paid rounds. On the one Android tablet, Printer 1 prints Ramen and Dry Noodle prep tickets; Printer 2 prints all other prep tickets, including drinks. A mixed round is split automatically. Customer receipts stay separate from prep slips; keep the previously documented Printer 2 customer-copy setting unless the restaurant changes it.
4. Between 10:00 inclusive and 16:00 exclusive Singapore time, eligible $2.80 drinks are **$2.00** before charges (an $0.80 discount). At all other times the normal price returns automatically. No second lunch version of a drink.
5. Staff with refund permission can select a paid receipt, refund eligible items/quantities or the remaining full order, and see separately whether the money actually went back. Staff without permission cannot approve a refund. A refund does not undo or regenerate a kitchen ticket.

## 2. Stack and current gaps

| Layer | Reuse from Sakorio | Work in this change |
| --- | --- | --- |
| Angular customer web, staff web and Capacitor Android | QR menu and product popup, Cashier POS, Tables, Products, Receipts, kitchen/beverage displays | Expose new menu revision, current price and next change, paid-first messaging, staff collect-first, refund states and diagnostics. Verify packaged Android build uses the same API and rules. |
| FastAPI catalog and pricing | [`product_bulk_import.py`](../back/app/product_bulk_import.py) preview/confirm; [`category_codes.py`](../back/app/category_codes.py); [`product_customization.py`](../back/app/product_customization.py); [`order_pricing.py`](../back/app/order_pricing.py) | Current bulk import matches by name and does not publish a whole replacement with options, images and stations. Add a tenant-scoped staged catalog publish, server price/quote resolution and immutable sale snapshots. |
| FastAPI order and payment | [`main.py`](../back/app/main.py): `/menu/{table_token}/order`, `/orders/staff`, staff paid/finish actions, HitPay request, confirmation and webhook | Order creation currently enqueues prep slips and publishes kitchen-facing events. HitPay settlement enqueues a customer receipt. Move first release of paid-first prep work to verified settlement, with a common staff/provider path. |
| PostgreSQL, Redis | Orders, order items, receipt adjustments, products, print jobs; live events | Persist menu revision, quote/attempt, paid release and refund state under tenant scope; write durable work in database transactions and publish only after commit. Redis updates screens; it is not evidence of payment. |
| Android printer bridge | [`printing_service.py`](../back/app/printing_service.py), [`printing_routes.py`](../back/app/printing_routes.py), [`ESC/POS renderer`](../front/src/app/services/escpos-receipt-renderer.ts), [two-printer setup](0190-morinaga-one-tablet-two-printer-routing-2026-11-24.md) | Reuse station-scoped agents/profiles and one prep slip per paid unit. Use durable deduplication on release rather than a new random batch on each retry. Physically verify both routes and receipt font. |
| Receipts / payments | [`receipts.component.ts`](../front/src/app/receipts/receipts.component.ts) and the existing item-refund/void endpoints guarded by `receipt:adjust` | Existing receipt adjustments are accounting records, not HitPay reversals. Add a real refund workflow with explicit provider/manual states and reconciliation. Do not grant void powers just to let a cashier request or issue a refund. |

References: [HitPay Singapore Payment API](https://hitpayapp.com/sg/paymentapis), [HitPay Create Refund](https://docs.hitpayapp.com/apis/refund/refund), [HitPay OpenAPI](https://docs.hitpayapp.com/openapi.json). Verify the enabled methods, event payloads, refund eligibility and environments on the actual merchant account during sandbox testing. No keys, tokens, device addresses or customer data belong in this brief or test evidence.

## 3. Open decisions and proposed defaults

| ID | Confirm before | Proposed handling |
| --- | --- | --- |
| MOR-Q01 | Price schedule activation | Lunch price is $2.00, reduced **from $2.80**, not a discount on top of $2.00. Use a $2.00 target against an explicit list of the six $2.80 rows (including bottled water, which the photos list under Soft Drink); confirm water and whether any day-of-week exclusions apply. Leave $3.80 Calpis and alcohol unchanged. Default: all days the restaurant serves lunch. |
| MOR-Q02 | Noodle catalog publication | Apply noodle sizes to R1–R8 and T1–T3. No size or refill for M1 unless approved. Eligible Tonkotsu/KOTTERI ramen family: propose R1–R8 including Wafu, Shoyu and Specials; confirm eligibility before publishing. The sheet says Kaedama is a **refill**, not a size. Decide whether to offer it in the ramen popup as an optional prepaid refill with separate kitchen timing, or as a later paid add-on linked to an eligible bowl. Do not offer a Tsukemen refill. |
| MOR-Q03 | Drinks publication | Confirm whether Yume no Kaori's $18 offer (usual $26) and Ichiro's $14/$204 offer (usual $16/$245) are active and whether they expire. Confirm the identity of the pictured $155/720 ml bottle next to Kicchomu. Keep it off sale until identified. Kankiku is limited: leave it staff-confirmed/off QR until stock is verified. Confirm if $10 bottle keeping is a sellable staff charge; do not publish it as a drink by default. |
| MOR-Q04 | Refund enablement | Confirm which staff can request, approve or issue refunds, any limits, and who reconciles terminal/cash reversals. Safe initial policy: manager/owner approval or a specifically granted cashier permission; ordinary waiters can request only if a request queue is implemented. Never widen all staff or all tenants by default. |
| MOR-Q05 | Paid-first pilot | Confirm cash/terminal tender availability on the **staff** side, whether paid customer copies stay on Printer 2, and the provider-outage procedure. Staff collection is a separate, supervised path; it is never a public QR fallback. No unpaid preparation override. |

## 4. Phase A — Stage the replacement catalog (requests 1, 2 and 4)

**Backend / data.** Export the existing Morinaga catalog with product IDs, prices, availability, station, option groups, image references, tax mappings and inventory recipe links. Compare the to-be-added, to-be-replaced and to-be-retired rows in a dry run. Use stable tenant-local item codes/revision keys (menu codes for food, explicit internal codes for drinks); do not rely on display names or replace the whole database. Preserve historical references: retire old offers from new sales rather than hard-delete. For changed products, version offers or create successors where historical views resolve mutable product data. Check old order names, options, images where relevant, sales totals and refundable amounts before/after. Tables, reservations, QR links, accounts, station IDs, payment settings and other tenants are outside the catalog migration.

**Publishing.** Implement this as a tenant-scoped, permission-checked staged package and transactional activate/retire operation, with a batch ID and expected previous revision. Preview counts, stable IDs, station mappings, image availability, options, prices and holds; stale/duplicate imports or missing routing fail validation. Re-running the same revision is a no-op. Keep the previous revision and durable image references for rollback. Host approved crops on persistent storage; crop and visually match dish photos from the files, but use a neutral placeholder for missing/ambiguous assets rather than the wrong photo. No production import in this phase. Before activation, finish existing bills and pay/reconcile active quotes or retain their terms; old *unpaid carts* must revalidate and show unavailable/repriced lines before payment. No silently revised paid amounts.

**Menu/UI.** In this order: Ready Quick Bites → Quick Bites → Stir Fried Menu → Deep Fried Menu → Izakaya Menu → Ramen → Dry Noodle Menu → Drinks. Drinks has subsection headings, not extra top-level categories. Product cards show a clear price or “From” where portion prices vary. Preserve stable item codes, meaningful English display names and optional Japanese labels; printer readability must not depend on Japanese character support. Customer, waiter and cashier use the same choices and pricing. Do not publish duplicate standalone variants where the popup sells the exact same portion. Preserve separately listed dishes, e.g. a stand-alone $4 Kimchi is not the $2 ramen topping.

**Noodle popup.** For approved size-eligible items, require one **Noodle size** choice: Regular (included), Large (+$1.00), Extra Large (+$2.00). Remove the old $1.50/$3.00 choices from the active December catalog. Toppings on supported Ramen: optional Egg (+$2.00), Spring Onion (+$1.00), Kimchi (+$2.00), separately selectable. Kaedama on approved ramen only: Half (+$1.00), Full (+$2.00); no refill on T1–T3. If sold later, it is a new paid round linked to a qualifying item, not an edit of a paid order. If sold in the popup, label it separately from the upsize and make the kitchen instruction clear about when to serve it. Record each option and its own price in the sale snapshot. Reuse validated `choice` / `choices`, `multi` and `prices_cents`; add structured stable option codes or snapshots only where necessary. Cashier and Tables must not bypass required choices.

**Exit gate:** every active item and held item reconciles to §10; one uninterrupted QR, Tables and cashier pass on an isolated menu revision; history and unrelated tenants unchanged; activate only in Phase F.

## 5. Phase B — Map the two printers (request 3)

| Job | Destination | Rules |
| --- | --- | --- |
| Prep: Ramen or Dry Noodle Menu, including eligible paid refill | Printer 1 / Ramen station | Route by explicit product/station assignment, not keyword. A topping or noodle size travels with its bowl. |
| Prep: Ready Quick Bites, Quick Bites, Stir Fried Menu, Deep Fried Menu, Izakaya Menu, Drinks | Printer 2 / Other Food & Drinks station | Explicitly map all products, including Drinks. Preserve the beverage display lane if used, without sending a duplicate second slip. Configure the fallback if needed but validate 100% routing at publish. |
| Customer receipt | Printer 2, unless owner changes it | One paid customer receipt per settled round. No customer copy on Printer 1; mark reprints as copies. |

On the Android tablet: pair both devices, identify them on their self-test pages (two distinct MAC addresses even if both advertise the same name), then open **Settings → Kitchen stations** and **Settings → Printing → Android tablet printing**. Create two station-scoped agents and separate secure tablet profiles; enable customer copies only on the designated agent. Use the [existing two-printer procedure](0190-morinaga-one-tablet-two-printer-routing-2026-11-24.md). Confirm both profiles are running, connected and heartbeating. Check actual job ownership, not just `2/2 ready`. Before cutover, disable or narrow overlapping legacy agents so they cannot accidentally claim these jobs; first confirm those agents are not needed for other stations.

Keep one prep slip per paid item unit, with table, round ID, item, options and notes. Preserve the current larger ESC/POS font; check long names, line widths and cutters on both actual printer models. Snapshot destination when the settled release is created; printer reconnects do not reroute old jobs. Use durable unique job keys based on paid round/release ID, station, order-line ID, item unit and job type (or equivalent). Lease/retry on the same printer, independent profile loops, alert on stale/offline/failed jobs. If a socket writes but the acknowledgement is lost, physical delivery is **unknown**: avoid blind reprint, show the job for staff inspection, and log any operator-authorized reprint. No promise of physically exactly-once printing over Bluetooth.

**Exit gate:** physical paper evidence on both printers with one tablet, mixed round and quantity tests, both outage directions, restart and ambiguous-write handling. Bench/sandbox first; do not attach a production printer to unverified test work.

## 6. Phase C — Resolve lunch pricing on the server (request 5)

- Model an eligibility rule for the approved product/variant codes, tenant, currency, enabled state, weekday set and `Asia/Singapore` time window. Price in integer cents: base `280`, lunch `200`, savings `80`. No stacking with other promos unless explicitly approved. Do not rewrite Product prices at 10:00/16:00 with a scheduled job. Resolve the effective price from the server clock at quote time; use the same resolver in public menu, staff catalog/quote and order checkout. The app can refresh at the boundary or on resume, but client time is never the price authority.
- Return base/effective price, promotion label, quote ID/revision and expiry/next change. At 10:00 show `$2.00` and optionally the usual `$2.80`; at 16:00 revert automatically. Requote carts crossing a boundary before creating a payment attempt and present any changed total for confirmation. Lock amount/currency for an already-issued valid payment attempt. Align provider expiry with quote expiry where supported. Do not leave an indefinitely payable lunch link; if a late capture arrives, reconcile it against the frozen amount and apply the approved late-capture policy, never auto-charge the difference or print an expired round without reconciliation.
- Snapshot base, discount, modifier, quantity and bill/tax components. Calculate service charge and GST through the existing billing engine, not marketing copy or client arithmetic. Assuming existing Morinaga settings (10% service, GST 9% on subtotal plus service; verify configuration): one lunch drink $2.00 + $0.20 + $0.20 = **$2.40**; outside lunch $2.80 + $0.28 + $0.28 = **$3.36**. R1 with Large $13.80 + $1.38 + $1.37 = **$16.55**. Receipt, provider checkout, Reports and refunded amount must reconcile to the captured snapshot, even after a rule or menu change.

**Exit gate:** fixed-clock tests at 09:59:59, 10:00:00, 15:59:59 and 16:00:00 SGT, browser tests on a controlled staging clock or real boundaries, stale cart and in-flight quotes, noneligible drinks unchanged. Never shift the production clock to test this.

## 7. Phase D — Verify payment before release (request 7)

1. **Create a payable round, not a kitchen order.** For Morinaga only, add a tenant flag/mode (default unchanged for others). Persist a frozen checkout round scoped to the restaurant/table/session; it may be implemented with an order plus distinct payment/release fields, or a checkout intent. Keep unpaid rounds out of kitchen, beverage and actionable floor queues; cashier may see a separate pending-payment status. Close/cancel blocks or reconciles outstanding attempts. New rounds at the same table pay separately; never merge additions into a frozen/paid round. Do not send `new_order`/`items_added` kitchen alerts, print prep jobs, or deduct stock as completed prep while unpaid. Pending stock reservations, if required, must expire/release separately.
2. **Collect.** Customer sees **Pay & place order** and the complete total. Initiate tenant-scoped HitPay hosted checkout for the frozen amount. If disabled, unavailable or abandoned, keep checkout unavailable/pending with retry guidance, preserve the cart where safe, and decline a legacy pay-at-counter/request-payment path on the server for this mode. Staff POS/Tables uses **Collect payment** instead of **Send order** for unpaid items. If retained, cash can be recorded only by an authorized staff member after collection; a terminal decline, unsaved entry, or merely choosing a tender is not payment. Capture appropriate tender references and actor. No client may claim payment status.
3. **Verify and release as one operation.** Webhook or server-side provider confirmation verifies the tenant merchant, payment request/charge identity, round, successful capture, frozen amount and currency. Treat the browser return only as a UI signal. Save provider request and successful charge IDs separately (charge ID needed for refunds). On the one valid settlement transition, lock the round/attempt, mark paid, write kitchen/bar jobs, customer receipt and a release event/outbox in the same transaction. Concurrency/replay (including webhook versus browser confirmation, and concurrent staff tender versus HitPay) must not collect or release twice. A second unexpected capture is an exception to reconcile/refund, never a second kitchen release. Post-commit publishing/client polling must be recoverable if Redis or tablet goes offline. Release must not require the customer tab to stay open.
4. **Complete and recover.** Keep payment status separate from prep status (`pending → preparing → ready → served` after paid release); otherwise treating `paid` as a prep terminal state can hide the order from Kitchen. Show “Payment pending — not sent” or “Paid — sent to kitchen” from server status. For payment confirmed after cancellation, expiry or table reassignment, retain a reconciliation record against the original session and do not route to the next guests. Resume verified-but-unreleased work safely using the same dedupe keys. For orders already sent before cutover, preserve their existing state/jobs, do not backfill/reprint automatically, and require an explicit reconciliation plan for any open unpaid ones.

**Exit gate:** zero kitchen/bar visibility, jobs or prep release for pending/failed/cancelled orders across QR and all staff entry points. Verified payment releases the correct snapshot once, including repeat orders and missed browser redirects. A provider outage cannot silently enable unpaid ordering. Keep this gate enabled or pause ordering if recovery is needed after launch.

## 8. Phase E — Staff refunds that return money (request 6)

- **Staff UI:** Receipts → search by table/receipt → select item quantity or remaining full refund → preview original tender, paid total, previous refunds, amount, GST/service share and reason → confirm permission/approval. Show `Pending`, `Succeeded`, `Failed` or `Manual reversal required`; provide receipt/reference, audit history and actionable errors. Do not label an accounting-only entry “money refunded.” If a slip has printed and food has not been made, offer a separate audited cancel-prep workflow (or a clearly visible manual notice at launch). A refund does not undo prep, restock automatically, or reprint the original ticket.
- **Provider/ledger:** use the tenant merchant and successful HitPay **charge** ID (not payment-request ID) for the original tender. Validate actual method capabilities in sandbox. For terminal/cash without API reversal, guide staff to reverse externally or return cash; require actor/ref before recording completion. For historic sales without an attributable provider charge, reconcile manually with the original transaction. Never guess the identifier or retry in production blindly.
- **Consistency:** store tenant/actor/approver, reason, item/quantity, original paid snapshot, original tender reference, allocated refund totals, idempotency key, provider result/ID and timestamps. Calculate against amount actually captured, including historical discount and allocated service/GST in integer cents. Lock the receipt or reserve refundable quantity/amount while pending. Cap cumulative refunds to captured amount and line quantities; handle rounding residue on the final unit. Store intent before calling provider, use provider idempotency where supported plus local protection, and reconcile ambiguous timeouts before further attempts. Do not decrement money twice if initiated externally; match provider reference. Preserve the original receipt and use confirmed adjustments for net-sales reporting; define/report both original sale date and refund date without counting the same adjustment twice. Void is distinct from post-capture refund.

**Exit gate:** sandbox full and partial real provider reversals reconcile to HitPay and Reports; authorized and unauthorized roles verified; duplicate, concurrent and uncertain outcomes covered; cash/terminal process documented and practiced if enabled.

## 9. Phase F — Launch gates, case IDs and rollback

**Order:** A (stage) → B (bench routing) → C (pricing) → D (paid-first) → E (refunds) → F (combined pilot/publish). A–E can be demoed individually, but do not replace the live menu until the required parts work together. Each phase needs code review, scoped migrations/tests, a documented smoke pass and acceptance evidence. Build Angular production static output, examine frontend/backend container logs, verify Android signing/update compatibility and review role/tenant guards. Exercise workflows on the deployed Sakorio staging browser with approved test data and HitPay sandbox; add physical tablet/printer acceptance for print cases. Use a coordinated sandbox merchant or approved low-value pilot for any real charge/refund; no routine QA on live payments or customer tables. Below are planned tests, not passed results.

| Case ID | End-to-end procedure and pass condition |
| --- | --- |
| MOR-A01 | Dry-run catalog → review counts, revision, images and holds → import in staging → compare QR, POS and Tables item by item. All eight headings, prices, photos and choices match; no active old-only item. |
| MOR-A02 | Save an old item in a cart → activate staged menu in test → checkout refresh rejects/updates stale cart with explanation; earlier paid receipts, refund eligibility, other tenants and fixed table QR are unchanged. |
| MOR-A03 | Apply same staged revision twice → no duplicates; try failed activation → old revision remains wholly visible. Restore old revision in rehearsal without touching sales. |
| MOR-A04 | QR and cashier select R1 Large and egg → checkout → printed choice and captured amount match; R1 Regular is base price. Tsukemen upsize works but no refill appears; M1 does not inherit Tsukemen options. |
| MOR-A05 | Select C1 and C2 at 2/4 pieces, B2 half/full and B6 5/8 pieces → verify exact photo prices, modifiers and paper labels. No duplicate variant cards. |
| MOR-B01 | Pay for ramen, dry noodles, karaage and a drink in one round → ramen/dry prep on 1, others on 2; one separate paid customer copy on designated printer only. |
| MOR-B02 | Pay for two units and an eligible refill → one slip per unit on correct station with readable size, notes and round; no separate topping slip. Check large font and cuts. |
| MOR-B03 | Unplug each printer in turn → pay a mixed round → the healthy side prints, failed side queues only its jobs → reconnect/restart and inspect physical slips and retries. Simulate unknown delivery and verify staff review rather than blind double print. |
| MOR-C01 | As guest and cashier quote the same approved soft drink at all four boundaries, pay at lunch and outside it → $2.00/$2.80 base and matching checkout/receipt, no duplicate products. |
| MOR-C02 | Leave a lunch cart through 16:00 → see updated total before a new payment attempt. Reconcile a pending prior attempt separately; verify $3.80 Calpis and alcohol never receive the discount. |
| MOR-D01 | Scan → add item → start but abandon or fail payment → reload POS/KDS → zero prep jobs/tickets; retry succeeds and releases once. Confirm public “Pay at counter/cashier” is absent and legacy request is rejected for this tenant. |
| MOR-D02 | Pay but close customer tab before redirect → verified provider event releases correctly; repeat delivery/refresh/confirmation does not duplicate receipts or tickets. |
| MOR-D03 | Staff stages a round → terminal declined or cash not recorded → nothing prints → authorized collection → both KDS and correct printer receive only the paid round. Test other staff entry paths. |
| MOR-D04 | Pay round one → place round two at same table → only second-round items release and after separate payment. Conflicting callback/tender, expired or transferred session goes to reconciliation rather than next guests' kitchen queue. |
| MOR-D05 | Simulate provider outage/disabled online mode → no customer fallback, no jobs; paused orders can be safely reconciled. Verify clean recovery and QR/staff isolation for a different tenant. |
| MOR-E01 | Authorized cashier/manager partially refunds a customized item → amount matches original paid snapshot → provider confirms reversal, receipt and Reports show net, kitchen is unchanged. |
| MOR-E02 | Complete remaining refund, including pennies → cannot exceed captured amount. Double-click, concurrent staff and unclear provider response do not issue duplicate refunds; unauthorized staff cannot approve or submit a direct refund. |
| MOR-E03 | Refund staff cash/terminal sale where allowed → manual reversal state until recorded with evidence. Unpaid order uses cancel, not refund; historical unavailable charge ID is escalated. |
| MOR-F01 | On the real tablet and a guest phone, run two tables concurrently: scan → browse/size → pay → both stations prep → serve → receipt/refund if approved → close table → new session, no prior order leakage or reprint. |

**Cutover:** choose a quiet window; export catalog and confirm recoverable database/media backups, actual unit totals, merchant/webhook configuration and both printer profiles. Drain/reconcile old in-flight payments and print jobs. Deploy code with the flag off, validate health, stage and verify menu, then change the effective menu and paid-first settings in the planned window with checkout paused during the switch if not transactional together. Resume a limited pilot only when a mixed paid order prints correctly and an abandoned one never reaches the kitchen. Record deployed SHA/APK, tenant, activated revision, test IDs, time, evidence, who signed off and unresolved gaps. Monitor aged unpaid/paid-not-released rounds, provider amount mismatches, duplicate settlement/release attempts, stale print jobs and pending refunds. Any wrong charge, paid order not released, unpaid ticket, wrong station or double refund means stop pilot and reconcile before reopening.

**Rollback:** pause new QR checkout (and affected POS actions), restore the previous catalog revision and mappings without deleting new orders or payment/refund/print records. Keep both verified-payment reconciliation and the unpaid-release gate running for rounds created in paid-first mode. Inspect known paid-but-not-released orders and ambiguous print/refund jobs individually. Roll back code only if compatible with the additive schema and active records; do not restore a stale database over sales collected after cutover, re-enqueue all jobs or revert to unpaid preparation. Resume only after a clean paid-first smoke test.

## 10. December menu transcription for import review

Prices are SGD before service and GST. Food count: **46 product cards** when variants are choices. Drinks: **33 candidate cards** at the granularity below (including two held/controlled entries; no separate bottle-keeping fee). Counts exclude toppings, upsizes and refills as catalog cards. IDs and names identify photos; portions/prices separated by `/` are choices on one product unless listed on distinct rows. Verify source crops and all amounts in the import preview.

| Category | Code | Item | Price / choices |
| --- | --- | --- | --- |
| Ready Quick Bites | A1 | Kimchi | 4.00 |
| Ready Quick Bites | A2 | Takowasa (Octopus with Wasabi) | 6.00 |
| Ready Quick Bites | A3 | Herring and Herring Roe with Malt | 7.00 |
| Ready Quick Bites | A4 | Salted Squid | 6.00 |
| Ready Quick Bites | A5 | Chanja (Spicy Fermented Cod Entrails) | 5.00 |
| Ready Quick Bites | A6 | Shark Cartilage with Plum Paste | 7.00 |
| Ready Quick Bites | A7 | Cucumber with Refreshing Ginger Flavor | 5.00 |
| Ready Quick Bites | A8 | Radish Pickles with Yuzu | 5.00 |
| Quick Bites | A9 | Cold Tofu | 5.00 |
| Quick Bites | A10 | Tantan Tofu | 7.00 |
| Quick Bites | A11 | Boiled Seasoned Egg | 2.00 |
| Quick Bites | A12 | Edamame | 6.00 |
| Quick Bites | A13 | Seasoned Bamboo Shoots (Menma) | 6.00 |
| Quick Bites | A14 | Boiled Gyoza Dumplings with Ponzu Sauce | 6.00 (3 pcs) |
| Quick Bites | A15 | Spicy Negi Chashu | 7.00 |
| Quick Bites | A16 | Aburi (Seared) Chashu | 8.00 (5 slices) |
| Stir Fried Menu | B1 | Stir-Fried Bean Sprouts | 12.00 |
| Stir Fried Menu | B2 | Mapo Tofu | Half 9.00 / Full 15.00 |
| Stir Fried Menu | B3 | Stir-Fried Shrimp with Egg and Wood Ear Mushroom | Half 9.00 / Full 15.00 |
| Stir Fried Menu | B4 | Stir-Fried Pork Hearts with Chives and Bean Sprouts | Half 9.00 / Full 15.00 |
| Stir Fried Menu | B5 | Stir-Fried Pork Liver with Chives | Half 9.00 / Full 15.00 |
| Stir Fried Menu | B6 | Pan-Fried Gyoza Dumplings | 5 pcs 9.00 / 8 pcs 12.00 |
| Deep Fried Menu | C1 | Deep Fried Chicken (Karaage) | 2 pcs 6.00 / 4 pcs 11.00 |
| Deep Fried Menu | C2 | Deep Fried Chicken with Yurinchi Sauce | 2 pcs 7.00 / 4 pcs 12.00 |
| Deep Fried Menu | C3 | Deep Fried Gyoza Dumplings | 6.00 (3 pcs) |
| Deep Fried Menu | C4 | Shrimp with Mayonnaise Sauce | 16.00 |
| Deep Fried Menu | C5 | Shrimp in Chili Sauce | 16.00 |
| Izakaya Menu | D1 | French Fries | 5.00 |
| Izakaya Menu | D2 | Deep Fried Hokkaido Burdock | 8.00 |
| Izakaya Menu | D3 | Cream Croquette | 10.00 (2 pcs) |
| Izakaya Menu | D4 | Deep Fried Octopus | 10.00 |
| Izakaya Menu | D5 | Coarsely Minced Sausages | 10.00 (5 pcs) |
| Izakaya Menu | D6 | Deep Fried Sweet Shrimp | 10.00 |
| Izakaya Menu | D7 | Deep Fried Small Fish (Mehikari) | 12.00 |
| Ramen | R1 | Tonkotsu Ramen | 12.80 |
| Ramen | R2 | Japanese-style (Wafu) Tonkotsu Ramen | 12.80 |
| Ramen | R3 | KOTTERI Collagen Ramen | 13.80 |
| Ramen | R4 | Special Tonkotsu Ramen | 18.80 |
| Ramen | R5 | Special Japanese-style (Wafu) Tonkotsu Ramen | 18.80 |
| Ramen | R6 | Special KOTTERI Collagen Ramen | 19.80 |
| Ramen | R7 | Tonkotsu Shoyu Ramen | 12.80 |
| Ramen | R8 | Special Tonkotsu Shoyu Ramen | 18.80 |
| Dry Noodle Menu | T1 | Tsukemen | 13.80 |
| Dry Noodle Menu | T2 | Spicy Tsukemen | 14.80 |
| Dry Noodle Menu | T3 | Savory Dashi Shoyu Tsukemen | 14.80 |
| Dry Noodle Menu | M1 | Mazesoba Dry Noodles | 12.80 |

| Drinks subsection | Item | Price / choices |
| --- | --- | --- |
| Beer | Asahi Super Dry | 9.00 (330 ml) |
| Whisky | Kaku Highball | 10.00 / glass |
| Whisky | Suntory Whisky Kaku | 128.00 / bottle (700 ml) |
| Whisky | Chita Highball | 13.00 / glass |
| Whisky | The Chita | 168.00 / bottle (700 ml) |
| Whisky | Ichiro's Malt & Grain | Menu offer 14.00 / glass or 204.00 / bottle (700 ml); usual 16.00 / 245.00; confirm offer |
| Shochu | DAIYAME | Glass 10.00 / Bottle (900 ml) 110.00 |
| Shochu | Mitake | Glass 11.00 / Bottle (900 ml) 120.00 |
| Shochu | Chill Green Spicy & Citrus | Glass 11.00 / Bottle (720 ml) 110.00 |
| Shochu | Kicchomu | 145.00 / bottle (720 ml) |
| Shochu | Unconfirmed bottle pictured beside Kicchomu | 155.00 / bottle (720 ml); hold |
| Shochu Cocktail | Lemon Sour | 11.00 / glass |
| Shochu Cocktail | Calpis Sour | 11.00 / glass |
| Shochu Cocktail | Oolong High | 10.00 / glass |
| Shochu Cocktail | Green Tea High | 10.00 / glass |
| Shochu Cocktail | Coke High | 11.00 / glass |
| Plum Wine | Beniotome Umeshu | 10.00 / glass |
| Soft Drinks | Oolong Tea | 2.80; proposed lunch 2.00 |
| Soft Drinks | Green Tea | 2.80; Hot / Cold; proposed lunch 2.00 |
| Soft Drinks | Coca-Cola | 2.80; proposed lunch 2.00 |
| Soft Drinks | Coca-Cola Zero | 2.80; proposed lunch 2.00 |
| Soft Drinks | Sprite | 2.80; proposed lunch 2.00 |
| Soft Drinks | Calpis | 3.80; Water / Soda; no lunch discount |
| Soft Drinks | Bottled Water | 2.80; proposed lunch 2.00, confirm |
| Sake | Mogamigawa | 43.00 (300 ml) |
| Sake | Hanauyou Dewasansan | 43.00 (300 ml) |
| Sake | Iwaki Kotobuki | 98.00 (720 ml) |
| Sake | Yamatoya Zennai | 98.00 (720 ml) |
| Sake | Kankiku | 118.00 (720 ml); limited, staff confirmation |
| Sake | Danchigai Karakuchi (Super Dry) | 118.00 (720 ml) |
| Sake | Yume no Kaori | Usual 26.00 (180 ml); pictured offer 18.00; confirm offer |
| Fruit Liquor & Wine | Peach Liquor | 11.00 / glass; On the Rocks / With Soda |
| Fruit Liquor & Wine | Yuzu Wine | 13.00 / glass; On the Rocks / With Soda |

**Start the next implementation session with Phase A's export and dry run.** Keep activation for Phase F after owner decisions, sandbox payments/refunds and two-printer physical QA are complete.
