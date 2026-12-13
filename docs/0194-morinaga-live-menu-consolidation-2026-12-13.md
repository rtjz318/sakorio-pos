# Morinaga December menu — live consolidation

13 December 2026 (Singapore) · Morinaga Ramen Izakaya (tenant 3)

The owner requested that all portions of a dish be selectable on one card and that only the December menu remain available. Changes were made in the live Morinaga staff browser using the [verified catalog draft](catalogs/morinaga-december-2026.draft.json) and [replacement dry run](0193-morinaga-catalog-replacement-dry-run-2026-12-13.md). This was catalog configuration, not a code deployment.

## Published configuration

- There are **78 sellable entries**: 46 food and 32 drinks. The cashier's menu shows eight categories, including one Drinks category with subsection metadata. The read-only public menu renders the drink subsections as individual browse headings; the products remain categorized under Drinks.
- A single required portion picker replaces separate cards for C1 Karaage ($6/$11), C2 Yurinchi chicken ($7/$12), B2–B5 half/full ($9/$15), and B6 pan-fried gyoza 5/8 pieces ($9/$12). Existing server-owned option surcharges calculate each selected portion. Ichiro's, DAIYAME, Mitake and Chill Green also use single cards with glass/bottle choices; Yume no Kaori is a single $18 offer. Added Peach Liquor and Yuzu Wine with the original menu artwork and serving choices. Green Tea and Calpis offer temperature/mixer choices, respectively.
- R1–R8 and T1–T3 offer Regular / Large (+$1) / Extra Large (+$2); R1–R8 also have the three photographed topping choices. Kaedama is not offered. M1 is unmodified for portion options because the menu does not specify any.
- **37 existing rows made unavailable:** 24 old-only listings, 12 duplicate/secondary listings, and the stock-held Kankiku. Used the reversible availability control, not Delete or Delete all. The retained records and references still exist in Products with a Restore action; public browse and new cashier item selection exclude them. This does not amend any items already placed or assert that a stale pre-cutover browser/cart was exercised.
- Retained existing matching product images; added the two new drink crops and the missing T3 dish image from the December sheets. Public menu had image elements on 66 entries; verified artwork loaded for the three newly attached images. Twelve listed drinks have no individually pictured asset: Calpis Sour, Coke High, Green Tea High, Lemon Sour, Oolong High, Bottled Water, Calpis, Coca-Cola, Coca-Cola Zero, Green Tea, Oolong Tea and Sprite. Kept these explicit menu entries available without assigning inaccurate photos.

## Browser verification

| Check | Result |
| --- | --- |
| Live public menu after reload | 78 entries; zero of the hidden item names; one C1 catalog card. |
| Cashier POS | 78 selectable products. Confirmed C1 $6/$11, C2 4 pieces $12, B2 full $15, B6 8 pieces $12, Ichiro's 700 ml $204 and T3 Extra Large $16.80 in the live option dialogs. |
| Customer table QR | Searching Karaage returned one catalog result; the same card also appears in the independent Popular carousel. Selected 4 pieces. Cart showed $11.00 subtotal, $1.10 service, $1.09 GST and $13.19 total. |
| Cleanup | Cleared the unsent customer cart and restored the test table to idle/QR closed. No test order, payment, refund or print job was submitted. |

The six eligible lunch drinks now have the December **$2.80 normal catalog price**, including bottled water. Automatic **$2.00** lunch pricing (10:00–16:00 SGT) remains a separate implementation. Physical printer routing, paid-first service, and money-returning staff refunds were not changed in this catalog operation.
