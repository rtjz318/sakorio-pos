# Sakorio service QA: 300 completed scenarios

Morinaga Ramen Izakaya, 2 January 2027. Application revision `2f0f0195`. All figures are synthetic SGD, not production sales. Order numbers are local to their run.

**Reading a case.** Start with an empty test session at the given table. Use the line items, quantities and modifiers in its row, apply the action above the table, then complete the named payment. The basket is the expected **final** basket, including any second round. Where the action adds an item that is removed, do not add it a second time. The listed SGD amount is both the independently expected due and the verified paid receipt total.

**Cases 001–200.** Open the signed table QR in Chrome, choose the dinner items and modifiers, review the cart, apply the variation, and check the visible total and kitchen confirmation. Both simulated agents lease and render the jobs. Verify no sale before payment. Staff submit one cent too much (reject), then the exact amount (accept), then repeat it (reject). Check both paid copies, no repeat prep and the aggregate sales report. Each wave has ten phones; cases 101–200 pair two sessions per table.

**Cases 201–300.** Use the FastAPI endpoints and disposable PostgreSQL data, with authenticated staff and simulated provider responses. Check the QR menu, sale state, table token, released item quantities by printer, two matching final copies and daily reconciliation. The web and tablet UI checks are separate. No real money or physical printing.

**Ticket key.** X = ramen Xprinter; E = other-food Epson. Each entry is one completed job. Order of entries reflects the simulator, not guaranteed paper order across two devices. For combined checkout, sum the two rounded bills. API scenarios have no browser latency. More details: [machine evidence](0207-sakorio-300-evidence-2027-01-02.json).

## 1. Standard

Review the basket and tap Pay at counter once. **Expected:** One request and one order.

| Case | Table and service | Verified final basket | Tender and SGD | Local order | Completed jobs | Result |
|---|---|---|---|---|---|---|
| 001 | C1 dinner 375px | 1 × R3 Kotteri Collagen Ramen (Noodle size: Regular) | cash 16.54 | 4 | X:food, X:unpaid, X:restaurant, X:customer | PASS · 537 ms |
| 002 | C2 dinner 390px | 1 × T2 Spicy Tsukemen (Noodle size: Large) | terminal 18.94 | 3 | X:food, X:unpaid, X:restaurant, X:customer | PASS · 346 ms |
| 003 | C3 dinner 412px | 1 × C1 Deep Fried Chicken (Portion: 4 pcs) | cash 13.19 | 2 | E:food, X:unpaid, X:restaurant, X:customer | PASS · 391 ms |
| 004 | C4 dinner 430px | 1 × Ayataka Green Tea; 1 × Genmaicha (Hot) | terminal 6.71 | 1 | E:drinks, X:unpaid, X:restaurant, X:customer | PASS · 984 ms |
| 005 | C5 dinner 360px | 1 × C1 Deep Fried Chicken (Portion: 2 pcs); 1 × M1 Mazesoba Dry Noodles (Noodle size: Extra Large) | cash 24.94 | 5 | E:food, X:food, X:unpaid, X:restaurant, X:customer | PASS · 1126 ms |
| 006 | C6 dinner 375px | 1 × Coca-Cola; 1 × R3 Kotteri Collagen Ramen (Noodle size: Large); 1 × Sprite | terminal 24.45 | 6 | E:drinks, X:food, X:unpaid, X:restaurant, X:customer | PASS · 1189 ms |
| 007 | C7 dinner 390px | 1 × C1 Deep Fried Chicken (Portion: 4 pcs); 1 × D3 Cream Croquette; 1 × R3 Kotteri Collagen Ramen (Noodle size: Extra Large) | cash 44.12 | 8 | E:food, X:food, X:unpaid, X:restaurant, X:customer | PASS · 875 ms |
| 008 | C8 dinner 412px | 1 × Ayataka Green Tea; 1 × Genmaicha (Hot); 1 × T2 Spicy Tsukemen (Noodle size: Large) | terminal 25.65 | 7 | E:drinks, X:food, X:unpaid, X:restaurant, X:customer | PASS · 989 ms |
| 009 | C9 dinner 430px | 1 × C1 Deep Fried Chicken (Portion: 2 pcs); 1 × M1 Mazesoba Dry Noodles (Noodle size: Extra Large); 1 × R3 Kotteri Collagen Ramen (Noodle size: Regular); 1 × Sprite | cash 44.84 | 9 | E:food, E:drinks, X:food, X:unpaid, X:restaurant, X:customer | PASS · 356 ms |
| 010 | C10 dinner 360px | 1 × Ayataka Green Tea; 1 × C1 Deep Fried Chicken (Portion: 4 pcs); 1 × Coca-Cola; 1 × M1 Mazesoba Dry Noodles (Noodle size: Extra Large); 1 × R3 Kotteri Collagen Ramen (Noodle size: Extra Large); 1 × T2 Spicy Tsukemen (Noodle size: Large) | terminal 75.53 | 10 | E:food, E:drinks, X:food, X:unpaid, X:restaurant, X:customer | PASS · 264 ms |
| 101 | C1 dinner 375px | 1 × R3 Kotteri Collagen Ramen (Noodle size: Regular · Additional toppings: Boiled seasoned egg, Spring onion) | cash 20.14 | 101 | X:food, X:unpaid, X:restaurant, X:customer | PASS · 269 ms |
| 102 | C1 dinner 390px | 1 × T2 Spicy Tsukemen (Noodle size: Large · Additional toppings: Kimchi) | terminal 21.34 | 103 | X:food, X:unpaid, X:restaurant, X:customer | PASS · 942 ms |
| 103 | C2 dinner 412px | 1 × C1 Deep Fried Chicken (Portion: 2 pcs) | cash 7.19 | 102 | E:food, X:unpaid, X:restaurant, X:customer | PASS · 866 ms · prep recovered |
| 104 | C2 dinner 430px | 1 × Coca-Cola; 1 × Sprite | terminal 6.71 | 104 | E:drinks, X:unpaid, X:restaurant, X:customer | PASS · 934 ms |
| 105 | C3 dinner 360px | 1 × C1 Deep Fried Chicken (Portion: 4 pcs); 1 × M1 Mazesoba Dry Noodles (Noodle size: Extra Large · Additional toppings: Spring onion) | cash 32.13 | 107 | E:food, X:food, X:unpaid, X:restaurant, X:customer | PASS · 877 ms |
| 106 | C3 dinner 375px | 1 × Ayataka Green Tea; 1 × Genmaicha (Hot); 1 × R3 Kotteri Collagen Ramen (Noodle size: Regular) | terminal 23.25 | 105 | X:food, E:drinks, X:unpaid, X:restaurant, X:customer | PASS · 883 ms |
| 107 | C4 dinner 390px | 1 × C1 Deep Fried Chicken (Portion: 2 pcs); 1 × D3 Cream Croquette; 1 × R3 Kotteri Collagen Ramen (Noodle size: Regular · Additional toppings: Boiled seasoned egg, Spring onion) | cash 39.33 | 109 | E:food, X:food, X:unpaid, X:restaurant, X:customer | PASS · 859 ms |
| 108 | C4 dinner 412px | 1 × Coca-Cola; 1 × Sprite; 1 × T2 Spicy Tsukemen (Noodle size: Large · Additional toppings: Kimchi) | terminal 28.05 | 106 | E:drinks, X:food, X:unpaid, X:restaurant, X:customer | PASS · 865 ms |
| 109 | C5 dinner 430px | 1 × C1 Deep Fried Chicken (Portion: 4 pcs); 1 × Coca-Cola; 1 × M1 Mazesoba Dry Noodles (Noodle size: Extra Large · Additional toppings: Spring onion); 1 × R3 Kotteri Collagen Ramen (Noodle size: Regular · Additional toppings: Boiled seasoned egg, Spring onion) | cash 55.63 | 108 | E:food, E:drinks, X:food, X:unpaid, X:restaurant, X:customer | PASS · 905 ms |
| 110 | C5 dinner 360px | 1 × Ayataka Green Tea; 1 × C1 Deep Fried Chicken (Portion: 2 pcs); 1 × Genmaicha (Hot); 1 × M1 Mazesoba Dry Noodles (Noodle size: Extra Large · Additional toppings: Spring onion); 1 × R3 Kotteri Collagen Ramen (Noodle size: Extra Large); 1 × T2 Spicy Tsukemen (Noodle size: Large · Additional toppings: Kimchi) | terminal 73.13 | 110 | E:food, E:drinks, X:food, X:unpaid, X:restaurant, X:customer | PASS · 435 ms |

## 2. Remove extra side

Add fries, then remove them in the cart. **Expected:** Fries absent from the bill and prep.

| Case | Table and service | Verified final basket | Tender and SGD | Local order | Completed jobs | Result |
|---|---|---|---|---|---|---|
| 011 | C11 dinner 390px | 1 × R3 Kotteri Collagen Ramen (Noodle size: Regular) | cash 16.54 | 11 | X:food, X:unpaid, X:restaurant, X:customer | PASS · 346 ms |
| 012 | C12 dinner 412px | 1 × T2 Spicy Tsukemen (Noodle size: Large) | terminal 18.94 | 14 | X:food, X:unpaid, X:restaurant, X:customer | PASS · 348 ms |
| 013 | C13 dinner 430px | 1 × C1 Deep Fried Chicken (Portion: 4 pcs) | cash 13.19 | 13 | E:food, X:unpaid, X:restaurant, X:customer | PASS · 402 ms |
| 014 | C14 dinner 360px | 1 × Ayataka Green Tea; 1 × Genmaicha (Hot) | terminal 6.71 | 12 | E:drinks, X:unpaid, X:restaurant, X:customer | PASS · 364 ms |
| 015 | C15 dinner 375px | 1 × C1 Deep Fried Chicken (Portion: 2 pcs); 1 × M1 Mazesoba Dry Noodles (Noodle size: Extra Large) | cash 24.94 | 15 | E:food, X:food, X:unpaid, X:restaurant, X:customer | PASS · 313 ms |
| 016 | C16 dinner 390px | 1 × Coca-Cola; 1 × R3 Kotteri Collagen Ramen (Noodle size: Large); 1 × Sprite | terminal 24.45 | 16 | E:drinks, X:food, X:unpaid, X:restaurant, X:customer | PASS · 393 ms |
| 017 | C17 dinner 412px | 1 × C1 Deep Fried Chicken (Portion: 4 pcs); 1 × D3 Cream Croquette; 1 × R3 Kotteri Collagen Ramen (Noodle size: Extra Large) | cash 44.12 | 18 | E:food, X:food, X:unpaid, X:restaurant, X:customer | PASS · 848 ms |
| 018 | C18 dinner 430px | 1 × Ayataka Green Tea; 1 × Genmaicha (Hot); 1 × T2 Spicy Tsukemen (Noodle size: Large) | terminal 25.65 | 17 | X:food, E:drinks, X:unpaid, X:restaurant, X:customer | PASS · 926 ms · prep recovered |
| 019 | C19 dinner 360px | 1 × C1 Deep Fried Chicken (Portion: 2 pcs); 1 × M1 Mazesoba Dry Noodles (Noodle size: Extra Large); 1 × R3 Kotteri Collagen Ramen (Noodle size: Regular); 1 × Sprite | cash 44.84 | 19 | E:food, E:drinks, X:food, X:unpaid, X:restaurant, X:customer | PASS · 265 ms |
| 020 | C20 dinner 375px | 1 × Ayataka Green Tea; 1 × C1 Deep Fried Chicken (Portion: 4 pcs); 1 × Coca-Cola; 1 × M1 Mazesoba Dry Noodles (Noodle size: Extra Large); 1 × R3 Kotteri Collagen Ramen (Noodle size: Extra Large); 1 × T2 Spicy Tsukemen (Noodle size: Large) | terminal 75.53 | 20 | E:food, E:drinks, X:food, X:unpaid, X:restaurant, X:customer | PASS · 273 ms |
| 111 | C6 dinner 390px | 1 × R3 Kotteri Collagen Ramen (Noodle size: Regular · Additional toppings: Boiled seasoned egg, Spring onion) | cash 20.14 | 111 | X:food, X:unpaid, X:restaurant, X:customer | PASS · 273 ms |
| 112 | C6 dinner 412px | 1 × T2 Spicy Tsukemen (Noodle size: Large · Additional toppings: Kimchi) | terminal 21.34 | 114 | X:food, X:unpaid, X:restaurant, X:customer | PASS · 764 ms |
| 113 | C7 dinner 430px | 1 × C1 Deep Fried Chicken (Portion: 2 pcs) | cash 7.19 | 113 | E:food, X:unpaid, X:restaurant, X:customer | PASS · 585 ms |
| 114 | C7 dinner 360px | 1 × Coca-Cola; 1 × Sprite | terminal 6.71 | 112 | E:drinks, X:unpaid, X:restaurant, X:customer | PASS · 627 ms |
| 115 | C8 dinner 375px | 1 × C1 Deep Fried Chicken (Portion: 4 pcs); 1 × M1 Mazesoba Dry Noodles (Noodle size: Extra Large · Additional toppings: Spring onion) | cash 32.13 | 117 | E:food, X:food, X:unpaid, X:restaurant, X:customer | PASS · 681 ms |
| 116 | C8 dinner 390px | 1 × Ayataka Green Tea; 1 × Genmaicha (Hot); 1 × R3 Kotteri Collagen Ramen (Noodle size: Regular) | terminal 23.25 | 115 | E:drinks, X:food, X:unpaid, X:restaurant, X:customer | PASS · 681 ms |
| 117 | C9 dinner 412px | 1 × C1 Deep Fried Chicken (Portion: 2 pcs); 1 × D3 Cream Croquette; 1 × R3 Kotteri Collagen Ramen (Noodle size: Regular · Additional toppings: Boiled seasoned egg, Spring onion) | cash 39.33 | 118 | E:food, X:food, X:unpaid, X:restaurant, X:customer | PASS · 482 ms |
| 118 | C9 dinner 430px | 1 × Coca-Cola; 1 × Sprite; 1 × T2 Spicy Tsukemen (Noodle size: Large · Additional toppings: Kimchi) | terminal 28.05 | 116 | E:drinks, X:food, X:unpaid, X:restaurant, X:customer | PASS · 699 ms |
| 119 | C10 dinner 360px | 1 × C1 Deep Fried Chicken (Portion: 4 pcs); 1 × Coca-Cola; 1 × M1 Mazesoba Dry Noodles (Noodle size: Extra Large · Additional toppings: Spring onion); 1 × R3 Kotteri Collagen Ramen (Noodle size: Regular · Additional toppings: Boiled seasoned egg, Spring onion) | cash 55.63 | 119 | E:food, X:food, E:drinks, X:unpaid, X:restaurant, X:customer | PASS · 274 ms · prep recovered |
| 120 | C10 dinner 375px | 1 × Ayataka Green Tea; 1 × C1 Deep Fried Chicken (Portion: 2 pcs); 1 × Genmaicha (Hot); 1 × M1 Mazesoba Dry Noodles (Noodle size: Extra Large · Additional toppings: Spring onion); 1 × R3 Kotteri Collagen Ramen (Noodle size: Extra Large); 1 × T2 Spicy Tsukemen (Noodle size: Large · Additional toppings: Kimchi) | terminal 73.13 | 120 | E:food, E:drinks, X:food, X:unpaid, X:restaurant, X:customer | PASS · 360 ms |

