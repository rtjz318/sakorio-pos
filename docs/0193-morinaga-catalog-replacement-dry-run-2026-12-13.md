# Morinaga December menu — live replacement dry run

**Date:** 13 December 2026, Singapore · **Scope:** Phase A, read-only preview.

**Target:** Morinaga Ramen Izakaya, tenant 3, verified in the live staff browser and public menu.

**Artifacts:** [Draft catalog manifest](catalogs/morinaga-december-2026.draft.json) · [Technical blueprint](0192-morinaga-december-menu-payment-printing-blueprint-2026-12-13.md).

The manifest is a staging contract, **not** a file to send to the existing bulk import's Save action. Its base prices are in SGD cents before service and GST. It maps every proposed card to its existing visible product names, if any, and carries portion groups, lunch eligibility, destination printer plan, one availability hold and the old-only products to retire. The name mappings are review evidence, not stable IDs or instructions to delete rows.

## Confirmed decisions

- **Lunch:** Bottled water is **$2.00** from **10:00 through 15:59:59 Singapore time** and **$2.80** otherwise. The same rule applies to Oolong Tea, Green Tea, Coca-Cola, Coca-Cola Zero and Sprite. Calpis (Water or Soda) is **$3.80**, with no lunch discount. No runtime pricing rules were turned on during the preview.
- **Noodles:** Keep Regular (included), Large (+$1.00), and Extra Large (+$2.00) for R1–R8 and T1–T3. No Kaedama product or option in the replacement. The current separate Kaedama row is on the retirement list. No size option on M1 because the sheet does not specify one for Mazesoba.
- **Pictured specials:** Yume no Kaori is **$18/180 ml**; collapse the $26 duplicate into the one $18 offer. Ichiro's Malt & Grain is **$14/glass** or **$204/700 ml bottle**. No automatic end date or fallback to the crossed-out price is implied; change the offer only on a later instruction.
- **Bottle and availability:** The live staff catalog and public menu already identify the photographed $145 yellow and $155 pottery bottles as Kicchomu 720 ml, so both prices were included using those established item names. Kankiku stays in the draft at $118/720 ml, excluded from the sellable preview until staff confirms stock, per the menu note. No automatic bottle-keeping charge was added.

## Observed in the live browser

| Check | Result |
| --- | ---: |
| Existing staff Products rows and public menu cards, viewed independently | 113 each |
| Replacement food cards | 46 |
| Replacement drink cards, including one held for stock | 33 |
| Proposed sellable cards submitted to **Preview import** | 78 |
| Existing importer: exact-name updates / new-name creates / invalid | 23 / 55 / 0 |
| Preview name, base price, category or subcategory mismatch | 0 |
| Staff Products rows after cancelling preview | 113, same names, categories, prices and displayed availability |

Method: signed in to the named Morinaga tenant, read the staff Products table and the public menu, and compared the replacement by name/dish identity to the fresh live listing. Pasted only the 78 rows' names, base cents, categories and drink subsections into **Products → Bulk import → Preview import**. Read the returned preview table row by row, then chose **Cancel**; **Save 78 products** was not used. This operation did not replace, retire, or add any live products. The browser preview did not write prices, images, options, taxes, station bindings or discounts.

The existing catalog actually showed **$5.00** for each of the six eligible drinks and **$6.00** for Calpis at the time of this dry run. The new **$2.80** normal price, **$2.00** lunch price and **$3.80** Calpis price come from the new menu and owner instruction, not the old live prices. The draft records both the replacement base and the lunch rule without overwriting the live catalog.

## Replacement reconciliation

| Disposition | Count | Meaning |
| --- | ---: | --- |
| Existing primary items matched to a sellable successor | 76 | Same dishes/drinks, potentially renamed, recategorized, repriced or given options; includes 23 exact-name matches. |
| Existing primary item held | 1 | Kankiku. |
| Existing secondary listings folded into an option or canonical offer | 12 | Includes duplicate portions, glasses/bottles and Yume's duplicate $26 row. Do not sell separately after cutover. |
| Existing old-only products to retire from new sales | 24 | Explicit list in the manifest, including Kaedama, rice dishes not in the new photos, and the $0.10 Test row. Preserve source rows and sales/receipt links. |
| New cards without a live equivalent | 2 | Peach Liquor and Yuzu Wine. |

The existing-side totals are `76 + 1 + 12 + 24 = 113`; the proposed sellable count is `76 + 2 = 78`. Of the importer's 55 proposed creates, **53** are old items with changed names, and **2** are genuinely new. Do not apply the name-based preview as the replacement. In particular, menu codes A7–A14 changed across dishes, and the old `R3 Kimchi Fried Rice`/`R4 Aburi Pork Chashu Don` are unrelated to the new R3/R4 ramen. Match dish identity and verified tenant product ID, not reused printed codes or price alone. The public menu showed an image on at least one existing match for 63 of the 78 proposed cards. These are reuse candidates, not verified image replacements.

## Before publication

1. Take a recoverable, tenant-scoped catalog and media snapshot with actual product IDs, availability, current modifiers, assigned stations, historical/stock references and active carts. This dry run captured the browser-visible baseline, not that full rollback export. Verify all matches and product photos using the supplied images where needed, and recheck counts just before cutover.
2. Build/stage the atomic catalog publish and retirement flow from the manifest. The current preview does not validate or import option groups, in-place retirement, media, schedule execution, station routing or historical receipt safety. Exercise those on staging, including renamed foods, drink variants and any staff-only or stock-held items.
3. Complete lunch boundary, paid-first and refund checks, plus a physical mix of Printer 1 and Printer 2 jobs from one tablet. Activate only through the controlled cutover in the blueprint. No live menu publication, refund, payment or print job was attempted here.
