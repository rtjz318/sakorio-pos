# Morinaga Phase B — printer routes staged, hardware acceptance pending

13 December 2026 (Singapore) · Morinaga Ramen Izakaya, tenant 3. See the [December blueprint](0192-morinaga-december-menu-payment-printing-blueprint-2026-12-13.md) and the [Android setup and physical acceptance procedure](0190-morinaga-one-tablet-two-printer-routing-2026-11-24.md).

## What changed on the live tenant

Added two prep stations under **Settings → Kitchen stations** and confirmed that both appear in **Settings → Printing → Receipt route**:

| New station | Intended prep jobs | Customer receipts |
| --- | --- | --- |
| Ramen — Printer 1 | The 12 Ramen and Dry Noodle products in the December catalog, including their selected modifiers | No |
| Other Food & Drinks — Printer 2 | The other 66 sellable products, including drinks | Yes, if keeping the existing plan |

The existing food and beverage defaults remained **Kitchen** and **Beverages**. No product was remapped, no pairing tokens were issued, no existing agent was disabled, and no order, payment, or print job was submitted. Adding the two selectable stations is staging only, not a printer cutover.

## What the live browser showed

- **0/2 print agents online**; 0 waiting, 0 needing attention and 17 completed in the recent job window when checked. Both existing agents were local bridges configured for **All stations**, not one-agent-per-station. An all-stations legacy agent can claim station-specific tickets if it reconnects; do not run it alongside the two new agents when proving routing.
- The desktop Chrome/browser display is not an Android print worker. Its Android controls were disabled. It cannot verify the connected or paired state of the two physical Bluetooth printers, and a browser preview is not a printed receipt.
- A station has one display lane: kitchen or bar. Routing both food and drinks to `Other Food & Drinks — Printer 2` as configured uses its **kitchen** lane. If the restaurant must retain a separate Drinks lane on KDS, verify that requirement before changing defaults. Supporting separate display lanes that share Printer 2 may require a separate mapping; do not assume the current single-station profile leases both stations.

## Hardware cutover checklist

1. Pick a quiet service window and confirm the two devices are powered, stocked with paper, and paired in Android Settings. Identify each by its Bluetooth address or self-test so identical device names cannot swap destinations. Open the **installed Sakorio Android app → Settings → Printing**.
2. Create one pairing token scoped to **Ramen — Printer 1** and one scoped to **Other Food & Drinks — Printer 2**. Select **Sakorio tablet app** and **Native Android tablet Bluetooth**. Enable customer/cashier receipts only for Printer 2. Bind each token to its actual paired printer on the tablet; do not put tokens in chat or Git. Start both profiles and verify distinct connections and two fresh heartbeats. If setup fails, leave existing defaults intact.
3. Before switching traffic, confirm no unprocessed work on the existing routes. Stop the unscoped bridges for the test; disable their server agents only after the scoped setup is verified and cutover is ready. Keep the pre-cutover route/station settings recorded for rollback. Assign the 12 noodle items explicitly to Printer 1, then verify the other 66 resolve to Printer 2 by explicit mapping or approved food/bar defaults. Check KDS lane visibility and the inactive products separately.
4. Use an isolated test visit and an approved test tender or controlled sandbox. Confirm one ramen or dry-noodle slip goes to Printer 1, one Karaage and one drink go to Printer 2, and a mixed order emits the expected number of slips with the modifiers and table/order identity. Confirm the customer copy appears only on Printer 2 if enabled. Verify reconnect/retry at each printer and repeat after an app restart. Use the remaining DUAL cases in the [acceptance procedure](0190-morinaga-one-tablet-two-printer-routing-2026-11-24.md).
5. If a device is offline, a job reaches the wrong station, or a live paid ticket is stuck, stop new test submissions and reconcile jobs by order before retrying. Do not generate catch-up jobs blindly or replay completed receipts. Restore the former product/default mappings if the split cannot be completed safely.

**Handoff:** The next required observation is two distinct printer profiles with fresh heartbeats on Morinaga’s tablet, followed by physical slips from a mixed test order. The online split has not been certified.
