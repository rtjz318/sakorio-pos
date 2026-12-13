# Morinaga customer and staff UI/UX QA runbook

Date: 14 December 2026 (Singapore). Scope: the restaurant service day, with special attention to HitPay interruption and recovery. This is the Morinaga-specific runbook; use the [master POS rerun brief](0175-sakorio-master-full-pos-rerun-qa-brief-2026-08-31.md) for the rest of the Sakorio platform.

## Stack and test environments

| Layer | What to verify | Evidence |
|---|---|---|
| Angular customer web | QR entry, categorized menu, modifier cards, cart, order state, hosted checkout handoff and return | Browser viewport, case ID, screenshots without QR secrets |
| Angular staff web and Android POS | Role access, floor, open/close table, cart, tender controls, customer orders, receipts and reports | Role, device, version, table and order reference |
| FastAPI / PostgreSQL | Table and tenant boundaries, payment state, stable totals, inventory and print jobs | API response or test output, order and job count; never record credentials |
| HitPay | Matching merchant/mode; hosted link, decline, abandoned browser, return, signed webhook and retries | Provider request/charge status, amount, currency, matching order reference |
| Kitchen display / printer agent | Paid-only tickets, printer 1 ramen/dry noodles, printer 2 other items, receipt route, retry/reprint | Kitchen state and physical slips counted separately; log dispatch vs actual paper |
| Live deployment | Staff/customer build identity, API/database health, migration, browser reload | Release commit, time in SGT, read-only production check |

Use disposable local fixtures for repeatable browser cases, isolated staging with an actual HitPay sandbox merchant for provider acceptance, and the restaurant tablet/printers for hardware acceptance. Keep production verification read-only unless a controlled real transaction is separately scheduled. Never use a customer's open table or cancel a real bill for QA. Capture starting state and verify cleanup after each test. Store order references and observed states, not full payment links, customer contact data, or QR access tokens.

## Customer flow

| Case | Browser journey and required result |
|---|---|
| UX-C01 | Scan a valid fixed table QR. Confirm restaurant/table identity; browse sections, search, clear the search, and find items without sideways overflow. Check invalid/old QR and closed-table messaging separately on staging. |
| UX-C02 | Open ramen options. Try adding with no required size; it must stay in the sheet. Choose regular/large/extra-large and toggle optional toppings. Price updates immediately, and the cart records the actual choices. |
| UX-C03 | Choose 2-piece and 4-piece Karaage from one product. Verify $6 and $11, correct selection feedback, and that closing the options sheet does not add a line. Verify differently configured items remain separate. |
| UX-C04 | Open cart, review quantities and item summaries, verify amount includes service charge and GST. Only **Pay with HitPay** is offered for QR checkout. Test touch sizing, keyboard/focus, and a narrow/short screen. |
| UX-C05 | Open an existing unpaid order. Verify order disclosure works with the keyboard. On uncertain HitPay payment, show an inline status message with a safe retry path. On verified payment, show confirmation without another charge or redirect. |
| UX-C06 | From a fresh cart, start checkout. Exactly one draft is posted and the original hosted link opens. Capture the order ID, expected total and provider reference. |
| UX-C07 | Actual sandbox: decline and retry, then abandon/refresh and reopen the same link. Check no duplicate payment request while status is uncertain. Expired or cancelled links can be replaced only after provider checks. |
| UX-C08 | Actual sandbox: pay, return with the browser, then repeat with the browser closed before return. Verify signed webhook and provider lookup reach the same settled order with one kitchen release and one customer receipt. |
| UX-C09 | Toggle QR payment off on staging. New QR checkout is unavailable without exposing cash/terminal fallback to guests; staff-entered POS ordering still works. Check existing pending payment and a separate device's table state. |
| UX-C10 | Reservation and walk-in: book, confirm, seat or join the queue, receive an update without refreshing, scan the fixed QR and verify the right visit. Test Sunday, past midnight, and table reuse with a second phone. |

## Staff flow