## 3. Add quantity

Increase the first line from one to two. **Expected:** Both portions included in tax, prep and final total.

| Case | Table and service | Verified final basket | Tender and SGD | Local order | Completed jobs | Result |
|---|---|---|---|---|---|---|
| 021 | C1 dinner 412px | 2 × R3 Kotteri Collagen Ramen (Noodle size: Regular) | cash 33.09 | 22 | X:food, X:unpaid, X:restaurant, X:customer | PASS · 497 ms |
| 022 | C2 dinner 430px | 2 × T2 Spicy Tsukemen (Noodle size: Large) | terminal 37.88 | 21 | X:food, X:unpaid, X:restaurant, X:customer | PASS · 329 ms |
| 023 | C3 dinner 360px | 2 × C1 Deep Fried Chicken (Portion: 4 pcs) | cash 26.38 | 23 | E:food, X:unpaid, X:restaurant, X:customer | PASS · 904 ms |
| 024 | C4 dinner 375px | 2 × Ayataka Green Tea; 1 × Genmaicha (Hot) | terminal 10.07 | 24 | E:drinks, X:unpaid, X:restaurant, X:customer | PASS · 883 ms |
| 025 | C5 dinner 390px | 1 × C1 Deep Fried Chicken (Portion: 2 pcs); 2 × M1 Mazesoba Dry Noodles (Noodle size: Extra Large) | cash 42.68 | 26 | X:food, E:food, X:unpaid, X:restaurant, X:customer | PASS · 959 ms |
| 026 | C6 dinner 412px | 1 × Coca-Cola; 2 × R3 Kotteri Collagen Ramen (Noodle size: Large); 1 × Sprite | terminal 42.20 | 25 | X:food, E:drinks, X:unpaid, X:restaurant, X:customer | PASS · 902 ms |
| 027 | C7 dinner 430px | 1 × C1 Deep Fried Chicken (Portion: 4 pcs); 1 × D3 Cream Croquette; 2 × R3 Kotteri Collagen Ramen (Noodle size: Extra Large) | cash 63.06 | 28 | E:food, X:food, X:unpaid, X:restaurant, X:customer | PASS · 875 ms |
| 028 | C8 dinner 360px | 1 × Ayataka Green Tea; 1 × Genmaicha (Hot); 2 × T2 Spicy Tsukemen (Noodle size: Large) | terminal 44.59 | 27 | E:drinks, X:food, X:unpaid, X:restaurant, X:customer | PASS · 881 ms |
| 029 | C9 dinner 375px | 1 × C1 Deep Fried Chicken (Portion: 2 pcs); 2 × M1 Mazesoba Dry Noodles (Noodle size: Extra Large); 1 × R3 Kotteri Collagen Ramen (Noodle size: Regular); 1 × Sprite | cash 62.58 | 29 | E:food, X:food, E:drinks, X:unpaid, X:restaurant, X:customer | PASS · 902 ms |
| 030 | C10 dinner 390px | 1 × Ayataka Green Tea; 1 × C1 Deep Fried Chicken (Portion: 4 pcs); 1 × Coca-Cola; 1 × M1 Mazesoba Dry Noodles (Noodle size: Extra Large); 2 × R3 Kotteri Collagen Ramen (Noodle size: Extra Large); 1 × T2 Spicy Tsukemen (Noodle size: Large) | terminal 94.47 | 30 | E:food, E:drinks, X:food, X:unpaid, X:restaurant, X:customer | PASS · 360 ms |
| 121 | C11 dinner 412px | 2 × R3 Kotteri Collagen Ramen (Noodle size: Regular · Additional toppings: Boiled seasoned egg, Spring onion) | cash 40.28 | 125 | X:food, X:unpaid, X:restaurant, X:customer | PASS · 888 ms |
| 122 | C11 dinner 430px | 2 × T2 Spicy Tsukemen (Noodle size: Large · Additional toppings: Kimchi) | terminal 42.68 | 122 | X:food, X:unpaid, X:restaurant, X:customer | PASS · 451 ms |
| 123 | C12 dinner 360px | 2 × C1 Deep Fried Chicken (Portion: 2 pcs) | cash 14.39 | 121 | E:food, X:unpaid, X:restaurant, X:customer | PASS · 440 ms |
| 124 | C12 dinner 375px | 1 × Coca-Cola; 2 × Sprite | terminal 10.07 | 124 | E:drinks, X:unpaid, X:restaurant, X:customer | PASS · 874 ms |
| 125 | C13 dinner 390px | 1 × C1 Deep Fried Chicken (Portion: 4 pcs); 2 × M1 Mazesoba Dry Noodles (Noodle size: Extra Large · Additional toppings: Spring onion) | cash 51.07 | 127 | E:food, X:food, X:unpaid, X:restaurant, X:customer | PASS · 887 ms |
| 126 | C13 dinner 412px | 1 × Ayataka Green Tea; 1 × Genmaicha (Hot); 2 × R3 Kotteri Collagen Ramen (Noodle size: Regular) | terminal 39.80 | 123 | E:drinks, X:food, X:unpaid, X:restaurant, X:customer | PASS · 875 ms |
| 127 | C14 dinner 430px | 1 × C1 Deep Fried Chicken (Portion: 2 pcs); 1 × D3 Cream Croquette; 2 × R3 Kotteri Collagen Ramen (Noodle size: Regular · Additional toppings: Boiled seasoned egg, Spring onion) | cash 59.47 | 128 | E:food, X:food, X:unpaid, X:restaurant, X:customer | PASS · 858 ms |
| 128 | C14 dinner 360px | 1 × Coca-Cola; 1 × Sprite; 2 × T2 Spicy Tsukemen (Noodle size: Large · Additional toppings: Kimchi) | terminal 49.39 | 126 | E:drinks, X:food, X:unpaid, X:restaurant, X:customer | PASS · 861 ms |
| 129 | C15 dinner 375px | 1 × C1 Deep Fried Chicken (Portion: 4 pcs); 1 × Coca-Cola; 2 × M1 Mazesoba Dry Noodles (Noodle size: Extra Large · Additional toppings: Spring onion); 1 × R3 Kotteri Collagen Ramen (Noodle size: Regular · Additional toppings: Boiled seasoned egg, Spring onion) | cash 74.57 | 129 | E:food, E:drinks, X:food, X:unpaid, X:restaurant, X:customer | PASS · 400 ms |
| 130 | C15 dinner 390px | 1 × Ayataka Green Tea; 1 × C1 Deep Fried Chicken (Portion: 2 pcs); 1 × Genmaicha (Hot); 1 × M1 Mazesoba Dry Noodles (Noodle size: Extra Large · Additional toppings: Spring onion); 2 × R3 Kotteri Collagen Ramen (Noodle size: Extra Large); 1 × T2 Spicy Tsukemen (Noodle size: Large · Additional toppings: Kimchi) | terminal 92.07 | 130 | E:food, E:drinks, X:food, X:unpaid, X:restaurant, X:customer | PASS · 394 ms |

## 4. Reduce quantity

Increase the first line to two, then reduce to one. **Expected:** One portion billed and routed.

