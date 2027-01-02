# Sakorio: 300 full service journeys

Morinaga Ramen Izakaya, 2 January 2027. Each case ends in paid staff receipts, verified ticket routing and reconciliation. Synthetic amounts in SGD. Order IDs reset for each 15-case batch.

**Read the results:** 300 completed checkouts, including 30 two-order settlements. 288 completed without a different QR pattern; 12 required one (9 lunch and 3 dinner). Those 12 are conditional completions, not first-scan passes. This run covers the two ordering channels and meal settings on a representative catalog, not every production product or a physical payment or printer. See the [four-page assessment](0208-Sakorio-Shift-QA-2027-01-02.docx).

## Reproduce the automated run

Use an isolated local development stack with pos-front, pos-back and pos-postgres, and the tested customer build and extracted APK 2.1.43 assets. Set QA_WEB_ROOT to the built customer browser directory, PLAYWRIGHT_MODULE to the Playwright package, CHROME_PATH to the browser executable and QR_DECODER_PATH to the local html5-qrcode.min.js. From the repository root, run:

```text
node front/scripts/test-service-shifts.cjs tmp/extracted-apk-2143/assets/public 0
```

Replace 0 with each family number through 19. Family f covers cases 15f + 1 through 15f + 15. Optional further arguments are zero-based basket indices 0–14. Confirm a PASS summary for each family, not just per-visit RESULT lines. Database IDs and QR patterns vary. The bridge uses isolated signed-in sessions and local HTTP interception, not live accounts, native plugins or live WebSockets. It creates a temporary dinnerqa database per invocation and removes it on normal exit.

For the settings checks, run family 0 three more times with exactly one flag set to 1 per invocation: CHECK_BOUNDARIES (26 comparisons), CHECK_SWITCHES (8 saved browser combinations) or CHECK_CROSSING (2 open-cart transitions). The service clock is simulated in Singapore time; order and table timestamps use the same clock. The 36 checks are not counted as journeys.