| Case | Browser journey and required result |
|---|---|
| UX-S01 | Select a table from the floor. Find products, categories and modifiers. Check menu card names/prices are readable without overlap. Confirm cart is reachable at all viewports. |
| UX-S02 | Add plain and customized lines, edit quantities and kitchen notes, switch between Cart and Orders, and confirm the cart persists for the same table. |
| UX-S03 | Review Bill / Pay: subtotal, service charge, GST and amount due. Pay-first mode has no button that sends an unpaid cart to the kitchen. Current orders and history remain separate. |
| UX-S04 | Return from cancelled or pending HitPay. The page remains usable; no mandatory recovery panel, switch-tender prompt, or stuck state. The unpaid bill is visible, with **Reopen HitPay link**. |
| UX-S05 | Click **Back to tables** while the payment is unpaid. Open a different table; its cart must be independent. Return to the original table and reopen its original link. The test must not mark paid or close the table. |
| UX-S06 | Leave a table with an unsent cart, open another table, and return. The original in-memory draft is retained only for that table and visit. Confirm no accidental transfer or loss on navigation within POS. |
| UX-S07 | Simulate an in-flight HitPay confirmation on browser return. Staff can leave and use another table immediately; a late response must not reopen the old drawer or clear another table's cart. |
| UX-S08 | In staging, exercise Open Table, open an empty table twice, close empty, attempt close with unpaid bill, pay, send/serve, close settled and seat the next guest. Check a waiter and a cashier account. |
| UX-S09 | Pay a staff-entered order with cash and terminal; record only after confirmed collection. For a QR bill with an unresolved HitPay outcome, staff cannot select another tender to bypass verification. |
| UX-S10 | Paid mixed order: verify correct table, modifiers, notes, and paid-only routing; then disconnect one printer and confirm the other still processes, recover the failed job, and verify receipt/reprint behavior. |
| UX-S11 | Find receipts by table; partial refund with reason and role, repeated refund protection, void correction, then verify reports and export match the accounting adjustment. |
| UX-S12 | Run reserve/queue → seat → order → pay → prep → serve → close → end-of-day reconciliation in one staging session. Repeat on the actual Android tablet and Wi-Fi/mobiles used in service. |

## Acceptance and execution

- Browser suite: `front/scripts/test-pos-menu-ux.cjs` against the local POS using Playwright and Chrome; run at 390×844, 768×450 and 1024×600. Keep fixture “hosted checkout” local. The integration suite uses Docker PostgreSQL and mocked HitPay; **a browser green result does not prove a live charge or printer output**.
- Payment and hard-stop checks: no new print jobs for an unpaid or ambiguous QR round; exactly one release for a verified charge; no alternate tender on a QR bill; no duplicate release on retries; no kitchen/cashier job sent to the wrong station. Compare the provider amount, staff bill, receipt and report.
- UX checks: back/escape works, focus is visible, selected options read clearly, checkout states do not trap the user, cart and payable amount remain readable, and errors include a next action without exposing provider details.
- Log each case as `PASS`, `FAIL`, `BLOCKED`, or `NOT RUN`; record layer (`Browser fixtures`, `Local database`, `HitPay sandbox`, `Restaurant hardware`, `Production read-only`) and attach the observed evidence. Never convert a blocked sandbox or hardware run into a pass based on mocks.
- Fix before go-live: any duplicate charge, unpaid receipt, cross-table cart leakage, inaccessible retry, wrong kitchen routing, or false paid status. After an update, repeat the original reproducer plus the affected adjacent journeys.

## 14 December execution results

| Cases | Result | Evidence and boundary |
|---|---|---|
| UX-C01–C04, UX-S01–S03 | PASS — browser fixtures | Phone, short tablet and landscape tablet; category search and reset, accessible modifier controls, exact option prices, cart edits, GST/service charge, and staff orders/history. Closed and invalid QR responses also checked on phone. |
| UX-C05–C06 | PASS — browser fixtures | Pending customer order: inline review then paid confirmation. Fresh customer round: one draft POST, one link request, local hosted checkout transition. No external provider request. |
| UX-S04–S07 | PASS — browser fixtures | Pending return, explicit retry failure, switch tables, restore independent unsent draft, reopen the original mocked link, and leave during in-flight confirmation without reopening the drawer. No tender override prompted or submitted. |
| UX-C07–C08, UX-S08–S11 | PASS — applicable local integration coverage; external acceptance pending | PostgreSQL-backed test suite: 108 passing across paid first, provider verification/replay, cash and terminal, reservations, queue, table lifecycle, printer routing, receipt adjustments/refunds and report time zone. No real merchant transaction, cashier login test or physical print. |
| UX-C09–C10, UX-S12 | NOT RUN end to end in staging or at the restaurant | Requires the staged payment configuration, customer/staff roles, real fixed QR, and tablet/printers. Local API coverage of queue and reservation behavior is not a substitute. |
| Actual HitPay sandbox and physical print | BLOCKED in this workspace | No merchant sandbox key and salt configured locally; no accessible restaurant hardware. Do not certify the payment provider or the print path until both are run. |

The Angular production-static build compiled successfully; existing style budget and CommonJS warnings remain. No production orders, charges, refunds or print jobs were created by this QA run.