| Case | Table and service | Verified final basket | Tender and SGD | Local order | Completed jobs | Result |
|---|---|---|---|---|---|---|
| 031 | C11 dinner 430px | 1 × R3 Kotteri Collagen Ramen (Noodle size: Regular) | cash 16.54 | 33 | X:food, X:unpaid, X:restaurant, X:customer | PASS · 432 ms |
| 032 | C12 dinner 360px | 1 × T2 Spicy Tsukemen (Noodle size: Large) | terminal 18.94 | 31 | X:food, X:unpaid, X:restaurant, X:customer | PASS · 285 ms |
| 033 | C13 dinner 375px | 1 × C1 Deep Fried Chicken (Portion: 4 pcs) | cash 13.19 | 35 | E:food, X:unpaid, X:restaurant, X:customer | PASS · 870 ms |
| 034 | C14 dinner 390px | 1 × Ayataka Green Tea; 1 × Genmaicha (Hot) | terminal 6.71 | 32 | E:drinks, X:unpaid, X:restaurant, X:customer | PASS · 873 ms |
| 035 | C15 dinner 412px | 1 × C1 Deep Fried Chicken (Portion: 2 pcs); 1 × M1 Mazesoba Dry Noodles (Noodle size: Extra Large) | cash 24.94 | 37 | E:food, X:food, X:unpaid, X:restaurant, X:customer | PASS · 898 ms |
| 036 | C16 dinner 430px | 1 × Coca-Cola; 1 × R3 Kotteri Collagen Ramen (Noodle size: Large); 1 × Sprite | terminal 24.45 | 34 | E:drinks, X:food, X:unpaid, X:restaurant, X:customer | PASS · 872 ms · prep recovered |
| 037 | C17 dinner 360px | 1 × C1 Deep Fried Chicken (Portion: 4 pcs); 1 × D3 Cream Croquette; 1 × R3 Kotteri Collagen Ramen (Noodle size: Extra Large) | cash 44.12 | 38 | E:food, X:food, X:unpaid, X:restaurant, X:customer | PASS · 880 ms |
| 038 | C18 dinner 375px | 1 × Ayataka Green Tea; 1 × Genmaicha (Hot); 1 × T2 Spicy Tsukemen (Noodle size: Large) | terminal 25.65 | 36 | E:drinks, X:food, X:unpaid, X:restaurant, X:customer | PASS · 884 ms |
| 039 | C19 dinner 390px | 1 × C1 Deep Fried Chicken (Portion: 2 pcs); 1 × M1 Mazesoba Dry Noodles (Noodle size: Extra Large); 1 × R3 Kotteri Collagen Ramen (Noodle size: Regular); 1 × Sprite | cash 44.84 | 39 | E:food, E:drinks, X:food, X:unpaid, X:restaurant, X:customer | PASS · 854 ms |
| 040 | C20 dinner 412px | 1 × Ayataka Green Tea; 1 × C1 Deep Fried Chicken (Portion: 4 pcs); 1 × Coca-Cola; 1 × M1 Mazesoba Dry Noodles (Noodle size: Extra Large); 1 × R3 Kotteri Collagen Ramen (Noodle size: Extra Large); 1 × T2 Spicy Tsukemen (Noodle size: Large) | terminal 75.53 | 40 | E:food, E:drinks, X:food, X:unpaid, X:restaurant, X:customer | PASS · 407 ms |
| 131 | C16 dinner 430px | 1 × R3 Kotteri Collagen Ramen (Noodle size: Regular · Additional toppings: Boiled seasoned egg, Spring onion) | cash 20.14 | 132 | X:food, X:unpaid, X:restaurant, X:customer | PASS · 297 ms |
| 132 | C16 dinner 360px | 1 × T2 Spicy Tsukemen (Noodle size: Large · Additional toppings: Kimchi) | terminal 21.34 | 135 | X:food, X:unpaid, X:restaurant, X:customer | PASS · 1061 ms |
| 133 | C17 dinner 375px | 1 × C1 Deep Fried Chicken (Portion: 2 pcs) | cash 7.19 | 134 | E:food, X:unpaid, X:restaurant, X:customer | PASS · 1066 ms |
| 134 | C17 dinner 390px | 1 × Coca-Cola; 1 × Sprite | terminal 6.71 | 131 | E:drinks, X:unpaid, X:restaurant, X:customer | PASS · 296 ms |
| 135 | C18 dinner 412px | 1 × C1 Deep Fried Chicken (Portion: 4 pcs); 1 × M1 Mazesoba Dry Noodles (Noodle size: Extra Large · Additional toppings: Spring onion) | cash 32.13 | 136 | E:food, X:food, X:unpaid, X:restaurant, X:customer | PASS · 1048 ms · prep recovered |
| 136 | C18 dinner 430px | 1 × Ayataka Green Tea; 1 × Genmaicha (Hot); 1 × R3 Kotteri Collagen Ramen (Noodle size: Regular) | terminal 23.25 | 133 | E:drinks, X:food, X:unpaid, X:restaurant, X:customer | PASS · 1034 ms |
| 137 | C19 dinner 360px | 1 × C1 Deep Fried Chicken (Portion: 2 pcs); 1 × D3 Cream Croquette; 1 × R3 Kotteri Collagen Ramen (Noodle size: Regular · Additional toppings: Boiled seasoned egg, Spring onion) | cash 39.33 | 138 | E:food, X:food, X:unpaid, X:restaurant, X:customer | PASS · 596 ms |
| 138 | C19 dinner 375px | 1 × Coca-Cola; 1 × Sprite; 1 × T2 Spicy Tsukemen (Noodle size: Large · Additional toppings: Kimchi) | terminal 28.05 | 137 | E:drinks, X:food, X:unpaid, X:restaurant, X:customer | PASS · 1143 ms |
| 139 | C20 dinner 390px | 1 × C1 Deep Fried Chicken (Portion: 4 pcs); 1 × Coca-Cola; 1 × M1 Mazesoba Dry Noodles (Noodle size: Extra Large · Additional toppings: Spring onion); 1 × R3 Kotteri Collagen Ramen (Noodle size: Regular · Additional toppings: Boiled seasoned egg, Spring onion) | cash 55.63 | 139 | E:food, E:drinks, X:food, X:unpaid, X:restaurant, X:customer | PASS · 363 ms |
| 140 | C20 dinner 412px | 1 × Ayataka Green Tea; 1 × C1 Deep Fried Chicken (Portion: 2 pcs); 1 × Genmaicha (Hot); 1 × M1 Mazesoba Dry Noodles (Noodle size: Extra Large · Additional toppings: Spring onion); 1 × R3 Kotteri Collagen Ramen (Noodle size: Extra Large); 1 × T2 Spicy Tsukemen (Noodle size: Large · Additional toppings: Kimchi) | terminal 73.13 | 140 | E:food, E:drinks, X:food, X:unpaid, X:restaurant, X:customer | PASS · 871 ms |

## 5. Return to menu

Leave review, return to the menu and reopen the cart. **Expected:** Selections and amount survive navigation.

| Case | Table and service | Verified final basket | Tender and SGD | Local order | Completed jobs | Result |
|---|---|---|---|---|---|---|
| 041 | C1 dinner 360px | 1 × R3 Kotteri Collagen Ramen (Noodle size: Regular) | cash 16.54 | 41 | X:food, X:unpaid, X:restaurant, X:customer | PASS · 908 ms |
| 042 | C2 dinner 375px | 1 × T2 Spicy Tsukemen (Noodle size: Large) | terminal 18.94 | 42 | X:food, X:unpaid, X:restaurant, X:customer | PASS · 396 ms |
| 043 | C3 dinner 390px | 1 × C1 Deep Fried Chicken (Portion: 4 pcs) | cash 13.19 | 44 | E:food, X:unpaid, X:restaurant, X:customer | PASS · 952 ms |
| 044 | C4 dinner 412px | 1 × Ayataka Green Tea; 1 × Genmaicha (Hot) | terminal 6.71 | 43 | E:drinks, X:unpaid, X:restaurant, X:customer | PASS · 978 ms |
| 045 | C5 dinner 430px | 1 × C1 Deep Fried Chicken (Portion: 2 pcs); 1 × M1 Mazesoba Dry Noodles (Noodle size: Extra Large) | cash 24.94 | 46 | E:food, X:food, X:unpaid, X:restaurant, X:customer | PASS · 959 ms |
| 046 | C6 dinner 360px | 1 × Coca-Cola; 1 × R3 Kotteri Collagen Ramen (Noodle size: Large); 1 × Sprite | terminal 24.45 | 45 | E:drinks, X:food, X:unpaid, X:restaurant, X:customer | PASS · 874 ms |
| 047 | C7 dinner 375px | 1 × C1 Deep Fried Chicken (Portion: 4 pcs); 1 × D3 Cream Croquette; 1 × R3 Kotteri Collagen Ramen (Noodle size: Extra Large) | cash 44.12 | 47 | E:food, X:food, X:unpaid, X:restaurant, X:customer | PASS · 918 ms |
| 048 | C8 dinner 390px | 1 × Ayataka Green Tea; 1 × Genmaicha (Hot); 1 × T2 Spicy Tsukemen (Noodle size: Large) | terminal 25.65 | 48 | E:drinks, X:food, X:unpaid, X:restaurant, X:customer | PASS · 949 ms |
| 049 | C9 dinner 412px | 1 × C1 Deep Fried Chicken (Portion: 2 pcs); 1 × M1 Mazesoba Dry Noodles (Noodle size: Extra Large); 1 × R3 Kotteri Collagen Ramen (Noodle size: Regular); 1 × Sprite | cash 44.84 | 49 | E:food, E:drinks, X:food, X:unpaid, X:restaurant, X:customer | PASS · 410 ms |
| 050 | C10 dinner 430px | 1 × Ayataka Green Tea; 1 × C1 Deep Fried Chicken (Portion: 4 pcs); 1 × Coca-Cola; 1 × M1 Mazesoba Dry Noodles (Noodle size: Extra Large); 1 × R3 Kotteri Collagen Ramen (Noodle size: Extra Large); 1 × T2 Spicy Tsukemen (Noodle size: Large) | terminal 75.53 | 50 | E:food, E:drinks, X:food, X:unpaid, X:restaurant, X:customer | PASS · 405 ms |
| 141 | C1 dinner 360px | 1 × R3 Kotteri Collagen Ramen (Noodle size: Regular · Additional toppings: Boiled seasoned egg, Spring onion) | cash 20.14 | 141 | X:food, X:unpaid, X:restaurant, X:customer | PASS · 301 ms |
| 142 | C1 dinner 375px | 1 × T2 Spicy Tsukemen (Noodle size: Large · Additional toppings: Kimchi) | terminal 21.34 | 143 | X:food, X:unpaid, X:restaurant, X:customer | PASS · 351 ms |
| 143 | C2 dinner 390px | 1 × C1 Deep Fried Chicken (Portion: 2 pcs) | cash 7.19 | 144 | E:food, X:unpaid, X:restaurant, X:customer | PASS · 892 ms |
| 144 | C2 dinner 412px | 1 × Coca-Cola; 1 × Sprite | terminal 6.71 | 142 | E:drinks, X:unpaid, X:restaurant, X:customer | PASS · 282 ms |
| 145 | C3 dinner 430px | 1 × C1 Deep Fried Chicken (Portion: 4 pcs); 1 × M1 Mazesoba Dry Noodles (Noodle size: Extra Large · Additional toppings: Spring onion) | cash 32.13 | 146 | E:food, X:food, X:unpaid, X:restaurant, X:customer | PASS · 885 ms |
| 146 | C3 dinner 360px | 1 × Ayataka Green Tea; 1 × Genmaicha (Hot); 1 × R3 Kotteri Collagen Ramen (Noodle size: Regular) | terminal 23.25 | 145 | E:drinks, X:food, X:unpaid, X:restaurant, X:customer | PASS · 894 ms |
| 147 | C4 dinner 375px | 1 × C1 Deep Fried Chicken (Portion: 2 pcs); 1 × D3 Cream Croquette; 1 × R3 Kotteri Collagen Ramen (Noodle size: Regular · Additional toppings: Boiled seasoned egg, Spring onion) | cash 39.33 | 147 | E:food, X:food, X:unpaid, X:restaurant, X:customer | PASS · 841 ms |
| 148 | C4 dinner 390px | 1 × Coca-Cola; 1 × Sprite; 1 × T2 Spicy Tsukemen (Noodle size: Large · Additional toppings: Kimchi) | terminal 28.05 | 149 | E:drinks, X:food, X:unpaid, X:restaurant, X:customer | PASS · 835 ms |
| 149 | C5 dinner 412px | 1 × C1 Deep Fried Chicken (Portion: 4 pcs); 1 × Coca-Cola; 1 × M1 Mazesoba Dry Noodles (Noodle size: Extra Large · Additional toppings: Spring onion); 1 × R3 Kotteri Collagen Ramen (Noodle size: Regular · Additional toppings: Boiled seasoned egg, Spring onion) | cash 55.63 | 148 | E:food, E:drinks, X:food, X:unpaid, X:restaurant, X:customer | PASS · 908 ms |
| 150 | C5 dinner 430px | 1 × Ayataka Green Tea; 1 × C1 Deep Fried Chicken (Portion: 2 pcs); 1 × Genmaicha (Hot); 1 × M1 Mazesoba Dry Noodles (Noodle size: Extra Large · Additional toppings: Spring onion); 1 × R3 Kotteri Collagen Ramen (Noodle size: Extra Large); 1 × T2 Spicy Tsukemen (Noodle size: Large · Additional toppings: Kimchi) | terminal 73.13 | 150 | E:food, E:drinks, X:food, X:unpaid, X:restaurant, X:customer | PASS · 377 ms |

## 6. Double tap

Fire the checkout control twice without a pause. **Expected:** Only one order POST and one set of jobs.