[Lunch QR](#lunch-qr)  •  [Lunch tablet](#lunch-tablet)  •  [Dinner QR](#dinner-qr)  •  [Dinner tablet](#dinner-tablet)  •  [Evidence](0208-shift-evidence.json)

## How to repeat one scenario

Start with the settings above the group and the table in the row. Use each row’s final basket and the group instructions together. For a quantity increase, start at one. For combined payment, the fries are the second phone’s order. For a held dinner, Chef special is round two. Temporary sides removed before payment are not in the final basket.

Every QR visit uses a generated, signed table QR image decoded in the browser. An alternate pattern means a new rendering of the same URL was needed, not a second sale. Staff operate the extracted APK interface in a tablet-sized browser. Online approval uses a simulated HitPay page and signed webhook; cash and terminal use staff recording controls. No physical money, printer, device camera or live service is involved.

The scenario ends when staff can see the paid table receipt(s), the saved items, modifiers, quantities and tender agree, and simulated agents process the tickets. Both final copies must match the expected total. The report for the batch must reconcile. Ticket codes: X = Xprinter kitchen; F = Epson food; D = Epson drinks; U = unpaid Xprinter bill; R and C = restaurant and customer copies on Xprinter. This is a job inventory, not paper order.

## Lunch QR

### 001–015: Pay online

**Setup:** auto at 12:15:00 SGT. QR online payment on. Lunch Stir Fry setting off.

**Steps:** Scan the table QR, choose the listed items and review the amount. Open HitPay and approve once. Deliver the same signed success event twice. **Expected:** The phone shows payment success. Staff see one paid sale and the kitchen receives each item once.

| Case | Table | Final order | Tender | Expected = paid (SGD) | Staff receipt IDs | Tickets | Result |
|---|---|---|---|---:|---|---|---|
| 001 | C1 | 1 × R3 Kotteri Collagen Ramen (Noodle size: Regular) | hitpay | 16.54 | 1 | X R C | PASS |
| 002 | C2 | 1 × R3 Kotteri Collagen Ramen (Noodle size: Free Upsize, Additional toppings: Spring onion); 1 × Ayataka Green Tea | hitpay | 20.14 | 3 | D X R C | PASS |
| 003 | C3 | 1 × T2 Spicy Tsukemen (Noodle size: Free Upsize, Additional toppings: Boiled seasoned egg); 1 × Genmaicha (Hot) | hitpay | 22.54 | 2 | D X R C | PASS (alternate QR pattern: 1) |
| 004 | C4 | 1 × M1 Mazesoba Dry Noodles (Noodle size: Free Upsize, Additional toppings: Kimchi); 1 × Calpis Soda | hitpay | 20.14 | 4 | D X R C | PASS |
| 005 | C5 | 1 × C1 Deep Fried Chicken (Portion: 2 pcs); 1 × Sprite | hitpay | 9.59 | 6 | F D R C | PASS |
| 006 | C6 | 1 × C1 Deep Fried Chicken (Portion: 4 pcs); 1 × Asahi | hitpay | 22.54 | 5 | F D R C | PASS |
| 007 | C7 | 1 × Rice; 1 × Plum Wine | hitpay | 12.95 | 7 | F D R C | PASS |
| 008 | C8 | 1 × Half Rice; 1 × Premium Beer | hitpay | 16.19 | 8 | F D R C | PASS |
| 009 | C9 | 1 × R3 Kotteri Collagen Ramen (Noodle size: Regular); 1 × Ajitama Egg | hitpay | 18.94 | 9 | X R C | PASS |
| 010 | C10 | 1 × T2 Spicy Tsukemen (Noodle size: Free Upsize, Additional toppings: Boiled seasoned egg); 1 × Ajitama Egg | hitpay | 22.54 | 10 | X R C | PASS |
| 011 | C11 | 1 × R3 Kotteri Collagen Ramen (Noodle size: Free Upsize, Additional toppings: Spring onion); 1 × D3 Cream Croquette; 1 × Genmaicha (Hot) | hitpay | 32.13 | 11 | F D X R C | PASS |
| 012 | C12 | 1 × M1 Mazesoba Dry Noodles (Noodle size: Free Upsize, Additional toppings: Kimchi); 1 × C1 Deep Fried Chicken (Portion: 2 pcs); 1 × Ayataka Green Tea | hitpay | 27.34 | 12 | F D X R C | PASS |
| 013 | C13 | 1 × D3 Cream Croquette; 1 × Ayataka Green Tea | hitpay | 14.39 | 13 | F D R C | PASS |
| 014 | C14 | 1 × C1 Deep Fried Chicken (Portion: 4 pcs); 1 × Rice; 1 × Calpis Soda | hitpay | 19.18 | 14 | F D R C | PASS |
| 015 | C15 | 1 × T2 Spicy Tsukemen (Noodle size: Free Upsize, Additional toppings: Boiled seasoned egg); 1 × Asahi; 1 × Half Rice | hitpay | 31.29 | 15 | F D X R C | PASS |

**Batch reconciliation:** 15 paid orders, S$306.44, 60 acknowledged jobs. Difference: S$0.00.

### 016–030: Change order after HitPay

**Setup:** force lunch at 19:15:00 SGT. QR online payment on. Lunch Stir Fry setting off.

**Steps:** Scan, add the basket plus fries, open HitPay, go back without paying, delete the fries and open a new link. Pay the revised amount. **Expected:** A different link opens, there is no early prep, and the final ticket and paid receipt exclude the fries.

| Case | Table | Final order | Tender | Expected = paid (SGD) | Staff receipt IDs | Tickets | Result |
|---|---|---|---|---:|---|---|---|
| 016 | C1 | 1 × R3 Kotteri Collagen Ramen (Noodle size: Regular) | hitpay | 16.54 | 1 | X R C | PASS |
| 017 | C2 | 1 × R3 Kotteri Collagen Ramen (Noodle size: Free Upsize, Additional toppings: Spring onion); 1 × Ayataka Green Tea | hitpay | 20.14 | 2 | D X R C | PASS |
| 018 | C3 | 1 × T2 Spicy Tsukemen (Noodle size: Free Upsize, Additional toppings: Boiled seasoned egg); 1 × Genmaicha (Hot) | hitpay | 22.54 | 3 | D X R C | PASS |
| 019 | C4 | 1 × M1 Mazesoba Dry Noodles (Noodle size: Free Upsize, Additional toppings: Kimchi); 1 × Calpis Soda | hitpay | 20.14 | 6 | D X R C | PASS |
| 020 | C5 | 1 × C1 Deep Fried Chicken (Portion: 2 pcs); 1 × Sprite | hitpay | 9.59 | 4 | F D R C | PASS |
| 021 | C6 | 1 × C1 Deep Fried Chicken (Portion: 4 pcs); 1 × Asahi | hitpay | 22.54 | 5 | F D R C | PASS |
| 022 | C7 | 1 × Rice; 1 × Plum Wine | hitpay | 12.95 | 8 | F D R C | PASS (alternate QR pattern: 1) |
| 023 | C8 | 1 × Half Rice; 1 × Premium Beer | hitpay | 16.19 | 7 | F D R C | PASS |
| 024 | C9 | 1 × R3 Kotteri Collagen Ramen (Noodle size: Regular); 1 × Ajitama Egg | hitpay | 18.94 | 9 | X R C | PASS (alternate QR pattern: 1) |
| 025 | C10 | 1 × T2 Spicy Tsukemen (Noodle size: Free Upsize, Additional toppings: Boiled seasoned egg); 1 × Ajitama Egg | hitpay | 22.54 | 10 | X R C | PASS |
| 026 | C11 | 1 × R3 Kotteri Collagen Ramen (Noodle size: Free Upsize, Additional toppings: Spring onion); 1 × D3 Cream Croquette; 1 × Genmaicha (Hot) | hitpay | 32.13 | 11 | F D X R C | PASS (alternate QR pattern: 1) |
| 027 | C12 | 1 × M1 Mazesoba Dry Noodles (Noodle size: Free Upsize, Additional toppings: Kimchi); 1 × C1 Deep Fried Chicken (Portion: 2 pcs); 1 × Ayataka Green Tea | hitpay | 27.34 | 12 | F D X R C | PASS |
| 028 | C13 | 1 × D3 Cream Croquette; 1 × Ayataka Green Tea | hitpay | 14.39 | 13 | F D R C | PASS |
| 029 | C14 | 1 × C1 Deep Fried Chicken (Portion: 4 pcs); 1 × Rice; 1 × Calpis Soda | hitpay | 19.18 | 14 | F D R C | PASS |
| 030 | C15 | 1 × T2 Spicy Tsukemen (Noodle size: Free Upsize, Additional toppings: Boiled seasoned egg); 1 × Asahi; 1 × Half Rice | hitpay | 31.29 | 15 | F D X R C | PASS |

**Batch reconciliation:** 15 paid orders, S$306.44, 60 acknowledged jobs. Difference: S$0.00.

### 031–045: Remove a side before paying cash

**Setup:** auto at 12:15:00 SGT. QR online payment off. Lunch Stir Fry setting on.

**Steps:** Scan and order the basket plus fries. Remove the fries, return to the menu, reopen the cart and send to the counter. Staff open the table and collect cash. **Expected:** The revised cart survives navigation. Prep and the unpaid bill reflect only retained items. The staff receipt is paid.

| Case | Table | Final order | Tender | Expected = paid (SGD) | Staff receipt IDs | Tickets | Result |
|---|---|---|---|---:|---|---|---|
| 031 | C1 | 1 × R3 Kotteri Collagen Ramen (Noodle size: Regular) | cash | 16.54 | 1 | X U R C | PASS |
| 032 | C2 | 1 × R3 Kotteri Collagen Ramen (Noodle size: Free Upsize, Additional toppings: Spring onion); 1 × Ayataka Green Tea | cash | 20.14 | 3 | D X U R C | PASS |
| 033 | C3 | 1 × T2 Spicy Tsukemen (Noodle size: Free Upsize, Additional toppings: Boiled seasoned egg); 1 × Genmaicha (Hot) | cash | 22.54 | 2 | D X U R C | PASS |
| 034 | C4 | 1 × M1 Mazesoba Dry Noodles (Noodle size: Free Upsize, Additional toppings: Kimchi); 1 × Calpis Soda | cash | 20.14 | 6 | D X U R C | PASS (alternate QR pattern: 1) |
| 035 | C5 | 1 × C1 Deep Fried Chicken (Portion: 2 pcs); 1 × Sprite | cash | 9.59 | 5 | F D U R C | PASS |
| 036 | C6 | 1 × C1 Deep Fried Chicken (Portion: 4 pcs); 1 × Asahi | cash | 22.54 | 4 | F D U R C | PASS |
| 037 | C7 | 1 × Rice; 1 × Plum Wine | cash | 12.95 | 8 | F D U R C | PASS |
| 038 | C8 | 1 × Half Rice; 1 × Premium Beer | cash | 16.19 | 7 | F D U R C | PASS |
| 039 | C9 | 1 × R3 Kotteri Collagen Ramen (Noodle size: Regular); 1 × Ajitama Egg | cash | 18.94 | 9 | X U R C | PASS |
| 040 | C10 | 1 × T2 Spicy Tsukemen (Noodle size: Free Upsize, Additional toppings: Boiled seasoned egg); 1 × Ajitama Egg | cash | 22.54 | 10 | X U R C | PASS |
| 041 | C11 | 1 × R3 Kotteri Collagen Ramen (Noodle size: Free Upsize, Additional toppings: Spring onion); 1 × D3 Cream Croquette; 1 × Genmaicha (Hot) | cash | 32.13 | 11 | F D X U R C | PASS |
| 042 | C12 | 1 × M1 Mazesoba Dry Noodles (Noodle size: Free Upsize, Additional toppings: Kimchi); 1 × C1 Deep Fried Chicken (Portion: 2 pcs); 1 × Ayataka Green Tea | cash | 27.34 | 12 | F D X U R C | PASS |
| 043 | C13 | 1 × B2 Mapo Tofu; 1 × Half Rice | cash | 16.19 | 15 | F U R C | PASS |
| 044 | C14 | 1 × C1 Deep Fried Chicken (Portion: 4 pcs); 1 × Rice; 1 × Calpis Soda | cash | 19.18 | 14 | F D U R C | PASS |
| 045 | C15 | 1 × T2 Spicy Tsukemen (Noodle size: Free Upsize, Additional toppings: Boiled seasoned egg); 1 × Asahi; 1 × Half Rice | cash | 31.29 | 13 | F D X U R C | PASS |

**Batch reconciliation:** 15 paid orders, S$308.24, 74 acknowledged jobs. Difference: S$0.00.

### 046–060: Recover a lost order reply

**Setup:** force lunch at 19:15:00 SGT. QR online payment off. Lunch Stir Fry setting off.

**Steps:** Scan, select the basket and submit Pay at counter. Cut the response after saving. Wait for recovery, then use the tablet to record terminal payment. **Expected:** The phone recovers the original order ID. One paid receipt and one set of final copies remain.

| Case | Table | Final order | Tender | Expected = paid (SGD) | Staff receipt IDs | Tickets | Result |
|---|---|---|---|---:|---|---|---|
| 046 | C1 | 1 × R3 Kotteri Collagen Ramen (Noodle size: Regular) | terminal | 16.54 | 1 | X U R C | PASS |
| 047 | C2 | 1 × R3 Kotteri Collagen Ramen (Noodle size: Free Upsize, Additional toppings: Spring onion); 1 × Ayataka Green Tea | terminal | 20.14 | 2 | D X U R C | PASS |
| 048 | C3 | 1 × T2 Spicy Tsukemen (Noodle size: Free Upsize, Additional toppings: Boiled seasoned egg); 1 × Genmaicha (Hot) | terminal | 22.54 | 3 | D X U R C | PASS |
| 049 | C4 | 1 × M1 Mazesoba Dry Noodles (Noodle size: Free Upsize, Additional toppings: Kimchi); 1 × Calpis Soda | terminal | 20.14 | 6 | D X U R C | PASS |
| 050 | C5 | 1 × C1 Deep Fried Chicken (Portion: 2 pcs); 1 × Sprite | terminal | 9.59 | 4 | F D U R C | PASS |
| 051 | C6 | 1 × C1 Deep Fried Chicken (Portion: 4 pcs); 1 × Asahi | terminal | 22.54 | 5 | F D U R C | PASS (alternate QR pattern: 1) |
| 052 | C7 | 1 × Rice; 1 × Plum Wine | terminal | 12.95 | 8 | F D U R C | PASS |
| 053 | C8 | 1 × Half Rice; 1 × Premium Beer | terminal | 16.19 | 7 | F D U R C | PASS |
| 054 | C9 | 1 × R3 Kotteri Collagen Ramen (Noodle size: Regular); 1 × Ajitama Egg | terminal | 18.94 | 9 | X U R C | PASS |
| 055 | C10 | 1 × T2 Spicy Tsukemen (Noodle size: Free Upsize, Additional toppings: Boiled seasoned egg); 1 × Ajitama Egg | terminal | 22.54 | 10 | X U R C | PASS |
| 056 | C11 | 1 × R3 Kotteri Collagen Ramen (Noodle size: Free Upsize, Additional toppings: Spring onion); 1 × D3 Cream Croquette; 1 × Genmaicha (Hot) | terminal | 32.13 | 11 | F D X U R C | PASS |
| 057 | C12 | 1 × M1 Mazesoba Dry Noodles (Noodle size: Free Upsize, Additional toppings: Kimchi); 1 × C1 Deep Fried Chicken (Portion: 2 pcs); 1 × Ayataka Green Tea | terminal | 27.34 | 12 | F D X U R C | PASS (alternate QR pattern: 1) |
| 058 | C13 | 1 × D3 Cream Croquette; 1 × Ayataka Green Tea | terminal | 14.39 | 13 | F D U R C | PASS |
| 059 | C14 | 1 × C1 Deep Fried Chicken (Portion: 4 pcs); 1 × Rice; 1 × Calpis Soda | terminal | 19.18 | 14 | F D U R C | PASS |
| 060 | C15 | 1 × T2 Spicy Tsukemen (Noodle size: Free Upsize, Additional toppings: Boiled seasoned egg); 1 × Asahi; 1 × Half Rice | terminal | 31.29 | 15 | F D X U R C | PASS |

**Batch reconciliation:** 15 paid orders, S$306.44, 75 acknowledged jobs. Difference: S$0.00.

### 061–075: Two diners, one checkout

**Setup:** auto at 12:15:00 SGT. QR online payment off. Lunch Stir Fry setting on.

**Steps:** Scan the same QR in two separate phone sessions. Submit the main selection in one and fries in the other. At the tablet, open Bill / Pay, choose Pay together and take one payment. **Expected:** Two paid order records, two unpaid bills and one matching pair of final copies. The combined amount equals the two separately rounded bills.

| Case | Table | Final order | Tender | Expected = paid (SGD) | Staff receipt IDs | Tickets | Result |
|---|---|---|---|---:|---|---|---|
| 061 | C1 | 1 × R3 Kotteri Collagen Ramen (Noodle size: Regular); 1 × D1 French Fries | cash | 22.54 | 1 + 6 | F X U U R C | PASS |
| 062 | C2 | 1 × R3 Kotteri Collagen Ramen (Noodle size: Free Upsize, Additional toppings: Spring onion); 1 × Ayataka Green Tea; 1 × D1 French Fries | terminal | 26.14 | 2 + 5 | D F X U U R C | PASS |
| 063 | C3 | 1 × T2 Spicy Tsukemen (Noodle size: Free Upsize, Additional toppings: Boiled seasoned egg); 1 × Genmaicha (Hot); 1 × D1 French Fries | cash | 28.54 | 3 + 4 | D F X U U R C | PASS (alternate QR pattern: 2) |
| 064 | C4 | 1 × M1 Mazesoba Dry Noodles (Noodle size: Free Upsize, Additional toppings: Kimchi); 1 × Calpis Soda; 1 × D1 French Fries | terminal | 26.14 | 9 + 11 | D F X U U R C | PASS |
| 065 | C5 | 1 × C1 Deep Fried Chicken (Portion: 2 pcs); 1 × Sprite; 1 × D1 French Fries | cash | 15.59 | 7 + 10 | F D F U U R C | PASS |
| 066 | C6 | 1 × C1 Deep Fried Chicken (Portion: 4 pcs); 1 × Asahi; 1 × D1 French Fries | terminal | 28.54 | 8 + 12 | F D F U U R C | PASS |
| 067 | C7 | 1 × Rice; 1 × Plum Wine; 1 × D1 French Fries | cash | 18.95 | 13 + 17 | F D F U U R C | PASS |
| 068 | C8 | 1 × Half Rice; 1 × Premium Beer; 1 × D1 French Fries | terminal | 22.19 | 14 + 16 | F D F U U R C | PASS |
| 069 | C9 | 1 × R3 Kotteri Collagen Ramen (Noodle size: Regular); 1 × Ajitama Egg; 1 × D1 French Fries | cash | 24.94 | 15 + 18 | F X U U R C | PASS (alternate QR pattern: 4) |
| 070 | C10 | 1 × T2 Spicy Tsukemen (Noodle size: Free Upsize, Additional toppings: Boiled seasoned egg); 1 × Ajitama Egg; 1 × D1 French Fries | terminal | 28.54 | 20 + 22 | F X U U R C | PASS |
| 071 | C11 | 1 × R3 Kotteri Collagen Ramen (Noodle size: Free Upsize, Additional toppings: Spring onion); 1 × D3 Cream Croquette; 1 × Genmaicha (Hot); 1 × D1 French Fries | cash | 38.13 | 19 + 23 | F D F X U U R C | PASS |
| 072 | C12 | 1 × M1 Mazesoba Dry Noodles (Noodle size: Free Upsize, Additional toppings: Kimchi); 1 × C1 Deep Fried Chicken (Portion: 2 pcs); 1 × Ayataka Green Tea; 1 × D1 French Fries | terminal | 33.34 | 21 + 24 | F D F X U U R C | PASS |
| 073 | C13 | 1 × B2 Mapo Tofu; 1 × Half Rice; 1 × D1 French Fries | cash | 22.19 | 25 + 28 | F F U U R C | PASS |
| 074 | C14 | 1 × C1 Deep Fried Chicken (Portion: 4 pcs); 1 × Rice; 1 × Calpis Soda; 1 × D1 French Fries | terminal | 25.18 | 26 + 29 | F D F U U R C | PASS |
| 075 | C15 | 1 × T2 Spicy Tsukemen (Noodle size: Free Upsize, Additional toppings: Boiled seasoned egg); 1 × Asahi; 1 × Half Rice; 1 × D1 French Fries | cash | 37.29 | 27 + 30 | F D F X U U R C | PASS |

**Batch reconciliation:** 30 paid orders, S$398.24, 104 acknowledged jobs. Difference: S$0.00.

## Lunch tablet

### 076–090: Tablet cash sale

**Setup:** auto at 12:15:00 SGT. QR online payment on. Lunch Stir Fry setting off.

**Steps:** Select the table on the tablet, choose the basket and modifiers, open Cart, review Pay bill and record cash. **Expected:** The tablet shows cash collected. The staff receipt, cash sale and kitchen items match.

| Case | Table | Final order | Tender | Expected = paid (SGD) | Staff receipt IDs | Tickets | Result |
|---|---|---|---|---:|---|---|---|
| 076 | C1 | 1 × R3 Kotteri Collagen Ramen (Noodle size: Regular) | cash | 16.54 | 1 | X R C | PASS |
| 077 | C2 | 1 × R3 Kotteri Collagen Ramen (Noodle size: Free Upsize, Additional toppings: Spring onion); 1 × Ayataka Green Tea | cash | 20.14 | 2 | D X R C | PASS |
| 078 | C3 | 1 × T2 Spicy Tsukemen (Noodle size: Free Upsize, Additional toppings: Boiled seasoned egg); 1 × Genmaicha (Hot) | cash | 22.54 | 3 | D X R C | PASS |
| 079 | C4 | 1 × M1 Mazesoba Dry Noodles (Noodle size: Free Upsize, Additional toppings: Kimchi); 1 × Calpis Soda | cash | 20.14 | 6 | D X R C | PASS |
| 080 | C5 | 1 × C1 Deep Fried Chicken (Portion: 2 pcs); 1 × Sprite | cash | 9.59 | 5 | F D R C | PASS |
| 081 | C6 | 1 × C1 Deep Fried Chicken (Portion: 4 pcs); 1 × Asahi | cash | 22.54 | 4 | F D R C | PASS |
| 082 | C7 | 1 × Rice; 1 × Plum Wine | cash | 12.95 | 7 | F D R C | PASS |
| 083 | C8 | 1 × Half Rice; 1 × Premium Beer | cash | 16.19 | 8 | F D R C | PASS |
| 084 | C9 | 1 × R3 Kotteri Collagen Ramen (Noodle size: Regular); 1 × Ajitama Egg | cash | 18.94 | 9 | X R C | PASS |
| 085 | C10 | 1 × T2 Spicy Tsukemen (Noodle size: Free Upsize, Additional toppings: Boiled seasoned egg); 1 × Ajitama Egg | cash | 22.54 | 10 | X R C | PASS |
| 086 | C11 | 1 × R3 Kotteri Collagen Ramen (Noodle size: Free Upsize, Additional toppings: Spring onion); 1 × D3 Cream Croquette; 1 × Genmaicha (Hot) | cash | 32.13 | 11 | F D X R C | PASS |
| 087 | C12 | 1 × M1 Mazesoba Dry Noodles (Noodle size: Free Upsize, Additional toppings: Kimchi); 1 × C1 Deep Fried Chicken (Portion: 2 pcs); 1 × Ayataka Green Tea | cash | 27.34 | 12 | F D X R C | PASS |
| 088 | C13 | 1 × D3 Cream Croquette; 1 × Ayataka Green Tea | cash | 14.39 | 13 | F D R C | PASS |
| 089 | C14 | 1 × C1 Deep Fried Chicken (Portion: 4 pcs); 1 × Rice; 1 × Calpis Soda | cash | 19.18 | 14 | F D R C | PASS |
| 090 | C15 | 1 × T2 Spicy Tsukemen (Noodle size: Free Upsize, Additional toppings: Boiled seasoned egg); 1 × Asahi; 1 × Half Rice | cash | 31.29 | 15 | F D X R C | PASS |

**Batch reconciliation:** 15 paid orders, S$306.44, 60 acknowledged jobs. Difference: S$0.00.

### 091–105: Increase a quantity

**Setup:** force lunch at 19:15:00 SGT. QR online payment off. Lunch Stir Fry setting off.

**Steps:** Open the table, key in the basket once, and increase the first item from one to two in Cart. Review and record terminal payment. **Expected:** Both units and their options reach prep and the final price includes both.

| Case | Table | Final order | Tender | Expected = paid (SGD) | Staff receipt IDs | Tickets | Result |
|---|---|---|---|---:|---|---|---|
| 091 | C1 | 2 × R3 Kotteri Collagen Ramen (Noodle size: Regular) | terminal | 33.09 | 1 | X R C | PASS |
| 092 | C2 | 2 × R3 Kotteri Collagen Ramen (Noodle size: Free Upsize, Additional toppings: Spring onion); 1 × Ayataka Green Tea | terminal | 37.88 | 3 | D X R C | PASS |
| 093 | C3 | 2 × T2 Spicy Tsukemen (Noodle size: Free Upsize, Additional toppings: Boiled seasoned egg); 1 × Genmaicha (Hot) | terminal | 42.68 | 2 | D X R C | PASS |
| 094 | C4 | 2 × M1 Mazesoba Dry Noodles (Noodle size: Free Upsize, Additional toppings: Kimchi); 1 × Calpis Soda | terminal | 37.88 | 6 | D X R C | PASS |
| 095 | C5 | 2 × C1 Deep Fried Chicken (Portion: 2 pcs); 1 × Sprite | terminal | 16.79 | 4 | F D R C | PASS |
| 096 | C6 | 2 × C1 Deep Fried Chicken (Portion: 4 pcs); 1 × Asahi | terminal | 35.73 | 5 | F D R C | PASS |
| 097 | C7 | 2 × Rice; 1 × Plum Wine | terminal | 16.54 | 8 | F D R C | PASS |
| 098 | C8 | 2 × Half Rice; 1 × Premium Beer | terminal | 17.99 | 7 | F D R C | PASS |
| 099 | C9 | 2 × R3 Kotteri Collagen Ramen (Noodle size: Regular); 1 × Ajitama Egg | terminal | 35.49 | 9 | X R C | PASS |
| 100 | C10 | 2 × T2 Spicy Tsukemen (Noodle size: Free Upsize, Additional toppings: Boiled seasoned egg); 1 × Ajitama Egg | terminal | 42.68 | 10 | X R C | PASS |
| 101 | C11 | 2 × R3 Kotteri Collagen Ramen (Noodle size: Free Upsize, Additional toppings: Spring onion); 1 × D3 Cream Croquette; 1 × Genmaicha (Hot) | terminal | 49.87 | 11 | F D X R C | PASS |
| 102 | C12 | 2 × M1 Mazesoba Dry Noodles (Noodle size: Free Upsize, Additional toppings: Kimchi); 1 × C1 Deep Fried Chicken (Portion: 2 pcs); 1 × Ayataka Green Tea | terminal | 45.08 | 12 | F D X R C | PASS |
| 103 | C13 | 2 × D3 Cream Croquette; 1 × Ayataka Green Tea | terminal | 26.38 | 13 | F D R C | PASS |
| 104 | C14 | 2 × C1 Deep Fried Chicken (Portion: 4 pcs); 1 × Rice; 1 × Calpis Soda | terminal | 32.37 | 14 | F D R C | PASS |
| 105 | C15 | 2 × T2 Spicy Tsukemen (Noodle size: Free Upsize, Additional toppings: Boiled seasoned egg); 1 × Asahi; 1 × Half Rice | terminal | 51.44 | 15 | F D X R C | PASS |

**Batch reconciliation:** 15 paid orders, S$521.89, 60 acknowledged jobs. Difference: S$0.00.

### 106–120: Add an Open Item

**Setup:** auto at 12:15:00 SGT. QR online payment off. Lunch Stir Fry setting on.

**Steps:** Select the table, add the menu items and enter Chef special for S$15.80 using Open Item. Review the combined tax-inclusive amount and take cash. **Expected:** The custom dish appears on the ramen printer route and staff receive a paid record at the expected total.

| Case | Table | Final order | Tender | Expected = paid (SGD) | Staff receipt IDs | Tickets | Result |
|---|---|---|---|---:|---|---|---|
| 106 | C1 | 1 × R3 Kotteri Collagen Ramen (Noodle size: Regular); 1 × Chef special | cash | 35.49 | 1 | X R C | PASS |
| 107 | C2 | 1 × R3 Kotteri Collagen Ramen (Noodle size: Free Upsize, Additional toppings: Spring onion); 1 × Ayataka Green Tea; 1 × Chef special | cash | 39.08 | 2 | D X R C | PASS |
| 108 | C3 | 1 × T2 Spicy Tsukemen (Noodle size: Free Upsize, Additional toppings: Boiled seasoned egg); 1 × Genmaicha (Hot); 1 × Chef special | cash | 41.48 | 3 | D X R C | PASS |
| 109 | C4 | 1 × M1 Mazesoba Dry Noodles (Noodle size: Free Upsize, Additional toppings: Kimchi); 1 × Calpis Soda; 1 × Chef special | cash | 39.08 | 6 | D X R C | PASS |
| 110 | C5 | 1 × C1 Deep Fried Chicken (Portion: 2 pcs); 1 × Sprite; 1 × Chef special | cash | 28.53 | 5 | F D X R C | PASS |
| 111 | C6 | 1 × C1 Deep Fried Chicken (Portion: 4 pcs); 1 × Asahi; 1 × Chef special | cash | 41.48 | 4 | F D X R C | PASS |
| 112 | C7 | 1 × Rice; 1 × Plum Wine; 1 × Chef special | cash | 31.89 | 8 | F D X R C | PASS |
| 113 | C8 | 1 × Half Rice; 1 × Premium Beer; 1 × Chef special | cash | 35.13 | 7 | F D X R C | PASS |
| 114 | C9 | 1 × R3 Kotteri Collagen Ramen (Noodle size: Regular); 1 × Ajitama Egg; 1 × Chef special | cash | 37.88 | 9 | X R C | PASS |
| 115 | C10 | 1 × T2 Spicy Tsukemen (Noodle size: Free Upsize, Additional toppings: Boiled seasoned egg); 1 × Ajitama Egg; 1 × Chef special | cash | 41.48 | 10 | X R C | PASS |
| 116 | C11 | 1 × R3 Kotteri Collagen Ramen (Noodle size: Free Upsize, Additional toppings: Spring onion); 1 × D3 Cream Croquette; 1 × Genmaicha (Hot); 1 × Chef special | cash | 51.07 | 11 | F D X R C | PASS |
| 117 | C12 | 1 × M1 Mazesoba Dry Noodles (Noodle size: Free Upsize, Additional toppings: Kimchi); 1 × C1 Deep Fried Chicken (Portion: 2 pcs); 1 × Ayataka Green Tea; 1 × Chef special | cash | 46.28 | 12 | F D X R C | PASS |
| 118 | C13 | 1 × B2 Mapo Tofu; 1 × Half Rice; 1 × Chef special | cash | 35.13 | 13 | F X R C | PASS |
| 119 | C14 | 1 × C1 Deep Fried Chicken (Portion: 4 pcs); 1 × Rice; 1 × Calpis Soda; 1 × Chef special | cash | 38.13 | 14 | F D X R C | PASS |
| 120 | C15 | 1 × T2 Spicy Tsukemen (Noodle size: Free Upsize, Additional toppings: Boiled seasoned egg); 1 × Asahi; 1 × Half Rice; 1 × Chef special | cash | 50.24 | 15 | F D X R C | PASS |

**Batch reconciliation:** 15 paid orders, S$592.37, 65 acknowledged jobs. Difference: S$0.00.

### 121–135: Correct a tablet order

**Setup:** auto at 12:15:00 SGT. QR online payment on. Lunch Stir Fry setting off.

**Steps:** Select the table and key in the listed basket plus fries. Remove the fries from Cart before review. Record terminal payment. **Expected:** No unwanted fries on tickets or bill. One paid record for the retained items.

| Case | Table | Final order | Tender | Expected = paid (SGD) | Staff receipt IDs | Tickets | Result |
|---|---|---|---|---:|---|---|---|
| 121 | C1 | 1 × R3 Kotteri Collagen Ramen (Noodle size: Regular) | terminal | 16.54 | 1 | X R C | PASS |
| 122 | C2 | 1 × R3 Kotteri Collagen Ramen (Noodle size: Free Upsize, Additional toppings: Spring onion); 1 × Ayataka Green Tea | terminal | 20.14 | 2 | D X R C | PASS |
| 123 | C3 | 1 × T2 Spicy Tsukemen (Noodle size: Free Upsize, Additional toppings: Boiled seasoned egg); 1 × Genmaicha (Hot) | terminal | 22.54 | 3 | D X R C | PASS |
| 124 | C4 | 1 × M1 Mazesoba Dry Noodles (Noodle size: Free Upsize, Additional toppings: Kimchi); 1 × Calpis Soda | terminal | 20.14 | 6 | D X R C | PASS |
| 125 | C5 | 1 × C1 Deep Fried Chicken (Portion: 2 pcs); 1 × Sprite | terminal | 9.59 | 5 | F D R C | PASS |
| 126 | C6 | 1 × C1 Deep Fried Chicken (Portion: 4 pcs); 1 × Asahi | terminal | 22.54 | 4 | F D R C | PASS |
| 127 | C7 | 1 × Rice; 1 × Plum Wine | terminal | 12.95 | 8 | F D R C | PASS |
| 128 | C8 | 1 × Half Rice; 1 × Premium Beer | terminal | 16.19 | 7 | F D R C | PASS |
| 129 | C9 | 1 × R3 Kotteri Collagen Ramen (Noodle size: Regular); 1 × Ajitama Egg | terminal | 18.94 | 9 | X R C | PASS |
| 130 | C10 | 1 × T2 Spicy Tsukemen (Noodle size: Free Upsize, Additional toppings: Boiled seasoned egg); 1 × Ajitama Egg | terminal | 22.54 | 10 | X R C | PASS |
| 131 | C11 | 1 × R3 Kotteri Collagen Ramen (Noodle size: Free Upsize, Additional toppings: Spring onion); 1 × D3 Cream Croquette; 1 × Genmaicha (Hot) | terminal | 32.13 | 11 | F D X R C | PASS |
| 132 | C12 | 1 × M1 Mazesoba Dry Noodles (Noodle size: Free Upsize, Additional toppings: Kimchi); 1 × C1 Deep Fried Chicken (Portion: 2 pcs); 1 × Ayataka Green Tea | terminal | 27.34 | 12 | F D X R C | PASS |
| 133 | C13 | 1 × D3 Cream Croquette; 1 × Ayataka Green Tea | terminal | 14.39 | 13 | F D R C | PASS |
| 134 | C14 | 1 × C1 Deep Fried Chicken (Portion: 4 pcs); 1 × Rice; 1 × Calpis Soda | terminal | 19.18 | 15 | F D R C | PASS |
| 135 | C15 | 1 × T2 Spicy Tsukemen (Noodle size: Free Upsize, Additional toppings: Boiled seasoned egg); 1 × Asahi; 1 × Half Rice | terminal | 31.29 | 14 | F D X R C | PASS |

**Batch reconciliation:** 15 paid orders, S$306.44, 60 acknowledged jobs. Difference: S$0.00.

### 136–150: Park and resume lunch

**Setup:** force lunch at 19:15:00 SGT. QR online payment off. Lunch Stir Fry setting on.

**Steps:** Enter the basket and a S$15.80 Open Item. Return to the table grid without a browser refresh. Reopen the same table, review the cart and collect payment. **Expected:** The parked items survive in-app navigation. No dinner hold action is available.

| Case | Table | Final order | Tender | Expected = paid (SGD) | Staff receipt IDs | Tickets | Result |
|---|---|---|---|---:|---|---|---|
| 136 | C1 | 1 × R3 Kotteri Collagen Ramen (Noodle size: Regular); 1 × Chef special | cash | 35.49 | 1 | X R C | PASS |
| 137 | C2 | 1 × R3 Kotteri Collagen Ramen (Noodle size: Free Upsize, Additional toppings: Spring onion); 1 × Ayataka Green Tea; 1 × Chef special | terminal | 39.08 | 3 | D X R C | PASS |
| 138 | C3 | 1 × T2 Spicy Tsukemen (Noodle size: Free Upsize, Additional toppings: Boiled seasoned egg); 1 × Genmaicha (Hot); 1 × Chef special | cash | 41.48 | 2 | D X R C | PASS |
| 139 | C4 | 1 × M1 Mazesoba Dry Noodles (Noodle size: Free Upsize, Additional toppings: Kimchi); 1 × Calpis Soda; 1 × Chef special | terminal | 39.08 | 6 | D X R C | PASS |
| 140 | C5 | 1 × C1 Deep Fried Chicken (Portion: 2 pcs); 1 × Sprite; 1 × Chef special | cash | 28.53 | 4 | F D X R C | PASS |
| 141 | C6 | 1 × C1 Deep Fried Chicken (Portion: 4 pcs); 1 × Asahi; 1 × Chef special | terminal | 41.48 | 5 | F D X R C | PASS |
| 142 | C7 | 1 × Rice; 1 × Plum Wine; 1 × Chef special | cash | 31.89 | 8 | F D X R C | PASS |
| 143 | C8 | 1 × Half Rice; 1 × Premium Beer; 1 × Chef special | terminal | 35.13 | 7 | F D X R C | PASS |
| 144 | C9 | 1 × R3 Kotteri Collagen Ramen (Noodle size: Regular); 1 × Ajitama Egg; 1 × Chef special | cash | 37.88 | 9 | X R C | PASS |
| 145 | C10 | 1 × T2 Spicy Tsukemen (Noodle size: Free Upsize, Additional toppings: Boiled seasoned egg); 1 × Ajitama Egg; 1 × Chef special | terminal | 41.48 | 10 | X R C | PASS |
| 146 | C11 | 1 × R3 Kotteri Collagen Ramen (Noodle size: Free Upsize, Additional toppings: Spring onion); 1 × D3 Cream Croquette; 1 × Genmaicha (Hot); 1 × Chef special | cash | 51.07 | 11 | F D X R C | PASS |
| 147 | C12 | 1 × M1 Mazesoba Dry Noodles (Noodle size: Free Upsize, Additional toppings: Kimchi); 1 × C1 Deep Fried Chicken (Portion: 2 pcs); 1 × Ayataka Green Tea; 1 × Chef special | terminal | 46.28 | 12 | F D X R C | PASS |
| 148 | C13 | 1 × B2 Mapo Tofu; 1 × Half Rice; 1 × Chef special | cash | 35.13 | 13 | F X R C | PASS |
| 149 | C14 | 1 × C1 Deep Fried Chicken (Portion: 4 pcs); 1 × Rice; 1 × Calpis Soda; 1 × Chef special | terminal | 38.13 | 14 | F D X R C | PASS |
| 150 | C15 | 1 × T2 Spicy Tsukemen (Noodle size: Free Upsize, Additional toppings: Boiled seasoned egg); 1 × Asahi; 1 × Half Rice; 1 × Chef special | cash | 50.24 | 15 | F D X R C | PASS |

**Batch reconciliation:** 15 paid orders, S$592.37, 65 acknowledged jobs. Difference: S$0.00.

## Dinner QR

### 151–165: Pay online

**Setup:** auto at 19:15:00 SGT. QR online payment on. Lunch Stir Fry setting off (dinner always offers it).

**Steps:** Scan the table QR, choose the listed items and review the amount. Open HitPay and approve once. Deliver the same signed success event twice. **Expected:** The phone shows payment success. Staff see one paid sale and the kitchen receives each item once.

| Case | Table | Final order | Tender | Expected = paid (SGD) | Staff receipt IDs | Tickets | Result |
|---|---|---|---|---:|---|---|---|
| 151 | C1 | 1 × R3 Kotteri Collagen Ramen (Noodle size: Regular) | hitpay | 16.54 | 1 | X R C | PASS |
| 152 | C2 | 1 × R3 Kotteri Collagen Ramen (Noodle size: Large, Additional toppings: Spring onion); 1 × Ayataka Green Tea | hitpay | 22.30 | 2 | D X R C | PASS |
| 153 | C3 | 1 × T2 Spicy Tsukemen (Noodle size: Extra Large, Additional toppings: Boiled seasoned egg); 1 × Genmaicha (Hot) | hitpay | 25.89 | 3 | D X R C | PASS |
| 154 | C4 | 1 × M1 Mazesoba Dry Noodles (Noodle size: Large, Additional toppings: Kimchi); 1 × Calpis Soda | hitpay | 23.50 | 6 | D X R C | PASS |
| 155 | C5 | 1 × C1 Deep Fried Chicken (Portion: 2 pcs); 1 × Sprite | hitpay | 10.55 | 4 | F D R C | PASS |
| 156 | C6 | 1 × C1 Deep Fried Chicken (Portion: 4 pcs); 1 × Asahi | hitpay | 23.98 | 5 | F D R C | PASS |
| 157 | C7 | 1 × Rice; 1 × Plum Wine | hitpay | 16.79 | 7 | F D R C | PASS |
| 158 | C8 | 1 × Half Rice; 1 × Premium Beer | hitpay | 16.19 | 8 | F D R C | PASS |
| 159 | C9 | 1 × R3 Kotteri Collagen Ramen (Noodle size: Regular); 1 × Ajitama Egg | hitpay | 18.94 | 9 | X R C | PASS |
| 160 | C10 | 1 × T2 Spicy Tsukemen (Noodle size: Extra Large, Additional toppings: Boiled seasoned egg); 1 × Ajitama Egg | hitpay | 24.94 | 10 | X R C | PASS |
| 161 | C11 | 1 × R3 Kotteri Collagen Ramen (Noodle size: Large, Additional toppings: Spring onion); 1 × D3 Cream Croquette; 1 × Genmaicha (Hot) | hitpay | 34.29 | 11 | F D X R C | PASS |
| 162 | C12 | 1 × M1 Mazesoba Dry Noodles (Noodle size: Large, Additional toppings: Kimchi); 1 × C1 Deep Fried Chicken (Portion: 2 pcs); 1 × Ayataka Green Tea | hitpay | 29.49 | 12 | F D X R C | PASS |
| 163 | C13 | 1 × B2 Mapo Tofu; 1 × Half Rice | hitpay | 16.19 | 14 | F R C | PASS (alternate QR pattern: 1) |
| 164 | C14 | 1 × Shrimp Fried Rice; 1 × A1 Kimchi | hitpay | 21.34 | 13 | F X R C | PASS |
| 165 | C15 | 1 × M1 Mazesoba Dry Noodles (Noodle size: Large, Additional toppings: Kimchi); 1 × A9 Cold Tofu; 1 × Plum Wine | hitpay | 38.13 | 15 | F D X R C | PASS |

**Batch reconciliation:** 15 paid orders, S$339.06, 59 acknowledged jobs. Difference: S$0.00.

### 166–180: Change order after HitPay

**Setup:** force dinner at 12:15:00 SGT. QR online payment on. Lunch Stir Fry setting off (dinner always offers it).

**Steps:** Scan, add the basket plus fries, open HitPay, go back without paying, delete the fries and open a new link. Pay the revised amount. **Expected:** A different link opens, there is no early prep, and the final ticket and paid receipt exclude the fries.

| Case | Table | Final order | Tender | Expected = paid (SGD) | Staff receipt IDs | Tickets | Result |
|---|---|---|---|---:|---|---|---|
| 166 | C1 | 1 × R3 Kotteri Collagen Ramen (Noodle size: Regular) | hitpay | 16.54 | 1 | X R C | PASS |
| 167 | C2 | 1 × R3 Kotteri Collagen Ramen (Noodle size: Large, Additional toppings: Spring onion); 1 × Ayataka Green Tea | hitpay | 22.30 | 2 | D X R C | PASS |
| 168 | C3 | 1 × T2 Spicy Tsukemen (Noodle size: Extra Large, Additional toppings: Boiled seasoned egg); 1 × Genmaicha (Hot) | hitpay | 25.89 | 3 | D X R C | PASS |
| 169 | C4 | 1 × M1 Mazesoba Dry Noodles (Noodle size: Large, Additional toppings: Kimchi); 1 × Calpis Soda | hitpay | 23.50 | 4 | D X R C | PASS |
| 170 | C5 | 1 × C1 Deep Fried Chicken (Portion: 2 pcs); 1 × Sprite | hitpay | 10.55 | 5 | F D R C | PASS |
| 171 | C6 | 1 × C1 Deep Fried Chicken (Portion: 4 pcs); 1 × Asahi | hitpay | 23.98 | 6 | F D R C | PASS |
| 172 | C7 | 1 × Rice; 1 × Plum Wine | hitpay | 16.79 | 7 | F D R C | PASS |
| 173 | C8 | 1 × Half Rice; 1 × Premium Beer | hitpay | 16.19 | 8 | F D R C | PASS |
| 174 | C9 | 1 × R3 Kotteri Collagen Ramen (Noodle size: Regular); 1 × Ajitama Egg | hitpay | 18.94 | 9 | X R C | PASS |
| 175 | C10 | 1 × T2 Spicy Tsukemen (Noodle size: Extra Large, Additional toppings: Boiled seasoned egg); 1 × Ajitama Egg | hitpay | 24.94 | 10 | X R C | PASS |
| 176 | C11 | 1 × R3 Kotteri Collagen Ramen (Noodle size: Large, Additional toppings: Spring onion); 1 × D3 Cream Croquette; 1 × Genmaicha (Hot) | hitpay | 34.29 | 11 | F D X R C | PASS |
| 177 | C12 | 1 × M1 Mazesoba Dry Noodles (Noodle size: Large, Additional toppings: Kimchi); 1 × C1 Deep Fried Chicken (Portion: 2 pcs); 1 × Ayataka Green Tea | hitpay | 29.49 | 12 | F D X R C | PASS (alternate QR pattern: 1) |
| 178 | C13 | 1 × B2 Mapo Tofu; 1 × Half Rice | hitpay | 16.19 | 14 | F R C | PASS |
| 179 | C14 | 1 × Shrimp Fried Rice; 1 × A1 Kimchi | hitpay | 21.34 | 13 | F X R C | PASS |
| 180 | C15 | 1 × M1 Mazesoba Dry Noodles (Noodle size: Large, Additional toppings: Kimchi); 1 × A9 Cold Tofu; 1 × Plum Wine | hitpay | 38.13 | 15 | F D X R C | PASS |

**Batch reconciliation:** 15 paid orders, S$339.06, 59 acknowledged jobs. Difference: S$0.00.

### 181–195: Remove a side before paying cash

**Setup:** auto at 19:15:00 SGT. QR online payment off. Lunch Stir Fry setting on (dinner always offers it).

**Steps:** Scan and order the basket plus fries. Remove the fries, return to the menu, reopen the cart and send to the counter. Staff open the table and collect cash. **Expected:** The revised cart survives navigation. Prep and the unpaid bill reflect only retained items. The staff receipt is paid.

| Case | Table | Final order | Tender | Expected = paid (SGD) | Staff receipt IDs | Tickets | Result |
|---|---|---|---|---:|---|---|---|
| 181 | C1 | 1 × R3 Kotteri Collagen Ramen (Noodle size: Regular) | cash | 16.54 | 1 | X U R C | PASS |
| 182 | C2 | 1 × R3 Kotteri Collagen Ramen (Noodle size: Large, Additional toppings: Spring onion); 1 × Ayataka Green Tea | cash | 22.30 | 2 | D X U R C | PASS |
| 183 | C3 | 1 × T2 Spicy Tsukemen (Noodle size: Extra Large, Additional toppings: Boiled seasoned egg); 1 × Genmaicha (Hot) | cash | 25.89 | 3 | D X U R C | PASS |
| 184 | C4 | 1 × M1 Mazesoba Dry Noodles (Noodle size: Large, Additional toppings: Kimchi); 1 × Calpis Soda | cash | 23.50 | 6 | D X U R C | PASS |
| 185 | C5 | 1 × C1 Deep Fried Chicken (Portion: 2 pcs); 1 × Sprite | cash | 10.55 | 4 | F D U R C | PASS |
| 186 | C6 | 1 × C1 Deep Fried Chicken (Portion: 4 pcs); 1 × Asahi | cash | 23.98 | 5 | F D U R C | PASS |
| 187 | C7 | 1 × Rice; 1 × Plum Wine | cash | 16.79 | 7 | F D U R C | PASS |
| 188 | C8 | 1 × Half Rice; 1 × Premium Beer | cash | 16.19 | 8 | F D U R C | PASS |
| 189 | C9 | 1 × R3 Kotteri Collagen Ramen (Noodle size: Regular); 1 × Ajitama Egg | cash | 18.94 | 9 | X U R C | PASS |
| 190 | C10 | 1 × T2 Spicy Tsukemen (Noodle size: Extra Large, Additional toppings: Boiled seasoned egg); 1 × Ajitama Egg | cash | 24.94 | 10 | X U R C | PASS |
| 191 | C11 | 1 × R3 Kotteri Collagen Ramen (Noodle size: Large, Additional toppings: Spring onion); 1 × D3 Cream Croquette; 1 × Genmaicha (Hot) | cash | 34.29 | 11 | F D X U R C | PASS |
| 192 | C12 | 1 × M1 Mazesoba Dry Noodles (Noodle size: Large, Additional toppings: Kimchi); 1 × C1 Deep Fried Chicken (Portion: 2 pcs); 1 × Ayataka Green Tea | cash | 29.49 | 12 | F D X U R C | PASS |
| 193 | C13 | 1 × B2 Mapo Tofu; 1 × Half Rice | cash | 16.19 | 14 | F U R C | PASS |
| 194 | C14 | 1 × Shrimp Fried Rice; 1 × A1 Kimchi | cash | 21.34 | 13 | F X U R C | PASS |
| 195 | C15 | 1 × M1 Mazesoba Dry Noodles (Noodle size: Large, Additional toppings: Kimchi); 1 × A9 Cold Tofu; 1 × Plum Wine | cash | 38.13 | 15 | F D X U R C | PASS |

**Batch reconciliation:** 15 paid orders, S$339.06, 74 acknowledged jobs. Difference: S$0.00.

### 196–210: Recover a lost order reply

**Setup:** force dinner at 12:15:00 SGT. QR online payment off. Lunch Stir Fry setting off (dinner always offers it).

**Steps:** Scan, select the basket and submit Pay at counter. Cut the response after saving. Wait for recovery, then use the tablet to record terminal payment. **Expected:** The phone recovers the original order ID. One paid receipt and one set of final copies remain.

| Case | Table | Final order | Tender | Expected = paid (SGD) | Staff receipt IDs | Tickets | Result |
|---|---|---|---|---:|---|---|---|
| 196 | C1 | 1 × R3 Kotteri Collagen Ramen (Noodle size: Regular) | terminal | 16.54 | 1 | X U R C | PASS |
| 197 | C2 | 1 × R3 Kotteri Collagen Ramen (Noodle size: Large, Additional toppings: Spring onion); 1 × Ayataka Green Tea | terminal | 22.30 | 2 | D X U R C | PASS |
| 198 | C3 | 1 × T2 Spicy Tsukemen (Noodle size: Extra Large, Additional toppings: Boiled seasoned egg); 1 × Genmaicha (Hot) | terminal | 25.89 | 3 | D X U R C | PASS |
| 199 | C4 | 1 × M1 Mazesoba Dry Noodles (Noodle size: Large, Additional toppings: Kimchi); 1 × Calpis Soda | terminal | 23.50 | 4 | D X U R C | PASS |
| 200 | C5 | 1 × C1 Deep Fried Chicken (Portion: 2 pcs); 1 × Sprite | terminal | 10.55 | 6 | F D U R C | PASS |
| 201 | C6 | 1 × C1 Deep Fried Chicken (Portion: 4 pcs); 1 × Asahi | terminal | 23.98 | 5 | F D U R C | PASS |
| 202 | C7 | 1 × Rice; 1 × Plum Wine | terminal | 16.79 | 8 | F D U R C | PASS |
| 203 | C8 | 1 × Half Rice; 1 × Premium Beer | terminal | 16.19 | 7 | F D U R C | PASS |
| 204 | C9 | 1 × R3 Kotteri Collagen Ramen (Noodle size: Regular); 1 × Ajitama Egg | terminal | 18.94 | 9 | X U R C | PASS |
| 205 | C10 | 1 × T2 Spicy Tsukemen (Noodle size: Extra Large, Additional toppings: Boiled seasoned egg); 1 × Ajitama Egg | terminal | 24.94 | 10 | X U R C | PASS |
| 206 | C11 | 1 × R3 Kotteri Collagen Ramen (Noodle size: Large, Additional toppings: Spring onion); 1 × D3 Cream Croquette; 1 × Genmaicha (Hot) | terminal | 34.29 | 11 | F D X U R C | PASS |
| 207 | C12 | 1 × M1 Mazesoba Dry Noodles (Noodle size: Large, Additional toppings: Kimchi); 1 × C1 Deep Fried Chicken (Portion: 2 pcs); 1 × Ayataka Green Tea | terminal | 29.49 | 12 | F D X U R C | PASS |
| 208 | C13 | 1 × B2 Mapo Tofu; 1 × Half Rice | terminal | 16.19 | 14 | F U R C | PASS |
| 209 | C14 | 1 × Shrimp Fried Rice; 1 × A1 Kimchi | terminal | 21.34 | 13 | F X U R C | PASS (alternate QR pattern: 1) |
| 210 | C15 | 1 × M1 Mazesoba Dry Noodles (Noodle size: Large, Additional toppings: Kimchi); 1 × A9 Cold Tofu; 1 × Plum Wine | terminal | 38.13 | 15 | F D X U R C | PASS |

**Batch reconciliation:** 15 paid orders, S$339.06, 74 acknowledged jobs. Difference: S$0.00.

### 211–225: Two diners, one checkout

**Setup:** auto at 19:15:00 SGT. QR online payment off. Lunch Stir Fry setting on (dinner always offers it).

**Steps:** Scan the same QR in two separate phone sessions. Submit the main selection in one and fries in the other. At the tablet, open Bill / Pay, choose Pay together and take one payment. **Expected:** Two paid order records, two unpaid bills and one matching pair of final copies. The combined amount equals the two separately rounded bills.

| Case | Table | Final order | Tender | Expected = paid (SGD) | Staff receipt IDs | Tickets | Result |
|---|---|---|---|---:|---|---|---|
| 211 | C1 | 1 × R3 Kotteri Collagen Ramen (Noodle size: Regular); 1 × D1 French Fries | cash | 22.54 | 1 + 4 | F X U U R C | PASS |
| 212 | C2 | 1 × R3 Kotteri Collagen Ramen (Noodle size: Large, Additional toppings: Spring onion); 1 × Ayataka Green Tea; 1 × D1 French Fries | terminal | 28.30 | 3 + 6 | D F X U U R C | PASS |
| 213 | C3 | 1 × T2 Spicy Tsukemen (Noodle size: Extra Large, Additional toppings: Boiled seasoned egg); 1 × Genmaicha (Hot); 1 × D1 French Fries | cash | 31.89 | 2 + 5 | D F X U U R C | PASS |
| 214 | C4 | 1 × M1 Mazesoba Dry Noodles (Noodle size: Large, Additional toppings: Kimchi); 1 × Calpis Soda; 1 × D1 French Fries | terminal | 29.50 | 9 + 12 | D F X U U R C | PASS |
| 215 | C5 | 1 × C1 Deep Fried Chicken (Portion: 2 pcs); 1 × Sprite; 1 × D1 French Fries | cash | 16.55 | 8 + 11 | F D F U U R C | PASS |
| 216 | C6 | 1 × C1 Deep Fried Chicken (Portion: 4 pcs); 1 × Asahi; 1 × D1 French Fries | terminal | 29.98 | 7 + 10 | F D F U U R C | PASS |
| 217 | C7 | 1 × Rice; 1 × Plum Wine; 1 × D1 French Fries | cash | 22.79 | 14 + 16 | F D F U U R C | PASS |
| 218 | C8 | 1 × Half Rice; 1 × Premium Beer; 1 × D1 French Fries | terminal | 22.19 | 13 + 17 | F D F U U R C | PASS |
| 219 | C9 | 1 × R3 Kotteri Collagen Ramen (Noodle size: Regular); 1 × Ajitama Egg; 1 × D1 French Fries | cash | 24.94 | 15 + 18 | F X U U R C | PASS |
| 220 | C10 | 1 × T2 Spicy Tsukemen (Noodle size: Extra Large, Additional toppings: Boiled seasoned egg); 1 × Ajitama Egg; 1 × D1 French Fries | terminal | 30.94 | 20 + 22 | F X U U R C | PASS |
| 221 | C11 | 1 × R3 Kotteri Collagen Ramen (Noodle size: Large, Additional toppings: Spring onion); 1 × D3 Cream Croquette; 1 × Genmaicha (Hot); 1 × D1 French Fries | cash | 40.29 | 19 + 23 | F D F X U U R C | PASS |
| 222 | C12 | 1 × M1 Mazesoba Dry Noodles (Noodle size: Large, Additional toppings: Kimchi); 1 × C1 Deep Fried Chicken (Portion: 2 pcs); 1 × Ayataka Green Tea; 1 × D1 French Fries | terminal | 35.49 | 21 + 24 | F D F X U U R C | PASS |
| 223 | C13 | 1 × B2 Mapo Tofu; 1 × Half Rice; 1 × D1 French Fries | cash | 22.19 | 26 + 29 | F F U U R C | PASS |
| 224 | C14 | 1 × Shrimp Fried Rice; 1 × A1 Kimchi; 1 × D1 French Fries | terminal | 27.34 | 25 + 28 | F F X U U R C | PASS |
| 225 | C15 | 1 × M1 Mazesoba Dry Noodles (Noodle size: Large, Additional toppings: Kimchi); 1 × A9 Cold Tofu; 1 × Plum Wine; 1 × D1 French Fries | cash | 44.13 | 27 + 30 | F D F X U U R C | PASS |

**Batch reconciliation:** 30 paid orders, S$429.06, 104 acknowledged jobs. Difference: S$0.00.

## Dinner tablet

### 226–240: Tablet cash sale

**Setup:** auto at 19:15:00 SGT. QR online payment on. Lunch Stir Fry setting off (dinner always offers it).

**Steps:** Select the table on the tablet, choose the basket and modifiers, open Cart, review Pay bill and record cash. **Expected:** The tablet shows cash collected. The staff receipt, cash sale and kitchen items match.

| Case | Table | Final order | Tender | Expected = paid (SGD) | Staff receipt IDs | Tickets | Result |
|---|---|---|---|---:|---|---|---|
| 226 | C1 | 1 × R3 Kotteri Collagen Ramen (Noodle size: Regular) | cash | 16.54 | 1 | X R C | PASS |
| 227 | C2 | 1 × R3 Kotteri Collagen Ramen (Noodle size: Large, Additional toppings: Spring onion); 1 × Ayataka Green Tea | cash | 22.30 | 2 | D X R C | PASS |
| 228 | C3 | 1 × T2 Spicy Tsukemen (Noodle size: Extra Large, Additional toppings: Boiled seasoned egg); 1 × Genmaicha (Hot) | cash | 25.89 | 3 | D X R C | PASS |
| 229 | C4 | 1 × M1 Mazesoba Dry Noodles (Noodle size: Large, Additional toppings: Kimchi); 1 × Calpis Soda | cash | 23.50 | 6 | D X R C | PASS |
| 230 | C5 | 1 × C1 Deep Fried Chicken (Portion: 2 pcs); 1 × Sprite | cash | 10.55 | 5 | F D R C | PASS |
| 231 | C6 | 1 × C1 Deep Fried Chicken (Portion: 4 pcs); 1 × Asahi | cash | 23.98 | 4 | F D R C | PASS |
| 232 | C7 | 1 × Rice; 1 × Plum Wine | cash | 16.79 | 8 | F D R C | PASS |
| 233 | C8 | 1 × Half Rice; 1 × Premium Beer | cash | 16.19 | 7 | F D R C | PASS |
| 234 | C9 | 1 × R3 Kotteri Collagen Ramen (Noodle size: Regular); 1 × Ajitama Egg | cash | 18.94 | 9 | X R C | PASS |
| 235 | C10 | 1 × T2 Spicy Tsukemen (Noodle size: Extra Large, Additional toppings: Boiled seasoned egg); 1 × Ajitama Egg | cash | 24.94 | 10 | X R C | PASS |
| 236 | C11 | 1 × R3 Kotteri Collagen Ramen (Noodle size: Large, Additional toppings: Spring onion); 1 × D3 Cream Croquette; 1 × Genmaicha (Hot) | cash | 34.29 | 11 | F D X R C | PASS |
| 237 | C12 | 1 × M1 Mazesoba Dry Noodles (Noodle size: Large, Additional toppings: Kimchi); 1 × C1 Deep Fried Chicken (Portion: 2 pcs); 1 × Ayataka Green Tea | cash | 29.49 | 12 | F D X R C | PASS |
| 238 | C13 | 1 × B2 Mapo Tofu; 1 × Half Rice | cash | 16.19 | 13 | F R C | PASS |
| 239 | C14 | 1 × Shrimp Fried Rice; 1 × A1 Kimchi | cash | 21.34 | 14 | F X R C | PASS |
| 240 | C15 | 1 × M1 Mazesoba Dry Noodles (Noodle size: Large, Additional toppings: Kimchi); 1 × A9 Cold Tofu; 1 × Plum Wine | cash | 38.13 | 15 | F D X R C | PASS |

**Batch reconciliation:** 15 paid orders, S$339.06, 59 acknowledged jobs. Difference: S$0.00.

### 241–255: Increase a quantity

**Setup:** force dinner at 12:15:00 SGT. QR online payment off. Lunch Stir Fry setting off (dinner always offers it).

**Steps:** Open the table, key in the basket once, and increase the first item from one to two in Cart. Review and record terminal payment. **Expected:** Both units and their options reach prep and the final price includes both.

| Case | Table | Final order | Tender | Expected = paid (SGD) | Staff receipt IDs | Tickets | Result |
|---|---|---|---|---:|---|---|---|
| 241 | C1 | 2 × R3 Kotteri Collagen Ramen (Noodle size: Regular) | terminal | 33.09 | 1 | X R C | PASS |
| 242 | C2 | 2 × R3 Kotteri Collagen Ramen (Noodle size: Large, Additional toppings: Spring onion); 1 × Ayataka Green Tea | terminal | 41.24 | 2 | D X R C | PASS |
| 243 | C3 | 2 × T2 Spicy Tsukemen (Noodle size: Extra Large, Additional toppings: Boiled seasoned egg); 1 × Genmaicha (Hot) | terminal | 48.43 | 3 | D X R C | PASS |
| 244 | C4 | 2 × M1 Mazesoba Dry Noodles (Noodle size: Large, Additional toppings: Kimchi); 1 × Calpis Soda | terminal | 42.44 | 6 | D X R C | PASS |
| 245 | C5 | 2 × C1 Deep Fried Chicken (Portion: 2 pcs); 1 × Sprite | terminal | 17.74 | 4 | F D R C | PASS |
| 246 | C6 | 2 × C1 Deep Fried Chicken (Portion: 4 pcs); 1 × Asahi | terminal | 37.17 | 5 | F D R C | PASS |
| 247 | C7 | 2 × Rice; 1 × Plum Wine | terminal | 20.38 | 7 | F D R C | PASS |
| 248 | C8 | 2 × Half Rice; 1 × Premium Beer | terminal | 17.99 | 8 | F D R C | PASS |
| 249 | C9 | 2 × R3 Kotteri Collagen Ramen (Noodle size: Regular); 1 × Ajitama Egg | terminal | 35.49 | 9 | X R C | PASS |
| 250 | C10 | 2 × T2 Spicy Tsukemen (Noodle size: Extra Large, Additional toppings: Boiled seasoned egg); 1 × Ajitama Egg | terminal | 47.48 | 10 | X R C | PASS |
| 251 | C11 | 2 × R3 Kotteri Collagen Ramen (Noodle size: Large, Additional toppings: Spring onion); 1 × D3 Cream Croquette; 1 × Genmaicha (Hot) | terminal | 53.23 | 11 | F D X R C | PASS |
| 252 | C12 | 2 × M1 Mazesoba Dry Noodles (Noodle size: Large, Additional toppings: Kimchi); 1 × C1 Deep Fried Chicken (Portion: 2 pcs); 1 × Ayataka Green Tea | terminal | 48.43 | 12 | F D X R C | PASS |
| 253 | C13 | 2 × B2 Mapo Tofu; 1 × Half Rice | terminal | 30.58 | 14 | F R C | PASS |
| 254 | C14 | 2 × Shrimp Fried Rice; 1 × A1 Kimchi | terminal | 37.88 | 13 | F X R C | PASS |
| 255 | C15 | 2 × M1 Mazesoba Dry Noodles (Noodle size: Large, Additional toppings: Kimchi); 1 × A9 Cold Tofu; 1 × Plum Wine | terminal | 57.07 | 15 | F D X R C | PASS |

**Batch reconciliation:** 15 paid orders, S$568.64, 59 acknowledged jobs. Difference: S$0.00.

### 256–270: Add an Open Item

**Setup:** auto at 19:15:00 SGT. QR online payment off. Lunch Stir Fry setting on (dinner always offers it).

**Steps:** Select the table, add the menu items and enter Chef special for S$15.80 using Open Item. Review the combined tax-inclusive amount and take cash. **Expected:** The custom dish appears on the ramen printer route and staff receive a paid record at the expected total.

| Case | Table | Final order | Tender | Expected = paid (SGD) | Staff receipt IDs | Tickets | Result |
|---|---|---|---|---:|---|---|---|
| 256 | C1 | 1 × R3 Kotteri Collagen Ramen (Noodle size: Regular); 1 × Chef special | cash | 35.49 | 1 | X R C | PASS |
| 257 | C2 | 1 × R3 Kotteri Collagen Ramen (Noodle size: Large, Additional toppings: Spring onion); 1 × Ayataka Green Tea; 1 × Chef special | cash | 41.24 | 3 | D X R C | PASS |
| 258 | C3 | 1 × T2 Spicy Tsukemen (Noodle size: Extra Large, Additional toppings: Boiled seasoned egg); 1 × Genmaicha (Hot); 1 × Chef special | cash | 44.84 | 2 | D X R C | PASS |
| 259 | C4 | 1 × M1 Mazesoba Dry Noodles (Noodle size: Large, Additional toppings: Kimchi); 1 × Calpis Soda; 1 × Chef special | cash | 42.44 | 6 | D X R C | PASS |
| 260 | C5 | 1 × C1 Deep Fried Chicken (Portion: 2 pcs); 1 × Sprite; 1 × Chef special | cash | 29.49 | 5 | F D X R C | PASS |
| 261 | C6 | 1 × C1 Deep Fried Chicken (Portion: 4 pcs); 1 × Asahi; 1 × Chef special | cash | 42.92 | 4 | F D X R C | PASS |
| 262 | C7 | 1 × Rice; 1 × Plum Wine; 1 × Chef special | cash | 35.73 | 7 | F D X R C | PASS |
| 263 | C8 | 1 × Half Rice; 1 × Premium Beer; 1 × Chef special | cash | 35.13 | 8 | F D X R C | PASS |
| 264 | C9 | 1 × R3 Kotteri Collagen Ramen (Noodle size: Regular); 1 × Ajitama Egg; 1 × Chef special | cash | 37.88 | 9 | X R C | PASS |
| 265 | C10 | 1 × T2 Spicy Tsukemen (Noodle size: Extra Large, Additional toppings: Boiled seasoned egg); 1 × Ajitama Egg; 1 × Chef special | cash | 43.88 | 10 | X R C | PASS |
| 266 | C11 | 1 × R3 Kotteri Collagen Ramen (Noodle size: Large, Additional toppings: Spring onion); 1 × D3 Cream Croquette; 1 × Genmaicha (Hot); 1 × Chef special | cash | 53.23 | 11 | F D X R C | PASS |
| 267 | C12 | 1 × M1 Mazesoba Dry Noodles (Noodle size: Large, Additional toppings: Kimchi); 1 × C1 Deep Fried Chicken (Portion: 2 pcs); 1 × Ayataka Green Tea; 1 × Chef special | cash | 48.43 | 12 | F D X R C | PASS |
| 268 | C13 | 1 × B2 Mapo Tofu; 1 × Half Rice; 1 × Chef special | cash | 35.13 | 13 | F X R C | PASS |
| 269 | C14 | 1 × Shrimp Fried Rice; 1 × A1 Kimchi; 1 × Chef special | cash | 40.28 | 14 | F X R C | PASS |
| 270 | C15 | 1 × M1 Mazesoba Dry Noodles (Noodle size: Large, Additional toppings: Kimchi); 1 × A9 Cold Tofu; 1 × Plum Wine; 1 × Chef special | cash | 57.07 | 15 | F D X R C | PASS |

**Batch reconciliation:** 15 paid orders, S$623.18, 64 acknowledged jobs. Difference: S$0.00.

### 271–285: Correct a tablet order

**Setup:** auto at 19:15:00 SGT. QR online payment on. Lunch Stir Fry setting off (dinner always offers it).

**Steps:** Select the table and key in the listed basket plus fries. Remove the fries from Cart before review. Record terminal payment. **Expected:** No unwanted fries on tickets or bill. One paid record for the retained items.

| Case | Table | Final order | Tender | Expected = paid (SGD) | Staff receipt IDs | Tickets | Result |
|---|---|---|---|---:|---|---|---|
| 271 | C1 | 1 × R3 Kotteri Collagen Ramen (Noodle size: Regular) | terminal | 16.54 | 1 | X R C | PASS |
| 272 | C2 | 1 × R3 Kotteri Collagen Ramen (Noodle size: Large, Additional toppings: Spring onion); 1 × Ayataka Green Tea | terminal | 22.30 | 2 | D X R C | PASS |
| 273 | C3 | 1 × T2 Spicy Tsukemen (Noodle size: Extra Large, Additional toppings: Boiled seasoned egg); 1 × Genmaicha (Hot) | terminal | 25.89 | 3 | D X R C | PASS |
| 274 | C4 | 1 × M1 Mazesoba Dry Noodles (Noodle size: Large, Additional toppings: Kimchi); 1 × Calpis Soda | terminal | 23.50 | 6 | D X R C | PASS |
| 275 | C5 | 1 × C1 Deep Fried Chicken (Portion: 2 pcs); 1 × Sprite | terminal | 10.55 | 5 | F D R C | PASS |
| 276 | C6 | 1 × C1 Deep Fried Chicken (Portion: 4 pcs); 1 × Asahi | terminal | 23.98 | 4 | F D R C | PASS |
| 277 | C7 | 1 × Rice; 1 × Plum Wine | terminal | 16.79 | 8 | F D R C | PASS |
| 278 | C8 | 1 × Half Rice; 1 × Premium Beer | terminal | 16.19 | 7 | F D R C | PASS |
| 279 | C9 | 1 × R3 Kotteri Collagen Ramen (Noodle size: Regular); 1 × Ajitama Egg | terminal | 18.94 | 9 | X R C | PASS |
| 280 | C10 | 1 × T2 Spicy Tsukemen (Noodle size: Extra Large, Additional toppings: Boiled seasoned egg); 1 × Ajitama Egg | terminal | 24.94 | 10 | X R C | PASS |
| 281 | C11 | 1 × R3 Kotteri Collagen Ramen (Noodle size: Large, Additional toppings: Spring onion); 1 × D3 Cream Croquette; 1 × Genmaicha (Hot) | terminal | 34.29 | 11 | F D X R C | PASS |
| 282 | C12 | 1 × M1 Mazesoba Dry Noodles (Noodle size: Large, Additional toppings: Kimchi); 1 × C1 Deep Fried Chicken (Portion: 2 pcs); 1 × Ayataka Green Tea | terminal | 29.49 | 12 | F D X R C | PASS |
| 283 | C13 | 1 × B2 Mapo Tofu; 1 × Half Rice | terminal | 16.19 | 13 | F R C | PASS |
| 284 | C14 | 1 × Shrimp Fried Rice; 1 × A1 Kimchi | terminal | 21.34 | 14 | F X R C | PASS |
| 285 | C15 | 1 × M1 Mazesoba Dry Noodles (Noodle size: Large, Additional toppings: Kimchi); 1 × A9 Cold Tofu; 1 × Plum Wine | terminal | 38.13 | 15 | F D X R C | PASS |

**Batch reconciliation:** 15 paid orders, S$339.06, 59 acknowledged jobs. Difference: S$0.00.

### 286–300: Hold two dinner rounds

**Setup:** force dinner at 12:15:00 SGT. QR online payment off. Lunch Stir Fry setting on (dinner always offers it).

**Steps:** Enter menu items and hold the first round. Drop the first successful reply. Reopen the table, add a S$15.80 Open Item as the second round, send and review the bill, and pay once. **Expected:** The hold retry produces one bill. Only new items go to prep in round two and one pair of paid copies covers both rounds.

| Case | Table | Final order | Tender | Expected = paid (SGD) | Staff receipt IDs | Tickets | Result |
|---|---|---|---|---:|---|---|---|
| 286 | C1 | 1 × R3 Kotteri Collagen Ramen (Noodle size: Regular); 1 × Chef special | cash | 35.49 | 1 | X X R C | PASS |
| 287 | C2 | 1 × R3 Kotteri Collagen Ramen (Noodle size: Large, Additional toppings: Spring onion); 1 × Ayataka Green Tea; 1 × Chef special | terminal | 41.24 | 2 | D X X R C | PASS |
| 288 | C3 | 1 × T2 Spicy Tsukemen (Noodle size: Extra Large, Additional toppings: Boiled seasoned egg); 1 × Genmaicha (Hot); 1 × Chef special | cash | 44.84 | 3 | D X X R C | PASS |
| 289 | C4 | 1 × M1 Mazesoba Dry Noodles (Noodle size: Large, Additional toppings: Kimchi); 1 × Calpis Soda; 1 × Chef special | terminal | 42.44 | 6 | D X X R C | PASS |
| 290 | C5 | 1 × C1 Deep Fried Chicken (Portion: 2 pcs); 1 × Sprite; 1 × Chef special | cash | 29.49 | 5 | F D X R C | PASS |
| 291 | C6 | 1 × C1 Deep Fried Chicken (Portion: 4 pcs); 1 × Asahi; 1 × Chef special | terminal | 42.92 | 4 | F D X R C | PASS |
| 292 | C7 | 1 × Rice; 1 × Plum Wine; 1 × Chef special | cash | 35.73 | 7 | F D X R C | PASS |
| 293 | C8 | 1 × Half Rice; 1 × Premium Beer; 1 × Chef special | terminal | 35.13 | 8 | F D X R C | PASS |
| 294 | C9 | 1 × R3 Kotteri Collagen Ramen (Noodle size: Regular); 1 × Ajitama Egg; 1 × Chef special | cash | 37.88 | 9 | X X R C | PASS |
| 295 | C10 | 1 × T2 Spicy Tsukemen (Noodle size: Extra Large, Additional toppings: Boiled seasoned egg); 1 × Ajitama Egg; 1 × Chef special | terminal | 43.88 | 10 | X X R C | PASS |
| 296 | C11 | 1 × R3 Kotteri Collagen Ramen (Noodle size: Large, Additional toppings: Spring onion); 1 × D3 Cream Croquette; 1 × Genmaicha (Hot); 1 × Chef special | cash | 53.23 | 11 | F D X X R C | PASS |
| 297 | C12 | 1 × M1 Mazesoba Dry Noodles (Noodle size: Large, Additional toppings: Kimchi); 1 × C1 Deep Fried Chicken (Portion: 2 pcs); 1 × Ayataka Green Tea; 1 × Chef special | terminal | 48.43 | 12 | F D X X R C | PASS |
| 298 | C13 | 1 × B2 Mapo Tofu; 1 × Half Rice; 1 × Chef special | cash | 35.13 | 14 | F X R C | PASS |
| 299 | C14 | 1 × Shrimp Fried Rice; 1 × A1 Kimchi; 1 × Chef special | terminal | 40.28 | 13 | F X X R C | PASS |
| 300 | C15 | 1 × M1 Mazesoba Dry Noodles (Noodle size: Large, Additional toppings: Kimchi); 1 × A9 Cold Tofu; 1 × Plum Wine; 1 × Chef special | cash | 57.07 | 15 | F D X X R C | PASS |

**Batch reconciliation:** 15 paid orders, S$623.18, 74 acknowledged jobs. Difference: S$0.00.