| Case | Table and service | Verified final basket | Tender and SGD | Local order | Completed jobs | Result |
|---|---|---|---|---|---|---|
| 051 | C11 dinner 375px | 1 × R3 Kotteri Collagen Ramen (Noodle size: Regular) | cash 16.54 | 51 | X:food, X:unpaid, X:restaurant, X:customer | PASS · 307 ms · prep recovered |
| 052 | C12 dinner 390px | 1 × T2 Spicy Tsukemen (Noodle size: Large) | terminal 18.94 | 53 | X:food, X:unpaid, X:restaurant, X:customer | PASS · 375 ms |
| 053 | C13 dinner 412px | 1 × C1 Deep Fried Chicken (Portion: 4 pcs) | cash 13.19 | 55 | E:food, X:unpaid, X:restaurant, X:customer | PASS · 874 ms |
| 054 | C14 dinner 430px | 1 × Ayataka Green Tea; 1 × Genmaicha (Hot) | terminal 6.71 | 52 | E:drinks, X:unpaid, X:restaurant, X:customer | PASS · 247 ms |
| 055 | C15 dinner 360px | 1 × C1 Deep Fried Chicken (Portion: 2 pcs); 1 × M1 Mazesoba Dry Noodles (Noodle size: Extra Large) | cash 24.94 | 58 | E:food, X:food, X:unpaid, X:restaurant, X:customer | PASS · 939 ms |
| 056 | C16 dinner 375px | 1 × Coca-Cola; 1 × R3 Kotteri Collagen Ramen (Noodle size: Large); 1 × Sprite | terminal 24.45 | 54 | E:drinks, X:food, X:unpaid, X:restaurant, X:customer | PASS · 883 ms |
| 057 | C17 dinner 390px | 1 × C1 Deep Fried Chicken (Portion: 4 pcs); 1 × D3 Cream Croquette; 1 × R3 Kotteri Collagen Ramen (Noodle size: Extra Large) | cash 44.12 | 56 | E:food, X:food, X:unpaid, X:restaurant, X:customer | PASS · 928 ms |
| 058 | C18 dinner 412px | 1 × Ayataka Green Tea; 1 × Genmaicha (Hot); 1 × T2 Spicy Tsukemen (Noodle size: Large) | terminal 25.65 | 57 | E:drinks, X:food, X:unpaid, X:restaurant, X:customer | PASS · 900 ms |
| 059 | C19 dinner 430px | 1 × C1 Deep Fried Chicken (Portion: 2 pcs); 1 × M1 Mazesoba Dry Noodles (Noodle size: Extra Large); 1 × R3 Kotteri Collagen Ramen (Noodle size: Regular); 1 × Sprite | cash 44.84 | 59 | E:food, E:drinks, X:food, X:unpaid, X:restaurant, X:customer | PASS · 876 ms |
| 060 | C20 dinner 360px | 1 × Ayataka Green Tea; 1 × C1 Deep Fried Chicken (Portion: 4 pcs); 1 × Coca-Cola; 1 × M1 Mazesoba Dry Noodles (Noodle size: Extra Large); 1 × R3 Kotteri Collagen Ramen (Noodle size: Extra Large); 1 × T2 Spicy Tsukemen (Noodle size: Large) | terminal 75.53 | 60 | E:food, E:drinks, X:food, X:unpaid, X:restaurant, X:customer | PASS · 406 ms |
| 151 | C6 dinner 375px | 1 × R3 Kotteri Collagen Ramen (Noodle size: Regular · Additional toppings: Boiled seasoned egg, Spring onion) | cash 20.14 | 153 | X:food, X:unpaid, X:restaurant, X:customer | PASS · 405 ms · prep recovered |
| 152 | C6 dinner 390px | 1 × T2 Spicy Tsukemen (Noodle size: Large · Additional toppings: Kimchi) | terminal 21.34 | 154 | X:food, X:unpaid, X:restaurant, X:customer | PASS · 863 ms |
| 153 | C7 dinner 412px | 1 × C1 Deep Fried Chicken (Portion: 2 pcs) | cash 7.19 | 152 | E:food, X:unpaid, X:restaurant, X:customer | PASS · 895 ms |
| 154 | C7 dinner 430px | 1 × Coca-Cola; 1 × Sprite | terminal 6.71 | 151 | E:drinks, X:unpaid, X:restaurant, X:customer | PASS · 349 ms |
| 155 | C8 dinner 360px | 1 × C1 Deep Fried Chicken (Portion: 4 pcs); 1 × M1 Mazesoba Dry Noodles (Noodle size: Extra Large · Additional toppings: Spring onion) | cash 32.13 | 157 | E:food, X:food, X:unpaid, X:restaurant, X:customer | PASS · 884 ms |
| 156 | C8 dinner 375px | 1 × Ayataka Green Tea; 1 × Genmaicha (Hot); 1 × R3 Kotteri Collagen Ramen (Noodle size: Regular) | terminal 23.25 | 155 | E:drinks, X:food, X:unpaid, X:restaurant, X:customer | PASS · 902 ms |
| 157 | C9 dinner 390px | 1 × C1 Deep Fried Chicken (Portion: 2 pcs); 1 × D3 Cream Croquette; 1 × R3 Kotteri Collagen Ramen (Noodle size: Regular · Additional toppings: Boiled seasoned egg, Spring onion) | cash 39.33 | 159 | E:food, X:food, X:unpaid, X:restaurant, X:customer | PASS · 932 ms |
| 158 | C9 dinner 412px | 1 × Coca-Cola; 1 × Sprite; 1 × T2 Spicy Tsukemen (Noodle size: Large · Additional toppings: Kimchi) | terminal 28.05 | 156 | E:drinks, X:food, X:unpaid, X:restaurant, X:customer | PASS · 946 ms |
| 159 | C10 dinner 430px | 1 × C1 Deep Fried Chicken (Portion: 4 pcs); 1 × Coca-Cola; 1 × M1 Mazesoba Dry Noodles (Noodle size: Extra Large · Additional toppings: Spring onion); 1 × R3 Kotteri Collagen Ramen (Noodle size: Regular · Additional toppings: Boiled seasoned egg, Spring onion) | cash 55.63 | 158 | E:food, E:drinks, X:food, X:unpaid, X:restaurant, X:customer | PASS · 930 ms |
| 160 | C10 dinner 360px | 1 × Ayataka Green Tea; 1 × C1 Deep Fried Chicken (Portion: 2 pcs); 1 × Genmaicha (Hot); 1 × M1 Mazesoba Dry Noodles (Noodle size: Extra Large · Additional toppings: Spring onion); 1 × R3 Kotteri Collagen Ramen (Noodle size: Extra Large); 1 × T2 Spicy Tsukemen (Noodle size: Large · Additional toppings: Kimchi) | terminal 73.13 | 160 | E:food, E:drinks, X:food, X:unpaid, X:restaurant, X:customer | PASS · 258 ms |

## 7. Lost request

Drop the first request before it reaches the server. **Expected:** Second attempt saves exactly one order.

| Case | Table and service | Verified final basket | Tender and SGD | Local order | Completed jobs | Result |
|---|---|---|---|---|---|---|
| 061 | C1 dinner 390px | 1 × R3 Kotteri Collagen Ramen (Noodle size: Regular) | cash 16.54 | 65 | X:food, X:unpaid, X:restaurant, X:customer | PASS · 914 ms |
| 062 | C2 dinner 412px | 1 × T2 Spicy Tsukemen (Noodle size: Large) | terminal 18.94 | 62 | X:food, X:unpaid, X:restaurant, X:customer | PASS · 950 ms |
| 063 | C3 dinner 430px | 1 × C1 Deep Fried Chicken (Portion: 4 pcs) | cash 13.19 | 64 | E:food, X:unpaid, X:restaurant, X:customer | PASS · 928 ms |
| 064 | C4 dinner 360px | 1 × Ayataka Green Tea; 1 × Genmaicha (Hot) | terminal 6.71 | 61 | E:drinks, X:unpaid, X:restaurant, X:customer | PASS · 1013 ms |
| 065 | C5 dinner 375px | 1 × C1 Deep Fried Chicken (Portion: 2 pcs); 1 × M1 Mazesoba Dry Noodles (Noodle size: Extra Large) | cash 24.94 | 68 | E:food, X:food, X:unpaid, X:restaurant, X:customer | PASS · 1415 ms · prep recovered |
| 066 | C6 dinner 390px | 1 × Coca-Cola; 1 × R3 Kotteri Collagen Ramen (Noodle size: Large); 1 × Sprite | terminal 24.45 | 63 | E:drinks, X:food, X:unpaid, X:restaurant, X:customer | PASS · 933 ms |
| 067 | C7 dinner 412px | 1 × C1 Deep Fried Chicken (Portion: 4 pcs); 1 × D3 Cream Croquette; 1 × R3 Kotteri Collagen Ramen (Noodle size: Extra Large) | cash 44.12 | 67 | E:food, X:food, X:unpaid, X:restaurant, X:customer | PASS · 995 ms |
| 068 | C8 dinner 430px | 1 × Ayataka Green Tea; 1 × Genmaicha (Hot); 1 × T2 Spicy Tsukemen (Noodle size: Large) | terminal 25.65 | 66 | E:drinks, X:food, X:unpaid, X:restaurant, X:customer | PASS · 950 ms |
| 069 | C9 dinner 360px | 1 × C1 Deep Fried Chicken (Portion: 2 pcs); 1 × M1 Mazesoba Dry Noodles (Noodle size: Extra Large); 1 × R3 Kotteri Collagen Ramen (Noodle size: Regular); 1 × Sprite | cash 44.84 | 69 | E:food, E:drinks, X:food, X:unpaid, X:restaurant, X:customer | PASS · 885 ms |
| 070 | C10 dinner 375px | 1 × Ayataka Green Tea; 1 × C1 Deep Fried Chicken (Portion: 4 pcs); 1 × Coca-Cola; 1 × M1 Mazesoba Dry Noodles (Noodle size: Extra Large); 1 × R3 Kotteri Collagen Ramen (Noodle size: Extra Large); 1 × T2 Spicy Tsukemen (Noodle size: Large) | terminal 75.53 | 70 | X:food, E:food, E:drinks, X:unpaid, X:restaurant, X:customer | PASS · 874 ms |
| 161 | C11 dinner 390px | 1 × R3 Kotteri Collagen Ramen (Noodle size: Regular · Additional toppings: Boiled seasoned egg, Spring onion) | cash 20.14 | 163 | X:food, X:unpaid, X:restaurant, X:customer | PASS · 894 ms |
| 162 | C11 dinner 412px | 1 × T2 Spicy Tsukemen (Noodle size: Large · Additional toppings: Kimchi) | terminal 21.34 | 165 | X:food, X:unpaid, X:restaurant, X:customer | PASS · 1383 ms |
| 163 | C12 dinner 430px | 1 × C1 Deep Fried Chicken (Portion: 2 pcs) | cash 7.19 | 162 | E:food, X:unpaid, X:restaurant, X:customer | PASS · 892 ms |
| 164 | C12 dinner 360px | 1 × Coca-Cola; 1 × Sprite | terminal 6.71 | 161 | E:drinks, X:unpaid, X:restaurant, X:customer | PASS · 872 ms |
| 165 | C13 dinner 375px | 1 × C1 Deep Fried Chicken (Portion: 4 pcs); 1 × M1 Mazesoba Dry Noodles (Noodle size: Extra Large · Additional toppings: Spring onion) | cash 32.13 | 167 | E:food, X:food, X:unpaid, X:restaurant, X:customer | PASS · 1387 ms |
| 166 | C13 dinner 390px | 1 × Ayataka Green Tea; 1 × Genmaicha (Hot); 1 × R3 Kotteri Collagen Ramen (Noodle size: Regular) | terminal 23.25 | 164 | E:drinks, X:food, X:unpaid, X:restaurant, X:customer | PASS · 1403 ms |
| 167 | C14 dinner 412px | 1 × C1 Deep Fried Chicken (Portion: 2 pcs); 1 × D3 Cream Croquette; 1 × R3 Kotteri Collagen Ramen (Noodle size: Regular · Additional toppings: Boiled seasoned egg, Spring onion) | cash 39.33 | 168 | E:food, X:food, X:unpaid, X:restaurant, X:customer | PASS · 979 ms |
| 168 | C14 dinner 430px | 1 × Coca-Cola; 1 × Sprite; 1 × T2 Spicy Tsukemen (Noodle size: Large · Additional toppings: Kimchi) | terminal 28.05 | 166 | E:drinks, X:food, X:unpaid, X:restaurant, X:customer | PASS · 1460 ms |
| 169 | C15 dinner 360px | 1 × C1 Deep Fried Chicken (Portion: 4 pcs); 1 × Coca-Cola; 1 × M1 Mazesoba Dry Noodles (Noodle size: Extra Large · Additional toppings: Spring onion); 1 × R3 Kotteri Collagen Ramen (Noodle size: Regular · Additional toppings: Boiled seasoned egg, Spring onion) | cash 55.63 | 169 | E:food, E:drinks, X:food, X:unpaid, X:restaurant, X:customer | PASS · 875 ms |
| 170 | C15 dinner 375px | 1 × Ayataka Green Tea; 1 × C1 Deep Fried Chicken (Portion: 2 pcs); 1 × Genmaicha (Hot); 1 × M1 Mazesoba Dry Noodles (Noodle size: Extra Large · Additional toppings: Spring onion); 1 × R3 Kotteri Collagen Ramen (Noodle size: Extra Large); 1 × T2 Spicy Tsukemen (Noodle size: Large · Additional toppings: Kimchi) | terminal 73.13 | 170 | X:food, E:food, E:drinks, X:unpaid, X:restaurant, X:customer | PASS · 882 ms · prep recovered |

## 8. Lost reply

Drop the response after the server saves. **Expected:** Client retries and recovers the same order ID.

| Case | Table and service | Verified final basket | Tender and SGD | Local order | Completed jobs | Result |
|---|---|---|---|---|---|---|
| 071 | C11 dinner 412px | 1 × R3 Kotteri Collagen Ramen (Noodle size: Regular) | cash 16.54 | 72 | X:food, X:unpaid, X:restaurant, X:customer | PASS · 1419 ms |
| 072 | C12 dinner 430px | 1 × T2 Spicy Tsukemen (Noodle size: Large) | terminal 18.94 | 73 | X:food, X:unpaid, X:restaurant, X:customer | PASS · 1402 ms |
| 073 | C13 dinner 360px | 1 × C1 Deep Fried Chicken (Portion: 4 pcs) | cash 13.19 | 74 | E:food, X:unpaid, X:restaurant, X:customer | PASS · 1372 ms |
| 074 | C14 dinner 375px | 1 × Ayataka Green Tea; 1 × Genmaicha (Hot) | terminal 6.71 | 71 | E:drinks, X:unpaid, X:restaurant, X:customer | PASS · 902 ms |
| 075 | C15 dinner 390px | 1 × C1 Deep Fried Chicken (Portion: 2 pcs); 1 × M1 Mazesoba Dry Noodles (Noodle size: Extra Large) | cash 24.94 | 76 | E:food, X:food, X:unpaid, X:restaurant, X:customer | PASS · 1362 ms |
| 076 | C16 dinner 412px | 1 × Coca-Cola; 1 × R3 Kotteri Collagen Ramen (Noodle size: Large); 1 × Sprite | terminal 24.45 | 75 | E:drinks, X:food, X:unpaid, X:restaurant, X:customer | PASS · 1361 ms |
| 077 | C17 dinner 430px | 1 × C1 Deep Fried Chicken (Portion: 4 pcs); 1 × D3 Cream Croquette; 1 × R3 Kotteri Collagen Ramen (Noodle size: Extra Large) | cash 44.12 | 78 | E:food, X:food, X:unpaid, X:restaurant, X:customer | PASS · 1366 ms |
| 078 | C18 dinner 360px | 1 × Ayataka Green Tea; 1 × Genmaicha (Hot); 1 × T2 Spicy Tsukemen (Noodle size: Large) | terminal 25.65 | 77 | E:drinks, X:food, X:unpaid, X:restaurant, X:customer | PASS · 1386 ms |
| 079 | C19 dinner 375px | 1 × C1 Deep Fried Chicken (Portion: 2 pcs); 1 × M1 Mazesoba Dry Noodles (Noodle size: Extra Large); 1 × R3 Kotteri Collagen Ramen (Noodle size: Regular); 1 × Sprite | cash 44.84 | 79 | E:food, E:drinks, X:food, X:unpaid, X:restaurant, X:customer | PASS · 1370 ms |
| 080 | C20 dinner 390px | 1 × Ayataka Green Tea; 1 × C1 Deep Fried Chicken (Portion: 4 pcs); 1 × Coca-Cola; 1 × M1 Mazesoba Dry Noodles (Noodle size: Extra Large); 1 × R3 Kotteri Collagen Ramen (Noodle size: Extra Large); 1 × T2 Spicy Tsukemen (Noodle size: Large) | terminal 75.53 | 80 | E:food, E:drinks, X:food, X:unpaid, X:restaurant, X:customer | PASS · 872 ms |
| 171 | C16 dinner 412px | 1 × R3 Kotteri Collagen Ramen (Noodle size: Regular · Additional toppings: Boiled seasoned egg, Spring onion) | cash 20.14 | 173 | X:food, X:unpaid, X:restaurant, X:customer | PASS · 1396 ms |
| 172 | C16 dinner 430px | 1 × T2 Spicy Tsukemen (Noodle size: Large · Additional toppings: Kimchi) | terminal 21.34 | 175 | X:food, X:unpaid, X:restaurant, X:customer | PASS · 1865 ms |
| 173 | C17 dinner 360px | 1 × C1 Deep Fried Chicken (Portion: 2 pcs) | cash 7.19 | 172 | E:food, X:unpaid, X:restaurant, X:customer | PASS · 1357 ms |
| 174 | C17 dinner 375px | 1 × Coca-Cola; 1 × Sprite | terminal 6.71 | 171 | E:drinks, X:unpaid, X:restaurant, X:customer | PASS · 856 ms |
| 175 | C18 dinner 390px | 1 × C1 Deep Fried Chicken (Portion: 4 pcs); 1 × M1 Mazesoba Dry Noodles (Noodle size: Extra Large · Additional toppings: Spring onion) | cash 32.13 | 177 | E:food, X:food, X:unpaid, X:restaurant, X:customer | PASS · 1410 ms |
| 176 | C18 dinner 412px | 1 × Ayataka Green Tea; 1 × Genmaicha (Hot); 1 × R3 Kotteri Collagen Ramen (Noodle size: Regular) | terminal 23.25 | 174 | E:drinks, X:food, X:unpaid, X:restaurant, X:customer | PASS · 1381 ms |
| 177 | C19 dinner 430px | 1 × C1 Deep Fried Chicken (Portion: 2 pcs); 1 × D3 Cream Croquette; 1 × R3 Kotteri Collagen Ramen (Noodle size: Regular · Additional toppings: Boiled seasoned egg, Spring onion) | cash 39.33 | 179 | E:food, X:food, X:unpaid, X:restaurant, X:customer | PASS · 1347 ms |
| 178 | C19 dinner 360px | 1 × Coca-Cola; 1 × Sprite; 1 × T2 Spicy Tsukemen (Noodle size: Large · Additional toppings: Kimchi) | terminal 28.05 | 176 | E:drinks, X:food, X:unpaid, X:restaurant, X:customer | PASS · 1865 ms |
| 179 | C20 dinner 375px | 1 × C1 Deep Fried Chicken (Portion: 4 pcs); 1 × Coca-Cola; 1 × M1 Mazesoba Dry Noodles (Noodle size: Extra Large · Additional toppings: Spring onion); 1 × R3 Kotteri Collagen Ramen (Noodle size: Regular · Additional toppings: Boiled seasoned egg, Spring onion) | cash 55.63 | 178 | E:food, E:drinks, X:food, X:unpaid, X:restaurant, X:customer | PASS · 1403 ms |
| 180 | C20 dinner 390px | 1 × Ayataka Green Tea; 1 × C1 Deep Fried Chicken (Portion: 2 pcs); 1 × Genmaicha (Hot); 1 × M1 Mazesoba Dry Noodles (Noodle size: Extra Large · Additional toppings: Spring onion); 1 × R3 Kotteri Collagen Ramen (Noodle size: Extra Large); 1 × T2 Spicy Tsukemen (Noodle size: Large · Additional toppings: Kimchi) | terminal 73.13 | 180 | E:food, E:drinks, X:food, X:unpaid, X:restaurant, X:customer | PASS · 1410 ms |

## 9. Replay save

Send the identical saved payload back to the API. **Expected:** Server identifies a duplicate and returns the first ID.

| Case | Table and service | Verified final basket | Tender and SGD | Local order | Completed jobs | Result |
|---|---|---|---|---|---|---|
| 081 | C1 dinner 430px | 1 × R3 Kotteri Collagen Ramen (Noodle size: Regular) | cash 16.54 | 82 | X:food, X:unpaid, X:restaurant, X:customer | PASS · 935 ms |
| 082 | C2 dinner 360px | 1 × T2 Spicy Tsukemen (Noodle size: Large) | terminal 18.94 | 83 | X:food, X:unpaid, X:restaurant, X:customer | PASS · 889 ms |
| 083 | C3 dinner 375px | 1 × C1 Deep Fried Chicken (Portion: 4 pcs) | cash 13.19 | 85 | E:food, X:unpaid, X:restaurant, X:customer | PASS · 1382 ms · prep recovered |
| 084 | C4 dinner 390px | 1 × Ayataka Green Tea; 1 × Genmaicha (Hot) | terminal 6.71 | 81 | E:drinks, X:unpaid, X:restaurant, X:customer | PASS · 901 ms |
| 085 | C5 dinner 412px | 1 × C1 Deep Fried Chicken (Portion: 2 pcs); 1 × M1 Mazesoba Dry Noodles (Noodle size: Extra Large) | cash 24.94 | 86 | E:food, X:food, X:unpaid, X:restaurant, X:customer | PASS · 962 ms |
| 086 | C6 dinner 430px | 1 × Coca-Cola; 1 × R3 Kotteri Collagen Ramen (Noodle size: Large); 1 × Sprite | terminal 24.45 | 84 | E:drinks, X:food, X:unpaid, X:restaurant, X:customer | PASS · 891 ms |
| 087 | C7 dinner 360px | 1 × C1 Deep Fried Chicken (Portion: 4 pcs); 1 × D3 Cream Croquette; 1 × R3 Kotteri Collagen Ramen (Noodle size: Extra Large) | cash 44.12 | 88 | E:food, X:food, X:unpaid, X:restaurant, X:customer | PASS · 968 ms |
| 088 | C8 dinner 375px | 1 × Ayataka Green Tea; 1 × Genmaicha (Hot); 1 × T2 Spicy Tsukemen (Noodle size: Large) | terminal 25.65 | 87 | E:drinks, X:food, X:unpaid, X:restaurant, X:customer | PASS · 984 ms |
| 089 | C9 dinner 390px | 1 × C1 Deep Fried Chicken (Portion: 2 pcs); 1 × M1 Mazesoba Dry Noodles (Noodle size: Extra Large); 1 × R3 Kotteri Collagen Ramen (Noodle size: Regular); 1 × Sprite | cash 44.84 | 89 | E:food, E:drinks, X:food, X:unpaid, X:restaurant, X:customer | PASS · 847 ms |
| 090 | C10 dinner 412px | 1 × Ayataka Green Tea; 1 × C1 Deep Fried Chicken (Portion: 4 pcs); 1 × Coca-Cola; 1 × M1 Mazesoba Dry Noodles (Noodle size: Extra Large); 1 × R3 Kotteri Collagen Ramen (Noodle size: Extra Large); 1 × T2 Spicy Tsukemen (Noodle size: Large) | terminal 75.53 | 90 | E:food, E:drinks, X:food, X:unpaid, X:restaurant, X:customer | PASS · 892 ms |
| 181 | C1 dinner 430px | 1 × R3 Kotteri Collagen Ramen (Noodle size: Regular · Additional toppings: Boiled seasoned egg, Spring onion) | cash 20.14 | 182 | X:food, X:unpaid, X:restaurant, X:customer | PASS · 883 ms |
| 182 | C1 dinner 360px | 1 × T2 Spicy Tsukemen (Noodle size: Large · Additional toppings: Kimchi) | terminal 21.34 | 183 | X:food, X:unpaid, X:restaurant, X:customer | PASS · 846 ms |
| 183 | C2 dinner 375px | 1 × C1 Deep Fried Chicken (Portion: 2 pcs) | cash 7.19 | 181 | E:food, X:unpaid, X:restaurant, X:customer | PASS · 857 ms |
| 184 | C2 dinner 390px | 1 × Coca-Cola; 1 × Sprite | terminal 6.71 | 185 | E:drinks, X:unpaid, X:restaurant, X:customer | PASS · 853 ms |
| 185 | C3 dinner 412px | 1 × C1 Deep Fried Chicken (Portion: 4 pcs); 1 × M1 Mazesoba Dry Noodles (Noodle size: Extra Large · Additional toppings: Spring onion) | cash 32.13 | 187 | E:food, X:food, X:unpaid, X:restaurant, X:customer | PASS · 1356 ms · prep recovered |
| 186 | C3 dinner 430px | 1 × Ayataka Green Tea; 1 × Genmaicha (Hot); 1 × R3 Kotteri Collagen Ramen (Noodle size: Regular) | terminal 23.25 | 184 | E:drinks, X:food, X:unpaid, X:restaurant, X:customer | PASS · 1389 ms |
| 187 | C4 dinner 360px | 1 × C1 Deep Fried Chicken (Portion: 2 pcs); 1 × D3 Cream Croquette; 1 × R3 Kotteri Collagen Ramen (Noodle size: Regular · Additional toppings: Boiled seasoned egg, Spring onion) | cash 39.33 | 186 | E:food, X:food, X:unpaid, X:restaurant, X:customer | PASS · 1341 ms |
| 188 | C4 dinner 375px | 1 × Coca-Cola; 1 × Sprite; 1 × T2 Spicy Tsukemen (Noodle size: Large · Additional toppings: Kimchi) | terminal 28.05 | 189 | E:drinks, X:food, X:unpaid, X:restaurant, X:customer | PASS · 1378 ms |
| 189 | C5 dinner 390px | 1 × C1 Deep Fried Chicken (Portion: 4 pcs); 1 × Coca-Cola; 1 × M1 Mazesoba Dry Noodles (Noodle size: Extra Large · Additional toppings: Spring onion); 1 × R3 Kotteri Collagen Ramen (Noodle size: Regular · Additional toppings: Boiled seasoned egg, Spring onion) | cash 55.63 | 188 | E:food, E:drinks, X:food, X:unpaid, X:restaurant, X:customer | PASS · 904 ms |
| 190 | C5 dinner 412px | 1 × Ayataka Green Tea; 1 × C1 Deep Fried Chicken (Portion: 2 pcs); 1 × Genmaicha (Hot); 1 × M1 Mazesoba Dry Noodles (Noodle size: Extra Large · Additional toppings: Spring onion); 1 × R3 Kotteri Collagen Ramen (Noodle size: Extra Large); 1 × T2 Spicy Tsukemen (Noodle size: Large · Additional toppings: Kimchi) | terminal 73.13 | 190 | E:food, E:drinks, X:food, X:unpaid, X:restaurant, X:customer | PASS · 856 ms |

## 10. Stalled GPS

Leave geolocation unresponsive throughout the visit. **Expected:** No location request blocks the checkout.

| Case | Table and service | Verified final basket | Tender and SGD | Local order | Completed jobs | Result |
|---|---|---|---|---|---|---|
| 091 | C11 dinner 360px | 1 × R3 Kotteri Collagen Ramen (Noodle size: Regular) | cash 16.54 | 92 | X:food, X:unpaid, X:restaurant, X:customer | PASS · 458 ms |
| 092 | C12 dinner 375px | 1 × T2 Spicy Tsukemen (Noodle size: Large) | terminal 18.94 | 91 | X:food, X:unpaid, X:restaurant, X:customer | PASS · 282 ms |
| 093 | C13 dinner 390px | 1 × C1 Deep Fried Chicken (Portion: 4 pcs) | cash 13.19 | 94 | E:food, X:unpaid, X:restaurant, X:customer | PASS · 434 ms |
| 094 | C14 dinner 412px | 1 × Ayataka Green Tea; 1 × Genmaicha (Hot) | terminal 6.71 | 93 | E:drinks, X:unpaid, X:restaurant, X:customer | PASS · 1034 ms |
| 095 | C15 dinner 430px | 1 × C1 Deep Fried Chicken (Portion: 2 pcs); 1 × M1 Mazesoba Dry Noodles (Noodle size: Extra Large) | cash 24.94 | 96 | E:food, X:food, X:unpaid, X:restaurant, X:customer | PASS · 882 ms |
| 096 | C16 dinner 360px | 1 × Coca-Cola; 1 × R3 Kotteri Collagen Ramen (Noodle size: Large); 1 × Sprite | terminal 24.45 | 95 | E:drinks, X:food, X:unpaid, X:restaurant, X:customer | PASS · 1072 ms |
| 097 | C17 dinner 375px | 1 × C1 Deep Fried Chicken (Portion: 4 pcs); 1 × D3 Cream Croquette; 1 × R3 Kotteri Collagen Ramen (Noodle size: Extra Large) | cash 44.12 | 98 | E:food, X:food, X:unpaid, X:restaurant, X:customer | PASS · 856 ms |
| 098 | C18 dinner 390px | 1 × Ayataka Green Tea; 1 × Genmaicha (Hot); 1 × T2 Spicy Tsukemen (Noodle size: Large) | terminal 25.65 | 97 | E:drinks, X:food, X:unpaid, X:restaurant, X:customer | PASS · 901 ms |
| 099 | C19 dinner 412px | 1 × C1 Deep Fried Chicken (Portion: 2 pcs); 1 × M1 Mazesoba Dry Noodles (Noodle size: Extra Large); 1 × R3 Kotteri Collagen Ramen (Noodle size: Regular); 1 × Sprite | cash 44.84 | 99 | E:food, X:food, E:drinks, X:unpaid, X:restaurant, X:customer | PASS · 836 ms |
| 100 | C20 dinner 430px | 1 × Ayataka Green Tea; 1 × C1 Deep Fried Chicken (Portion: 4 pcs); 1 × Coca-Cola; 1 × M1 Mazesoba Dry Noodles (Noodle size: Extra Large); 1 × R3 Kotteri Collagen Ramen (Noodle size: Extra Large); 1 × T2 Spicy Tsukemen (Noodle size: Large) | terminal 75.53 | 100 | E:food, E:drinks, X:food, X:unpaid, X:restaurant, X:customer | PASS · 505 ms |
| 191 | C6 dinner 360px | 1 × R3 Kotteri Collagen Ramen (Noodle size: Regular · Additional toppings: Boiled seasoned egg, Spring onion) | cash 20.14 | 194 | X:food, X:unpaid, X:restaurant, X:customer | PASS · 896 ms |
| 192 | C6 dinner 375px | 1 × T2 Spicy Tsukemen (Noodle size: Large · Additional toppings: Kimchi) | terminal 21.34 | 193 | X:food, X:unpaid, X:restaurant, X:customer | PASS · 875 ms |
| 193 | C7 dinner 390px | 1 × C1 Deep Fried Chicken (Portion: 2 pcs) | cash 7.19 | 191 | E:food, X:unpaid, X:restaurant, X:customer | PASS · 347 ms |
| 194 | C7 dinner 412px | 1 × Coca-Cola; 1 × Sprite | terminal 6.71 | 192 | E:drinks, X:unpaid, X:restaurant, X:customer | PASS · 388 ms |
| 195 | C8 dinner 430px | 1 × C1 Deep Fried Chicken (Portion: 4 pcs); 1 × M1 Mazesoba Dry Noodles (Noodle size: Extra Large · Additional toppings: Spring onion) | cash 32.13 | 196 | E:food, X:food, X:unpaid, X:restaurant, X:customer | PASS · 863 ms |
| 196 | C8 dinner 360px | 1 × Ayataka Green Tea; 1 × Genmaicha (Hot); 1 × R3 Kotteri Collagen Ramen (Noodle size: Regular) | terminal 23.25 | 198 | E:drinks, X:food, X:unpaid, X:restaurant, X:customer | PASS · 912 ms |
| 197 | C9 dinner 375px | 1 × C1 Deep Fried Chicken (Portion: 2 pcs); 1 × D3 Cream Croquette; 1 × R3 Kotteri Collagen Ramen (Noodle size: Regular · Additional toppings: Boiled seasoned egg, Spring onion) | cash 39.33 | 197 | E:food, X:food, X:unpaid, X:restaurant, X:customer | PASS · 898 ms |
| 198 | C9 dinner 390px | 1 × Coca-Cola; 1 × Sprite; 1 × T2 Spicy Tsukemen (Noodle size: Large · Additional toppings: Kimchi) | terminal 28.05 | 195 | E:drinks, X:food, X:unpaid, X:restaurant, X:customer | PASS · 889 ms |
| 199 | C10 dinner 412px | 1 × C1 Deep Fried Chicken (Portion: 4 pcs); 1 × Coca-Cola; 1 × M1 Mazesoba Dry Noodles (Noodle size: Extra Large · Additional toppings: Spring onion); 1 × R3 Kotteri Collagen Ramen (Noodle size: Regular · Additional toppings: Boiled seasoned egg, Spring onion) | cash 55.63 | 199 | E:food, E:drinks, X:food, X:unpaid, X:restaurant, X:customer | PASS · 345 ms |
| 200 | C10 dinner 430px | 1 × Ayataka Green Tea; 1 × C1 Deep Fried Chicken (Portion: 2 pcs); 1 × Genmaicha (Hot); 1 × M1 Mazesoba Dry Noodles (Noodle size: Extra Large · Additional toppings: Spring onion); 1 × R3 Kotteri Collagen Ramen (Noodle size: Extra Large); 1 × T2 Spicy Tsukemen (Noodle size: Large · Additional toppings: Kimchi) | terminal 73.13 | 200 | E:food, E:drinks, X:food, X:unpaid, X:restaurant, X:customer | PASS · 875 ms |

## 11. Duplicate webhook

Open hosted checkout, then deliver the signed success event twice. **Expected:** Nothing released before approval; one sale and one prep set.

| Case | Table and service | Verified final basket | Tender and SGD | Local order | Completed jobs | Result |
|---|---|---|---|---|---|---|
| 201 | C1 lunch | 1 × R3 Kotteri Collagen Ramen (Free Upsize, Spring onion) | hitpay 17.74 | 1 | X:food, X:restaurant, X:customer | PASS |
| 202 | C2 lunch | 1 × T2 Spicy Tsukemen (Free Upsize, Boiled seasoned egg); 1 × Coca-Cola | hitpay 22.54 | 2 | E:drinks, X:food, X:restaurant, X:customer | PASS |
| 203 | C3 lunch | 1 × C1 Deep Fried Chicken (4 pcs); 2 × Sprite | hitpay 17.99 | 3 | E:food, E:drinks, X:restaurant, X:customer | PASS |
| 204 | C4 lunch | 1 × M1 Mazesoba Dry Noodles (Free Upsize); 1 × C1 Deep Fried Chicken (2 pcs) | hitpay 22.54 | 4 | E:food, X:food, X:restaurant, X:customer | PASS |
| 205 | C5 lunch | 1 × R3 Kotteri Collagen Ramen (Regular); 1 × T2 Spicy Tsukemen (Free Upsize); 1 × Coca-Cola | hitpay 36.69 | 5 | E:drinks, X:food, X:restaurant, X:customer | PASS |
| 206 | C6 dinner | 1 × R3 Kotteri Collagen Ramen (Extra Large, Kimchi); 1 × Sprite | hitpay 24.70 | 6 | E:drinks, X:food, X:restaurant, X:customer | PASS |
| 207 | C7 dinner | 1 × M1 Mazesoba Dry Noodles (Large, Spring onion); 1 × Coca-Cola; 1 × D3 Cream Croquette | hitpay 33.09 | 7 | E:food, E:drinks, X:food, X:restaurant, X:customer | PASS |
| 208 | C8 dinner | 2 × T2 Spicy Tsukemen (Extra Large); 1 × C1 Deep Fried Chicken (4 pcs) | hitpay 53.47 | 8 | E:food, X:food, X:restaurant, X:customer | PASS |
| 209 | C9 dinner | 1 × Coca-Cola; 1 × Sprite; 1 × C1 Deep Fried Chicken (2 pcs) | hitpay 13.90 | 9 | E:food, E:drinks, X:restaurant, X:customer | PASS |
| 210 | C10 dinner | 1 × R3 Kotteri Collagen Ramen (Large); 1 × M1 Mazesoba Dry Noodles (Extra Large); 1 × C1 Deep Fried Chicken (2 pcs); 1 × Coca-Cola | hitpay 46.04 | 10 | E:food, E:drinks, X:food, X:restaurant, X:customer | PASS |

## 12. Remove after Back

Save with extra fries. Open HitPay, simulate provider timeout, remove fries and request a new link. **Expected:** New ID and correct reduced amount. Only the revised basket prints.

| Case | Table and service | Verified final basket | Tender and SGD | Local order | Completed jobs | Result |
|---|---|---|---|---|---|---|
| 211 | C11 lunch | 1 × R3 Kotteri Collagen Ramen (Free Upsize, Spring onion) | hitpay 17.74 | 11 | X:food, X:restaurant, X:customer | PASS |
| 212 | C12 lunch | 1 × T2 Spicy Tsukemen (Free Upsize, Boiled seasoned egg); 1 × Coca-Cola | hitpay 22.54 | 12 | E:drinks, X:food, X:restaurant, X:customer | PASS |
| 213 | C13 lunch | 1 × C1 Deep Fried Chicken (4 pcs); 2 × Sprite | hitpay 17.99 | 13 | E:food, E:drinks, X:restaurant, X:customer | PASS |
| 214 | C14 lunch | 1 × M1 Mazesoba Dry Noodles (Free Upsize); 1 × C1 Deep Fried Chicken (2 pcs) | hitpay 22.54 | 14 | E:food, X:food, X:restaurant, X:customer | PASS |
| 215 | C15 lunch | 1 × R3 Kotteri Collagen Ramen (Regular); 1 × T2 Spicy Tsukemen (Free Upsize); 1 × Coca-Cola | hitpay 36.69 | 15 | E:drinks, X:food, X:restaurant, X:customer | PASS |
| 216 | C16 dinner | 1 × R3 Kotteri Collagen Ramen (Extra Large, Kimchi); 1 × Sprite | hitpay 24.70 | 16 | E:drinks, X:food, X:restaurant, X:customer | PASS |
| 217 | C17 dinner | 1 × M1 Mazesoba Dry Noodles (Large, Spring onion); 1 × Coca-Cola; 1 × D3 Cream Croquette | hitpay 33.09 | 17 | E:food, E:drinks, X:food, X:restaurant, X:customer | PASS |
| 218 | C18 dinner | 2 × T2 Spicy Tsukemen (Extra Large); 1 × C1 Deep Fried Chicken (4 pcs) | hitpay 53.47 | 18 | E:food, X:food, X:restaurant, X:customer | PASS |
| 219 | C19 dinner | 1 × Coca-Cola; 1 × Sprite; 1 × C1 Deep Fried Chicken (2 pcs) | hitpay 13.90 | 19 | E:food, E:drinks, X:restaurant, X:customer | PASS |
| 220 | C20 dinner | 1 × R3 Kotteri Collagen Ramen (Large); 1 × M1 Mazesoba Dry Noodles (Extra Large); 1 × C1 Deep Fried Chicken (2 pcs); 1 × Coca-Cola | hitpay 46.04 | 20 | E:food, E:drinks, X:food, X:restaurant, X:customer | PASS |

## 13. Replace saved basket

Start checkout with fries. Send a stale revision, replace with current revision and replay. **Expected:** Stale request returns 409. Replacement ID is stable and only that order settles.

| Case | Table and service | Verified final basket | Tender and SGD | Local order | Completed jobs | Result |
|---|---|---|---|---|---|---|
| 221 | C1 lunch | 1 × R3 Kotteri Collagen Ramen (Free Upsize, Spring onion) | hitpay 17.74 | 22 | X:food, X:restaurant, X:customer | PASS |
| 222 | C2 lunch | 1 × T2 Spicy Tsukemen (Free Upsize, Boiled seasoned egg); 1 × Coca-Cola | hitpay 22.54 | 24 | E:drinks, X:food, X:restaurant, X:customer | PASS |
| 223 | C3 lunch | 1 × C1 Deep Fried Chicken (4 pcs); 2 × Sprite | hitpay 17.99 | 26 | E:food, E:drinks, X:restaurant, X:customer | PASS |
| 224 | C4 lunch | 1 × M1 Mazesoba Dry Noodles (Free Upsize); 1 × C1 Deep Fried Chicken (2 pcs) | hitpay 22.54 | 28 | E:food, X:food, X:restaurant, X:customer | PASS |
| 225 | C5 lunch | 1 × R3 Kotteri Collagen Ramen (Regular); 1 × T2 Spicy Tsukemen (Free Upsize); 1 × Coca-Cola | hitpay 36.69 | 30 | E:drinks, X:food, X:restaurant, X:customer | PASS |
| 226 | C6 dinner | 1 × R3 Kotteri Collagen Ramen (Extra Large, Kimchi); 1 × Sprite | hitpay 24.70 | 32 | E:drinks, X:food, X:restaurant, X:customer | PASS |
| 227 | C7 dinner | 1 × M1 Mazesoba Dry Noodles (Large, Spring onion); 1 × Coca-Cola; 1 × D3 Cream Croquette | hitpay 33.09 | 34 | E:food, E:drinks, X:food, X:restaurant, X:customer | PASS |
| 228 | C8 dinner | 2 × T2 Spicy Tsukemen (Extra Large); 1 × C1 Deep Fried Chicken (4 pcs) | hitpay 53.47 | 36 | E:food, X:food, X:restaurant, X:customer | PASS |
| 229 | C9 dinner | 1 × Coca-Cola; 1 × Sprite; 1 × C1 Deep Fried Chicken (2 pcs) | hitpay 13.90 | 38 | E:food, E:drinks, X:restaurant, X:customer | PASS |
| 230 | C10 dinner | 1 × R3 Kotteri Collagen Ramen (Large); 1 × M1 Mazesoba Dry Noodles (Extra Large); 1 × C1 Deep Fried Chicken (2 pcs); 1 × Coca-Cola | hitpay 46.04 | 40 | E:food, E:drinks, X:food, X:restaurant, X:customer | PASS |

## 14. Return before webhook

Read pending status, then return after the provider reports success without a webhook. **Expected:** No early release. Server confirms and releases one paid order.

| Case | Table and service | Verified final basket | Tender and SGD | Local order | Completed jobs | Result |
|---|---|---|---|---|---|---|
| 231 | C11 lunch | 1 × R3 Kotteri Collagen Ramen (Free Upsize, Spring onion) | hitpay 17.74 | 41 | X:food, X:restaurant, X:customer | PASS |
| 232 | C12 lunch | 1 × T2 Spicy Tsukemen (Free Upsize, Boiled seasoned egg); 1 × Coca-Cola | hitpay 22.54 | 42 | E:drinks, X:food, X:restaurant, X:customer | PASS |
| 233 | C13 lunch | 1 × C1 Deep Fried Chicken (4 pcs); 2 × Sprite | hitpay 17.99 | 43 | E:food, E:drinks, X:restaurant, X:customer | PASS |
| 234 | C14 lunch | 1 × M1 Mazesoba Dry Noodles (Free Upsize); 1 × C1 Deep Fried Chicken (2 pcs) | hitpay 22.54 | 44 | E:food, X:food, X:restaurant, X:customer | PASS |
| 235 | C15 lunch | 1 × R3 Kotteri Collagen Ramen (Regular); 1 × T2 Spicy Tsukemen (Free Upsize); 1 × Coca-Cola | hitpay 36.69 | 45 | E:drinks, X:food, X:restaurant, X:customer | PASS |
| 236 | C16 dinner | 1 × R3 Kotteri Collagen Ramen (Extra Large, Kimchi); 1 × Sprite | hitpay 24.70 | 46 | E:drinks, X:food, X:restaurant, X:customer | PASS |
| 237 | C17 dinner | 1 × M1 Mazesoba Dry Noodles (Large, Spring onion); 1 × Coca-Cola; 1 × D3 Cream Croquette | hitpay 33.09 | 47 | E:food, E:drinks, X:food, X:restaurant, X:customer | PASS |
| 238 | C18 dinner | 2 × T2 Spicy Tsukemen (Extra Large); 1 × C1 Deep Fried Chicken (4 pcs) | hitpay 53.47 | 48 | E:food, X:food, X:restaurant, X:customer | PASS |
| 239 | C19 dinner | 1 × Coca-Cola; 1 × Sprite; 1 × C1 Deep Fried Chicken (2 pcs) | hitpay 13.90 | 49 | E:food, E:drinks, X:restaurant, X:customer | PASS |
| 240 | C20 dinner | 1 × R3 Kotteri Collagen Ramen (Large); 1 × M1 Mazesoba Dry Noodles (Extra Large); 1 × C1 Deep Fried Chicken (2 pcs); 1 × Coca-Cola | hitpay 46.04 | 50 | E:food, E:drinks, X:food, X:restaurant, X:customer | PASS |

## 15. Combined cashier

Submit the basket and fries as two QR sessions. Staff pay both together, then repeat the request. **Expected:** Two unpaid bills; duplicate recognized; one pair of combined paid copies.

| Case | Table and service | Verified final basket | Tender and SGD | Local order | Completed jobs | Result |
|---|---|---|---|---|---|---|
| 241 | C1 lunch | 1 × R3 Kotteri Collagen Ramen (Free Upsize, Spring onion); 1 × D1 French Fries | terminal 23.74 | 51 + 52 | E:food, X:food, X:unpaid, X:unpaid, X:restaurant, X:customer | PASS |
| 242 | C2 lunch | 1 × T2 Spicy Tsukemen (Free Upsize, Boiled seasoned egg); 1 × Coca-Cola; 1 × D1 French Fries | cash 28.54 | 53 + 54 | E:drinks, E:food, X:food, X:unpaid, X:unpaid, X:restaurant, X:customer | PASS |
| 243 | C3 lunch | 1 × C1 Deep Fried Chicken (4 pcs); 2 × Sprite; 1 × D1 French Fries | terminal 23.99 | 55 + 56 | E:food, E:drinks, E:food, X:unpaid, X:unpaid, X:restaurant, X:customer | PASS |
| 244 | C4 lunch | 1 × M1 Mazesoba Dry Noodles (Free Upsize); 1 × C1 Deep Fried Chicken (2 pcs); 1 × D1 French Fries | cash 28.54 | 57 + 58 | E:food, E:food, X:food, X:unpaid, X:unpaid, X:restaurant, X:customer | PASS |
| 245 | C5 lunch | 1 × R3 Kotteri Collagen Ramen (Regular); 1 × T2 Spicy Tsukemen (Free Upsize); 1 × Coca-Cola; 1 × D1 French Fries | terminal 42.69 | 59 + 60 | E:drinks, E:food, X:food, X:unpaid, X:unpaid, X:restaurant, X:customer | PASS |
| 246 | C6 dinner | 1 × R3 Kotteri Collagen Ramen (Extra Large, Kimchi); 1 × Sprite; 1 × D1 French Fries | cash 30.70 | 61 + 62 | E:drinks, E:food, X:food, X:unpaid, X:unpaid, X:restaurant, X:customer | PASS |
| 247 | C7 dinner | 1 × M1 Mazesoba Dry Noodles (Large, Spring onion); 1 × Coca-Cola; 1 × D3 Cream Croquette; 1 × D1 French Fries | terminal 39.09 | 63 + 64 | E:food, E:drinks, E:food, X:food, X:unpaid, X:unpaid, X:restaurant, X:customer | PASS |
| 248 | C8 dinner | 2 × T2 Spicy Tsukemen (Extra Large); 1 × C1 Deep Fried Chicken (4 pcs); 1 × D1 French Fries | cash 59.47 | 65 + 66 | E:food, E:food, X:food, X:unpaid, X:unpaid, X:restaurant, X:customer | PASS |
| 249 | C9 dinner | 1 × Coca-Cola; 1 × Sprite; 1 × C1 Deep Fried Chicken (2 pcs); 1 × D1 French Fries | terminal 19.90 | 67 + 68 | E:food, E:drinks, E:food, X:unpaid, X:unpaid, X:restaurant, X:customer | PASS |
| 250 | C10 dinner | 1 × R3 Kotteri Collagen Ramen (Large); 1 × M1 Mazesoba Dry Noodles (Extra Large); 1 × C1 Deep Fried Chicken (2 pcs); 1 × Coca-Cola; 1 × D1 French Fries | cash 52.04 | 69 + 70 | E:food, E:drinks, E:food, X:food, X:unpaid, X:unpaid, X:restaurant, X:customer | PASS |

## 16. Staff override

Customer sends a counter order with fries. Staff delete the fries before agent pickup. **Expected:** Corrected kitchen items, unpaid total and paid copies exclude the side.

| Case | Table and service | Verified final basket | Tender and SGD | Local order | Completed jobs | Result |
|---|---|---|---|---|---|---|
| 251 | C11 lunch | 1 × R3 Kotteri Collagen Ramen (Free Upsize, Spring onion) | terminal 17.74 | 71 | X:food, X:unpaid, X:restaurant, X:customer | PASS |
| 252 | C12 lunch | 1 × T2 Spicy Tsukemen (Free Upsize, Boiled seasoned egg); 1 × Coca-Cola | cash 22.54 | 72 | E:drinks, X:food, X:unpaid, X:restaurant, X:customer | PASS |
| 253 | C13 lunch | 1 × C1 Deep Fried Chicken (4 pcs); 2 × Sprite | terminal 17.99 | 73 | E:food, E:drinks, X:unpaid, X:restaurant, X:customer | PASS |
| 254 | C14 lunch | 1 × M1 Mazesoba Dry Noodles (Free Upsize); 1 × C1 Deep Fried Chicken (2 pcs) | cash 22.54 | 74 | E:food, X:food, X:unpaid, X:restaurant, X:customer | PASS |
| 255 | C15 lunch | 1 × R3 Kotteri Collagen Ramen (Regular); 1 × T2 Spicy Tsukemen (Free Upsize); 1 × Coca-Cola | terminal 36.69 | 75 | E:drinks, X:food, X:unpaid, X:restaurant, X:customer | PASS |
| 256 | C16 dinner | 1 × R3 Kotteri Collagen Ramen (Extra Large, Kimchi); 1 × Sprite | cash 24.70 | 76 | E:drinks, X:food, X:unpaid, X:restaurant, X:customer | PASS |
| 257 | C17 dinner | 1 × M1 Mazesoba Dry Noodles (Large, Spring onion); 1 × Coca-Cola; 1 × D3 Cream Croquette | terminal 33.09 | 77 | E:food, E:drinks, X:food, X:unpaid, X:restaurant, X:customer | PASS |
| 258 | C18 dinner | 2 × T2 Spicy Tsukemen (Extra Large); 1 × C1 Deep Fried Chicken (4 pcs) | cash 53.47 | 78 | E:food, X:food, X:unpaid, X:restaurant, X:customer | PASS |
| 259 | C19 dinner | 1 × Coca-Cola; 1 × Sprite; 1 × C1 Deep Fried Chicken (2 pcs) | terminal 13.90 | 79 | E:food, E:drinks, X:unpaid, X:restaurant, X:customer | PASS |
| 260 | C20 dinner | 1 × R3 Kotteri Collagen Ramen (Large); 1 × M1 Mazesoba Dry Noodles (Extra Large); 1 × C1 Deep Fried Chicken (2 pcs); 1 × Coca-Cola | cash 46.04 | 80 | E:food, E:drinks, X:food, X:unpaid, X:restaurant, X:customer | PASS |

## 17. Clear and reuse

Save fries, preview Clear Table, add a second phone cart, try stale review, refresh and confirm. Reorder via the same QR. **Expected:** Conflict protects both carts until fresh confirmation. No jobs for cleared drafts.

| Case | Table and service | Verified final basket | Tender and SGD | Local order | Completed jobs | Result |
|---|---|---|---|---|---|---|
| 261 | C1 lunch | 1 × R3 Kotteri Collagen Ramen (Free Upsize, Spring onion) | terminal 17.74 | 83 | X:food, X:unpaid, X:restaurant, X:customer | PASS |
| 262 | C2 lunch | 1 × T2 Spicy Tsukemen (Free Upsize, Boiled seasoned egg); 1 × Coca-Cola | cash 22.54 | 86 | E:drinks, X:food, X:unpaid, X:restaurant, X:customer | PASS |
| 263 | C3 lunch | 1 × C1 Deep Fried Chicken (4 pcs); 2 × Sprite | terminal 17.99 | 89 | E:food, E:drinks, X:unpaid, X:restaurant, X:customer | PASS |
| 264 | C4 lunch | 1 × M1 Mazesoba Dry Noodles (Free Upsize); 1 × C1 Deep Fried Chicken (2 pcs) | cash 22.54 | 92 | E:food, X:food, X:unpaid, X:restaurant, X:customer | PASS |
| 265 | C5 lunch | 1 × R3 Kotteri Collagen Ramen (Regular); 1 × T2 Spicy Tsukemen (Free Upsize); 1 × Coca-Cola | terminal 36.69 | 95 | E:drinks, X:food, X:unpaid, X:restaurant, X:customer | PASS |
| 266 | C6 dinner | 1 × R3 Kotteri Collagen Ramen (Extra Large, Kimchi); 1 × Sprite | cash 24.70 | 98 | E:drinks, X:food, X:unpaid, X:restaurant, X:customer | PASS |
| 267 | C7 dinner | 1 × M1 Mazesoba Dry Noodles (Large, Spring onion); 1 × Coca-Cola; 1 × D3 Cream Croquette | terminal 33.09 | 101 | E:food, E:drinks, X:food, X:unpaid, X:restaurant, X:customer | PASS |
| 268 | C8 dinner | 2 × T2 Spicy Tsukemen (Extra Large); 1 × C1 Deep Fried Chicken (4 pcs) | cash 53.47 | 104 | E:food, X:food, X:unpaid, X:restaurant, X:customer | PASS |
| 269 | C9 dinner | 1 × Coca-Cola; 1 × Sprite; 1 × C1 Deep Fried Chicken (2 pcs) | terminal 13.90 | 107 | E:food, E:drinks, X:unpaid, X:restaurant, X:customer | PASS |
| 270 | C10 dinner | 1 × R3 Kotteri Collagen Ramen (Large); 1 × M1 Mazesoba Dry Noodles (Extra Large); 1 × C1 Deep Fried Chicken (2 pcs); 1 × Coca-Cola | cash 46.04 | 110 | E:food, E:drinks, X:food, X:unpaid, X:restaurant, X:customer | PASS |

## 18. Open Item

Staff add Chef special at a case-specific price alongside the menu basket. Settle at the POS. **Expected:** No early slip. Custom item goes to Xprinter with tax and service in the total.

| Case | Table and service | Verified final basket | Tender and SGD | Local order | Completed jobs | Result |
|---|---|---|---|---|---|---|
| 271 | C11 lunch | 1 × R3 Kotteri Collagen Ramen (Free Upsize, Spring onion); 1 × Chef special | terminal 21.64 | 111 | X:food, X:restaurant, X:customer | PASS |
| 272 | C12 lunch | 1 × T2 Spicy Tsukemen (Free Upsize, Boiled seasoned egg); 1 × Coca-Cola; 1 × Chef special | cash 26.62 | 112 | E:drinks, X:food, X:restaurant, X:customer | PASS |
| 273 | C13 lunch | 1 × C1 Deep Fried Chicken (4 pcs); 2 × Sprite; 1 × Chef special | terminal 22.25 | 113 | E:food, E:drinks, X:food, X:restaurant, X:customer | PASS |
| 274 | C14 lunch | 1 × M1 Mazesoba Dry Noodles (Free Upsize); 1 × C1 Deep Fried Chicken (2 pcs); 1 × Chef special | cash 26.97 | 114 | E:food, X:food, X:restaurant, X:customer | PASS |
| 275 | C15 lunch | 1 × R3 Kotteri Collagen Ramen (Regular); 1 × T2 Spicy Tsukemen (Free Upsize); 1 × Coca-Cola; 1 × Chef special | terminal 41.31 | 115 | E:drinks, X:food, X:restaurant, X:customer | PASS |
| 276 | C16 dinner | 1 × R3 Kotteri Collagen Ramen (Extra Large, Kimchi); 1 × Sprite; 1 × Chef special | cash 29.49 | 116 | E:drinks, X:food, X:restaurant, X:customer | PASS |
| 277 | C17 dinner | 1 × M1 Mazesoba Dry Noodles (Large, Spring onion); 1 × Coca-Cola; 1 × D3 Cream Croquette; 1 × Chef special | terminal 38.07 | 117 | E:food, E:drinks, X:food, X:restaurant, X:customer | PASS |
| 278 | C18 dinner | 2 × T2 Spicy Tsukemen (Extra Large); 1 × C1 Deep Fried Chicken (4 pcs); 1 × Chef special | cash 58.63 | 118 | E:food, X:food, X:restaurant, X:customer | PASS |
| 279 | C19 dinner | 1 × Coca-Cola; 1 × Sprite; 1 × C1 Deep Fried Chicken (2 pcs); 1 × Chef special | terminal 19.24 | 119 | E:food, E:drinks, X:food, X:restaurant, X:customer | PASS |
| 280 | C20 dinner | 1 × R3 Kotteri Collagen Ramen (Large); 1 × M1 Mazesoba Dry Noodles (Extra Large); 1 × C1 Deep Fried Chicken (2 pcs); 1 × Coca-Cola; 1 × Chef special | cash 51.55 | 120 | E:food, E:drinks, X:food, X:restaurant, X:customer | PASS |

## 19. Hold two rounds

Staff hold the basket, add fries as round two on the same bill, replay each hold and settle. **Expected:** Each round releases only its items. One order and two paid copies.

| Case | Table and service | Verified final basket | Tender and SGD | Local order | Completed jobs | Result |
|---|---|---|---|---|---|---|
| 281 | C1 dinner | 1 × R3 Kotteri Collagen Ramen (Large, Spring onion); 1 × D1 French Fries | terminal 24.94 | 121 | X:food, E:food, X:restaurant, X:customer | PASS |
| 282 | C2 dinner | 1 × T2 Spicy Tsukemen (Large, Boiled seasoned egg); 1 × Coca-Cola; 1 × D1 French Fries | cash 30.69 | 122 | E:drinks, X:food, E:food, X:restaurant, X:customer | PASS |
| 283 | C3 dinner | 1 × C1 Deep Fried Chicken (4 pcs); 2 × Sprite; 1 × D1 French Fries | terminal 25.89 | 123 | E:food, E:drinks, E:food, X:restaurant, X:customer | PASS |
| 284 | C4 dinner | 1 × M1 Mazesoba Dry Noodles (Large); 1 × C1 Deep Fried Chicken (2 pcs); 1 × D1 French Fries | cash 29.73 | 124 | E:food, X:food, E:food, X:restaurant, X:customer | PASS |
| 285 | C5 dinner | 1 × R3 Kotteri Collagen Ramen (Regular); 1 × T2 Spicy Tsukemen (Large); 1 × Coca-Cola; 1 × D1 French Fries | terminal 44.84 | 125 | E:drinks, X:food, E:food, X:restaurant, X:customer | PASS |
| 286 | C6 dinner | 1 × R3 Kotteri Collagen Ramen (Extra Large, Kimchi); 1 × Sprite; 1 × D1 French Fries | cash 30.69 | 126 | E:drinks, X:food, E:food, X:restaurant, X:customer | PASS |
| 287 | C7 dinner | 1 × M1 Mazesoba Dry Noodles (Large, Spring onion); 1 × Coca-Cola; 1 × D3 Cream Croquette; 1 × D1 French Fries | terminal 39.08 | 127 | E:food, E:drinks, X:food, E:food, X:restaurant, X:customer | PASS |
| 288 | C8 dinner | 2 × T2 Spicy Tsukemen (Extra Large); 1 × C1 Deep Fried Chicken (4 pcs); 1 × D1 French Fries | cash 59.47 | 128 | E:food, X:food, E:food, X:restaurant, X:customer | PASS |
| 289 | C9 dinner | 1 × Coca-Cola; 1 × Sprite; 1 × C1 Deep Fried Chicken (2 pcs); 1 × D1 French Fries | terminal 19.90 | 129 | E:food, E:drinks, E:food, X:restaurant, X:customer | PASS |
| 290 | C10 dinner | 1 × R3 Kotteri Collagen Ramen (Large); 1 × M1 Mazesoba Dry Noodles (Extra Large); 1 × C1 Deep Fried Chicken (2 pcs); 1 × Coca-Cola; 1 × D1 French Fries | cash 52.03 | 130 | E:food, E:drinks, X:food, E:food, X:restaurant, X:customer | PASS |

## 20. Separate staff sale

Leave fries pending at HitPay. Submit and replay an independent staff checkout, then remove the unpaid draft. **Expected:** Only the independent sale releases. Phone order stays unpaid until removal.

| Case | Table and service | Verified final basket | Tender and SGD | Local order | Completed jobs | Result |
|---|---|---|---|---|---|---|
| 291 | C11 lunch | 1 × R3 Kotteri Collagen Ramen (Free Upsize, Spring onion) | terminal 17.74 | 132 | X:food, X:restaurant, X:customer | PASS |
| 292 | C12 lunch | 1 × T2 Spicy Tsukemen (Free Upsize, Boiled seasoned egg); 1 × Coca-Cola | cash 22.54 | 134 | E:drinks, X:food, X:restaurant, X:customer | PASS |
| 293 | C13 lunch | 1 × C1 Deep Fried Chicken (4 pcs); 2 × Sprite | terminal 17.99 | 136 | E:food, E:drinks, X:restaurant, X:customer | PASS |
| 294 | C14 lunch | 1 × M1 Mazesoba Dry Noodles (Free Upsize); 1 × C1 Deep Fried Chicken (2 pcs) | cash 22.54 | 138 | E:food, X:food, X:restaurant, X:customer | PASS |
| 295 | C15 lunch | 1 × R3 Kotteri Collagen Ramen (Regular); 1 × T2 Spicy Tsukemen (Free Upsize); 1 × Coca-Cola | terminal 36.69 | 140 | E:drinks, X:food, X:restaurant, X:customer | PASS |
| 296 | C16 dinner | 1 × R3 Kotteri Collagen Ramen (Extra Large, Kimchi); 1 × Sprite | cash 24.70 | 142 | E:drinks, X:food, X:restaurant, X:customer | PASS |
| 297 | C17 dinner | 1 × M1 Mazesoba Dry Noodles (Large, Spring onion); 1 × Coca-Cola; 1 × D3 Cream Croquette | terminal 33.09 | 144 | E:food, E:drinks, X:food, X:restaurant, X:customer | PASS |
| 298 | C18 dinner | 2 × T2 Spicy Tsukemen (Extra Large); 1 × C1 Deep Fried Chicken (4 pcs) | cash 53.47 | 146 | E:food, X:food, X:restaurant, X:customer | PASS |
| 299 | C19 dinner | 1 × Coca-Cola; 1 × Sprite; 1 × C1 Deep Fried Chicken (2 pcs) | terminal 13.90 | 148 | E:food, E:drinks, X:restaurant, X:customer | PASS |
| 300 | C20 dinner | 1 × R3 Kotteri Collagen Ramen (Large); 1 × M1 Mazesoba Dry Noodles (Extra Large); 1 × C1 Deep Fried Chicken (2 pcs); 1 × Coca-Cola | cash 46.04 | 150 | E:food, E:drinks, X:food, X:restaurant, X:customer | PASS |
