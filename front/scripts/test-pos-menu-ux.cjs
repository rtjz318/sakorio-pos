// Run against the local frontend. All API calls use disposable fixtures; no payment or order is sent.
// Uses an existing Playwright installation (PLAYWRIGHT_MODULE) and optionally CHROME_PATH.
const assert = require('node:assert/strict');
const { chromium } = require(process.env.PLAYWRIGHT_MODULE || 'playwright');

const base = new URL(process.env.BASE_URL || 'http://127.0.0.1:4202');
assert.ok(['localhost', '127.0.0.1'].includes(base.hostname), 'This test is local-only');

const choice = (id, label, required, prices_cents, multi = false) => ({
  id, label, required, multi, type: 'choice', options: { choices: Object.keys(prices_cents), prices_cents, multi },
});
const ramen = { id: 10, name: 'Tonkotsu Ramen', price_cents: 1280, category: 'Ramen', questions: [
  choice(1, 'Noodle size', true, { Regular: 0, Large: 100, 'Extra Large': 200 }),
  choice(2, 'Toppings', false, { Egg: 200, 'Spring onion': 100 }, true),
] };
const chicken = { id: 20, name: 'Deep Fried Chicken (Karaage)', category: 'Deep Fried Menu', price_cents: 600,
  questions: [choice(3, 'Portion', true, { '2 pcs': 0, '4 pcs': 500 })] };
const tea = { id: 30, name: 'Oolong Tea', category: 'Drinks', price_cents: 280 };
const products = [ramen, chicken, tea].map(product => ({ ...product, tenant_id: 3, _source: 'product', is_active: true }));
const settings = { id: 3, name: 'Morinaga QA', currency_code: 'SGD', payment_before_prep: true,
  require_payment_before_prep: true, customer_online_payment_enabled: true, tenant_hitpay_configured: true,
  service_charge_percent: 10, prices_include_tax: false, default_tax_rate_percent: 9 };
const table = { id: 9, name: 'T09', tenant_id: 3, seats: 4, is_active: true, status: 'occupied',
  operational_status: 'occupied', payment_before_prep: true, activated_at: new Date().toISOString() };
const otherTable = { ...table, id: 10, name: 'T10' };
const pendingBill = { id: 41, table_id: 9, status: 'pending', payment_before_prep: true,
  requires_hitpay: true, online_checkout_started: true, total_cents: 719, subtotal_cents: 600,
  created_at: new Date().toISOString(), items: [{ id: 1, product_id: chicken.id, product_name: chicken.name,
    price_cents: 600, quantity: 1, customization_summary: '2 pcs', status: 'pending' }] };

async function pageFor(browser, viewport, pendingOrder = false, onlinePayment = true) {
  const page = await browser.newPage({ viewport });
  page.setDefaultTimeout(8000);
  // Optionally exercise the release bundle without the dev server or live API.
  // Register this first so the per-test API routes below take precedence.
  if (process.env.QA_WEB_ROOT) {
    const path = require('node:path');
    const root = path.resolve(process.env.QA_WEB_ROOT);
    await page.routeWebSocket(/.*/, () => {});
    await page.route('**/*', route => {
      const url = new URL(route.request().url());
      if (url.origin !== base.origin) return route.abort();
      const file = path.resolve(root, path.extname(url.pathname) ? url.pathname.slice(1) : 'index.html');
      return file.startsWith(root + path.sep) && require('node:fs').existsSync(file)
        ? route.fulfill({ path: file }) : route.abort();
    });
  }
  await page.route('**/api/**', async route => {
    const req = route.request();
    const path = new URL(req.url()).pathname.replace(/^\/api/, '');
    let json;
    if (req.method() !== 'GET') return route.fulfill({ status: 405, json: {} });
    if (path === '/users/me') json = { id: 1, tenant_id: 3, role: 'owner', email: 'qa@localhost' };
    else if (path === '/tenant/service-settings' || path === '/tenant/settings') json = settings;
    else if (path === '/tables/with-status') json = [table, otherTable];
    else if (path === '/products') json = products;
    else if (path === '/ws-token') json = {};
    else if (path === '/menu/qa-table/order') json = { order: pendingOrder ? pendingBill : null };
    else if (path === '/menu/qa-table') json = { products, table_is_active: true, table_session_started_at: table.activated_at,
      tenant_id: 3, tenant_name: settings.name, table_name: table.name, tenant_currency_code: 'SGD',
      tenant_payment_before_prep: true, tenant_hitpay_configured: true, tenant_customer_online_payment_enabled: onlinePayment,
      tenant_service_charge_percent: 10, tenant_prices_include_tax: false, tenant_default_tax_rate_percent: 9 };
    else json = [];
    await route.fulfill({ json });
  });
  return page;
}

async function verifyNoodleFeatures(browser, lunch) {
  const page = await pageFor(browser, { width: 390, height: 844 });
  try {
    const names = ['T4 Spicy Mapo Style Tsukemen', 'R6 Special KOTTERI Collagen Ramen',
      'R7 Tonkotsu Shoyu Ramen', 'T1 Tsukemen', 'M1 Mazesoba Dry Noodles', 'R3 KOTTERI Collagen Ramen'];
    const questions = [
      choice(1, 'Noodle size', true, lunch ? { Regular: 0, 'Free Upsize': 0 } : { Regular: 0, Large: 100, 'Extra Large': 200 }),
      choice(2, 'Additional toppings', false, { 'Boiled seasoned egg': 200, 'Spring onion': 100, Kimchi: 200 }, true),
    ];
    await page.route('**/api/menu/qa-table?*', r => r.fulfill({ json: {
      tenant_id: 3, tenant_name: 'Morinaga Ramen Izakaya', table_name: 'QA', table_is_active: true,
      products: names.map((name, id) => ({ ...ramen, name, id: id + 1, tenant_id: 3, questions,
        category: name.startsWith('R') ? 'Ramen' : 'Dry Noodle Menu' })),
    } }));
    await page.goto(new URL('/menu/qa-table?qr_access=local-fixture', base).href);
    await page.locator('.featured-name').first().waitFor();
    assert.deepEqual(await page.locator('.featured-name').allTextContents(), [names[4], names[2], names[5], names[3]]);
    await page.locator('.featured-card .quick-add-btn').first().click();
    const dialog = page.locator('dialog.modifier-dialog');
    for (const option of [lunch ? 'Free Upsize' : 'Extra Large', 'Boiled seasoned egg', 'Spring onion', 'Kimchi']) {
      await dialog.locator('label').filter({ hasText: option }).click();
    }
    await dialog.locator('.modifier-add').filter({ hasText: lunch ? '17.80' : '19.80' }).click();
    await dialog.waitFor({ state: 'hidden' });
    console.log('PASS featured noodle order and dry toppings:', lunch ? 'lunch' : 'dinner');
  } finally { await page.close(); }
}

async function verifyDrinkOrder(browser, lunch) {
  const page = await pageFor(browser, { width: 1024, height: 700 });
  try {
    const drinks = [
      ['Chita Highball', 'Whisky', 1300],
      ['Calpis', 'Soft Drinks', 380],
      ['Asahi', 'Beer', 900],
      ['Oolong Tea', 'Soft Drinks', 280],
      ['Ayataka', 'Soft Drinks', 280],
    ].map(([name, subcategory, price_cents], index) => ({
      id: 40 + index, name, subcategory, category: 'Drinks', tenant_id: 3, price_cents,
      effective_price_cents: lunch && price_cents <= 1100 ? (price_cents < 900 ? 200 : 780) : price_cents,
      regular_price_cents: price_cents,
    }));
    const expected = ['Ayataka', 'Oolong Tea', 'Calpis', 'Asahi', 'Chita Highball'];
    const customer = drinks.map(p => ({ ...p, price_cents: p.effective_price_cents,
      price_formatted: (p.effective_price_cents / 100).toFixed(2) }));
    await page.route('**/api/products', r => r.fulfill({ json: [ramen, ...drinks, chicken].map(p => ({ ...p, tenant_id: 3 })) }));
    await page.route('**/api/menu/qa-table?*', r => r.fulfill({ json: {
      tenant_id: 3, tenant_name: settings.name, table_name: table.name, table_is_active: true,
      products: [ramen, ...customer, chicken], tenant_currency_code: 'SGD',
    } }));
    await page.route('**/api/public/tenants/3', r => r.fulfill({ json: settings }));
    await page.route('**/api/public/tenants/3/menu*', r => r.fulfill({ json: {
      tenant_id: 3, tenant_name: settings.name, currency: 'SGD', categories: [
        { id: 'beer', name: 'Beer', products: [customer[2]] },
        { id: 'ramen', name: 'Ramen', products: [ramen] },
        { id: 'soft-drinks', name: 'Soft Drinks', products: customer.filter(p => p.subcategory === 'Soft Drinks') },
        { id: 'whisky', name: 'Whisky', products: [customer[0]] },
      ],
    } }));
    const checkList = async selector => {
      const names = page.locator(selector);
      await names.nth(expected.length - 1).waitFor();
      assert.deepEqual(await names.allTextContents(), expected, selector);
    };
    await page.goto(new URL('/pos', base).href);
    await page.locator('.table-card-main').filter({ hasText: 'T09' }).click();
    await page.locator('.pos-service-categories button').filter({ hasText: 'Drinks' }).click();
    await page.locator('.pos-service-product-copy strong').filter({ hasText: ramen.name }).waitFor({ state: 'detached' });
    await checkList('.pos-service-product-copy strong');
    await page.goto(new URL('/products', base).href);
    await page.getByRole('button', { name: 'Drinks', exact: true }).click();
    await page.locator('tbody tr').filter({ hasText: ramen.name }).waitFor({ state: 'detached' });
    await checkList('tbody tr td:nth-child(2) > div');
    await page.route('**/api/floors', r => r.fulfill({ json: [{ id: 1, name: 'Main' }] }));
    await page.route('**/api/tables/with-status', r => r.fulfill({ json: [{ ...table, floor_id: 1 }] }));
    await page.goto(new URL('/tables', base).href);
    await page.getByRole('button', { name: 'Start order', exact: true }).click();
    await page.locator('.quick-categories button').filter({ hasText: 'Drinks' }).click();
    await page.locator('.quick-product-copy strong').filter({ hasText: ramen.name }).waitFor({ state: 'detached' });
    await checkList('.quick-product-copy strong');
    await page.setViewportSize({ width: 390, height: 844 });
    await page.goto(new URL('/menu/qa-table?qr_access=local-fixture', base).href);
    await checkList('.menu-category-section[aria-label="Drinks"] .product-name');
    await page.locator('button.category-chip').filter({ hasText: 'Drinks' }).click();
    await page.locator('.menu-category-section[aria-label="Ramen"]').waitFor({ state: 'detached' });
    await checkList('.product-card .product-name');
    await page.goto(new URL('/public-menu/3', base).href);
    await checkList('#public-menu-cat-panel-drinks .public-menu-product-name');
    assert.deepEqual(await page.locator('#public-menu-cat-panel-ramen .public-menu-product-name').allTextContents(), [ramen.name]);
    console.log('PASS cheapest drinks first: POS, Products, Tables, QR, public menu, ' + (lunch ? 'lunch' : 'dinner'));
  } finally { await page.close(); }
}

async function verifyStaff(browser, viewport) {
  const page = await pageFor(browser, viewport);
  await page.goto(new URL('/pos', base).href);
  const overlay = page.locator('vite-error-overlay');
  if (await overlay.count()) throw new Error(`Local Angular overlay: ${await overlay.innerText()}`);
  await page.locator('.table-card-main').filter({ hasText: 'T09' }).click();
  const drawer = page.locator('.pos-service-drawer');
  const cart = drawer.getByRole('complementary', { name: 'Cart' });
  const menu = drawer.locator('.pos-service-menu-pane');
  await menu.getByRole('button', { name: /Oolong Tea/ }).click();
  await menu.getByRole('button', { name: /Tonkotsu Ramen/ }).click();
  const modifier = page.getByRole('dialog', { name: 'Product options' });
  await modifier.getByRole('button', { name: 'Regular' }).click();
  await modifier.getByRole('button', { name: /Add to (ticket|order)/ }).click();
  if (viewport.width > 680) await cart.getByText('Tonkotsu Ramen').waitFor();
  await drawer.getByRole('button', { name: /^Cart 2$/ }).click();
  await cart.getByText('Tonkotsu Ramen').waitFor();
  assert.ok(await cart.getByText('Regular').isVisible());
  const row = cart.locator('article').filter({ hasText: 'Tonkotsu Ramen' });
  await row.getByRole('textbox', { name: 'Kitchen note' }).fill('No chilli');
  await row.getByRole('button', { name: 'Add one Tonkotsu Ramen' }).click();
  await drawer.getByRole('button', { name: /^Cart 3$/ }).waitFor();
  const layout = await cart.locator('.pos-service-cart-lines').evaluate(el => ({
    height: el.clientHeight, width: el.clientWidth, scrollWidth: el.scrollWidth,
  }));
  assert.ok(layout.height >= 100 && layout.scrollWidth <= layout.width + 1, JSON.stringify(layout));
  assert.equal(await drawer.getByText(/Tap menu items on the left|Launch guardrail/).count(), 0);
  await cart.getByRole('button', { name: /Review bill and pay/ }).click();
  await drawer.getByText('Bill breakdown').waitFor();
  assert.ok(await drawer.getByText(/GST \(9%\)/).isVisible());
  assert.equal(await drawer.getByRole('button', { name: 'Send order to kitchen' }).count(), 0);
  await drawer.getByRole('button', { name: /^Cart 3$/ }).click();
  assert.equal(await row.getByRole('textbox', { name: 'Kitchen note' }).inputValue(), 'No chilli');
  await drawer.getByRole('button', { name: /^Orders/ }).click();
  await drawer.getByRole('button', { name: /^History/ }).click();
  await drawer.getByRole('button', { name: /^Add items$/ }).click();
  await menu.getByRole('button', { name: /Oolong Tea/ }).waitFor();
  console.log(`PASS UX-S01–S03 staff ${viewport.width}×${viewport.height}: menu, cart, options, notes, quantity, bill breakdown, orders and history`);
  await page.close();
}

async function verifyCustomer(browser, viewport) {
  const page = await pageFor(browser, viewport);
  await page.goto(new URL('/menu/qa-table?qr_access=local-fixture', base).href);
  const add = product => page.getByRole('button', { name: `Add ${product.name} to cart`, exact: true }).first().click();
  await page.getByRole('heading', { name: 'Ramen', exact: true }).waitFor();
  await page.getByRole('heading', { name: 'Deep Fried Menu', exact: true }).waitFor();
  const search = page.getByRole('searchbox', { name: 'Search menu' });
  await search.fill('Karaage');
  await page.getByRole('heading', { name: 'Ramen', exact: true }).waitFor({ state: 'hidden' });
  await page.getByRole('search').getByRole('button', { name: 'Clear' }).click();
  await page.getByRole('heading', { name: 'Ramen', exact: true }).waitFor();
  await add(ramen);
  const dialog = page.locator('dialog.modifier-dialog');
  await dialog.waitFor();
  assert.equal(await dialog.locator('select').count(), 0);
  await dialog.getByRole('button', { name: /Add to cart/ }).click();
  await dialog.getByRole('alert').waitFor();
  await dialog.getByText('Extra Large', { exact: true }).click();
  await dialog.getByText('Egg', { exact: true }).click();
  await dialog.locator('.modifier-add').getByText(/16\.80/).waitFor();
  assert.match(await dialog.locator('.modifier-add').innerText(), /16\.80/);
  await dialog.locator('.modifier-add').click();
  await dialog.waitFor({ state: 'detached' });
  await add(chicken);
  const small = dialog.locator('label').filter({ hasText: '2 pcs' });
  const large = dialog.locator('label').filter({ hasText: '4 pcs' });
  assert.match(await small.innerText(), /6\.00/);
  assert.match(await large.innerText(), /11\.00/);
  await small.click();
  await page.keyboard.press('Escape');
  await dialog.waitFor({ state: 'detached' });
  await add(chicken);
  assert.equal(await small.locator('input').isChecked(), false);
  await large.click();
  assert.equal(await large.locator('input').isChecked(), true);
  await dialog.locator('.modifier-add').click();
  await dialog.waitFor({ state: 'detached' });
  await page.getByRole('button', { name: 'Review current cart' }).click();
  const cart = page.locator('.cart-expanded-content');
  await cart.waitFor();
  assert.match(await cart.innerText(), /Extra Large/);
  assert.match(await cart.innerText(), /4 pcs/);
  assert.match(await cart.innerText(), /33\.33/);
  assert.ok(await cart.getByRole('button', { name: 'Pay with HitPay' }).isVisible());
  assert.equal(await cart.getByText(/Pay at (cashier|counter|terminal)/i).count(), 0);
  assert.equal(await page.getByRole('region', { name: 'Your orders' }).count(), 0);
  console.log(`PASS UX-C01–C04 customer ${viewport.width}×${viewport.height}: required options, noodle/topping price, 2/4-piece portions, cart totals, HitPay-only action`);
  await page.close();
}

async function verifyPendingCustomerOrder(browser) {
  const page = await pageFor(browser, { width: 390, height: 844 }, true);
  await page.goto(new URL('/menu/qa-table?qr_access=local-fixture', base).href);
  const tracker = page.getByRole('region', { name: 'Your orders' });
  const disclosure = tracker.getByRole('button', { name: /41/ });
  await disclosure.waitFor();
  await tracker.getByRole('button', { name: 'Pay with HitPay' }).waitFor();
  await disclosure.focus();
  await page.keyboard.press('Enter');
  await tracker.getByRole('button', { name: 'Pay with HitPay' }).waitFor({ state: 'hidden' });
  await page.keyboard.press('Enter');
  let attempts = 0;
  await page.route('**/api/orders/41/create-hitpay-payment-request?*', async route => {
    assert.equal(route.request().method(), 'POST');
    attempts++;
    if (attempts === 1) return route.fulfill({ status: 409, json: { detail: {
      code: 'HITPAY_PAYMENT_REVIEW', message: 'Please don’t pay again. Ask staff to check HitPay.',
    } } });
    return route.fulfill({ json: { status: 'paid', order_id: 41 } });
  });
  await tracker.getByRole('button', { name: 'Pay with HitPay' }).click();
  const payment = page.locator('.payment-options-sheet');
  const pay = payment.getByRole('button', { name: /Pay with HitPay/ });
  await payment.getByRole('alert').filter({ hasText: 'Ask staff to check HitPay' }).waitFor();
  await pay.click();
  await page.getByRole('status').filter({ hasText: /Paid.*41/s }).waitFor();
  assert.equal(attempts, 2);
  console.log('PASS UX-C05 customer: accessible summary, payment review message, verified recovery without redirect');
  await page.close();
}

async function verifyReceiptFilters(browser) {
  const page = await pageFor(browser, { width: 1024, height: 768 });
  const paid = { ...pendingBill, table_name: 'T09', status: 'paid', receipt_status: 'paid',
    paid_at: '2026-12-15T16:05:00Z', created_at: '2026-12-15T16:01:00Z', payment_method: 'cash' };
  const rows = [paid, { ...paid, id: 42, total_cents: 600, payment_method: 'hitpay' },
    { ...pendingBill, id: 43, table_name: 'T10', created_at: '2026-12-15T15:59:59Z', receipt_status: 'open' }];
  await page.route('**/api/orders?*', route => route.fulfill({ json: rows }));
  await page.route('**/api/tenant/service-settings', route => route.fulfill({ json: { ...settings, timezone: 'Asia/Singapore' } }));
  await page.goto(new URL('/staff/receipts', base).href);
  const search = page.getByTestId('receipt-search');
  const check = async (query, count, total, id) => {
    await search.fill(query);
    await page.waitForFunction(([n, amount, code]) =>
      document.querySelectorAll('.receipt-row').length === n &&
      document.querySelector('.summary-grid article:last-child strong')?.innerText.includes(amount) &&
      document.querySelector('.receipt-detail')?.innerText.includes(code),
      [count, total, id]);
  };
  await check('', 3, '13.19', '000041');
  assert.equal(await page.getByText('Clear unpaid order').count(), 0);
  await check('T09', 2, '13.19', '000041');
  await check('2026-12-16', 2, '13.19', '000041');
  await check('#42', 1, '6.00', '000042');
  await check('T10', 1, '0.00', '000043');
  let cleared = false;
  await page.route('**/api/orders/43/clear-unpaid', route => {
    assert.deepEqual(route.request().postDataJSON(), { reason: 'Abandoned order', expected_item_ids: [1] });
    cleared = true;
    rows.pop();
    return route.fulfill({ json: { order_cancelled: true } });
  });
  await page.getByRole('button', { name: 'Clear unpaid order' }).click();
  const modal = page.getByRole('dialog');
  await modal.locator('textarea').fill('Abandoned order');
  await modal.getByRole('button', { name: 'Clear unpaid order' }).click();
  await page.locator('.receipt-row').waitFor({ state: 'detached' });
  assert.equal(cleared, true);
  console.log('PASS receipt search, matching detail, Singapore dates and paid-only collection');
  await page.close();
}

async function verifyMobileCartPage(browser) {
  const page = await pageFor(browser, { width: 360, height: 740 });
  const drinks = Array.from({ length: 12 }, (_, index) => ({
    ...products[2], id: 100 + index, name: `Tea ${index + 1} — house blend with roasted barley`,
  }));
  await page.route('**/api/menu/qa-table?*', route => route.fulfill({ json: {
    products: drinks, table_is_active: true, tenant_id: 3, tenant_name: settings.name,
    table_name: table.name, tenant_currency_code: 'SGD', tenant_payment_before_prep: true,
    tenant_hitpay_configured: true, tenant_customer_online_payment_enabled: true,
  } }));
  await page.goto(new URL('/menu/qa-table?qr_access=local-fixture', base).href);
  for (const drink of drinks) {
    await page.getByRole('button', { name: `Add ${drink.name} to cart`, exact: true }).first().click();
  }
  const menuScroll = await page.evaluate(() => scrollY);
  assert.ok(menuScroll > 0);
  const shortcut = page.getByRole('button', { name: 'Review current cart' });
  await shortcut.click();
  const cart = page.getByRole('region', { name: 'Current cart' });
  await page.waitForFunction(() => document.activeElement?.matches('.cart-review-header h1') && scrollY === 0);
  assert.equal(await page.getByRole('searchbox', { name: 'Search menu' }).count(), 0);
  assert.equal(await cart.locator('.cart-item-card').count(), drinks.length);
  const metrics = await cart.locator('.cart-items-list').evaluate(list => ({
    listHeight: list.clientHeight,
    listScrollHeight: list.scrollHeight,
    listOverflow: getComputedStyle(list).overflowY,
    cartOverflow: getComputedStyle(list.closest('.cart-sheet')).overflowY,
    pageHeight: document.documentElement.scrollHeight,
    pageWidth: document.documentElement.scrollWidth,
  }));
  assert.equal(metrics.listHeight, metrics.listScrollHeight);
  assert.equal(metrics.listOverflow, 'visible');
  assert.equal(metrics.cartOverflow, 'visible');
  assert.ok(metrics.pageHeight > 740 && metrics.pageWidth === 360, JSON.stringify(metrics));
  const last = cart.locator('.cart-item-card').last();
  assert.equal(await last.getByRole('textbox').count(), 0);
  await last.scrollIntoViewIfNeeded();
  assert.ok(await page.evaluate(() => scrollY > 0));
  await cart.getByRole('button', { name: 'Pay with HitPay' }).scrollIntoViewIfNeeded();
  assert.equal(await cart.getByRole('button', { name: 'Pay with HitPay' }).isVisible(), true);
  await page.keyboard.press('Escape');
  await shortcut.waitFor();
  await page.waitForFunction(y => Math.abs(scrollY - y) <= 2, menuScroll);
  await shortcut.click();
  assert.equal(await last.getByRole('textbox').count(), 0);
  for (const drink of drinks) await cart.getByRole('button', { name: `Remove one ${drink.name}` }).click();
  await cart.waitFor({ state: 'detached' });
  await page.getByRole('searchbox', { name: 'Search menu' }).waitFor();
  console.log('PASS UX-C13 mobile: one page scroll for a long cart, totals and checkout reachable, no customer remarks, return keeps menu position');
  await page.close();
}

async function verifyFreshCustomerCheckout(browser) {
  const page = await pageFor(browser, { width: 390, height: 844 });
  let draft = null;
  let creates = 0;
  let linkRequests = 0;
  const hosted = new URL('/qa-hitpay/checkout/41', base).href;
  await page.route('**/api/menu/qa-table/order?*', async route => {
    if (route.request().method() === 'GET') return route.fulfill({ json: { order: draft } });
    await route.fallback();
  });
  await page.route('**/api/menu/qa-table/order', async route => {
    assert.equal(route.request().method(), 'POST');
    creates++;
    const payload = route.request().postDataJSON();
    assert.equal(payload.items[0].product_id, tea.id);
    assert.equal(payload.items[0].quantity, 1);
    assert.equal(payload.table_session_started_at, table.activated_at);
    assert.ok(payload.idempotency_key);
    draft = { ...pendingBill, online_checkout_started: false };
    return route.fulfill({ json: { order_id: 41, payment_before_prep: true } });
  });
  await page.route('**/api/orders/41/create-hitpay-payment-request?*', async route => {
    linkRequests++;
    draft = pendingBill;
    return route.fulfill({ json: { status: 'payable', checkout_url: hosted, order_id: 41 } });
  });
  await page.route(hosted, route => route.fulfill({ contentType: 'text/html', body: '<h1>Simulated hosted checkout</h1>' }));
  await page.goto(new URL('/menu/qa-table?qr_access=local-fixture', base).href);
  await page.getByRole('button', { name: `Add ${tea.name} to cart`, exact: true }).first().click();
  await page.getByRole('button', { name: 'Review current cart' }).click();
  await page.locator('.cart-expanded-content').getByRole('button', { name: 'Pay with HitPay' }).click();
  await page.getByRole('heading', { name: 'Simulated hosted checkout' }).waitFor();
  assert.equal(creates, 1);
  assert.equal(linkRequests, 1);
  console.log('PASS UX-C06 customer: fresh cart submits one draft and opens hosted checkout');
  await page.close();
}

async function verifyCounterCheckout(browser, loseResponse = false) {
  const page = await pageFor(browser, { width: 390, height: 844 }, false, false);
  let draft = null;
  let counterRequests = 0;
  let hitPayRequests = 0;
  const submissions = [];
  await page.route('**/api/menu/qa-table/order?*', route => route.fulfill({ json: { order: draft } }));
  await page.route('**/api/menu/qa-table/order', route => {
    assert.equal(route.request().method(), 'POST');
    submissions.push(route.request().postDataJSON());
    draft = { ...pendingBill, online_checkout_started: false };
    if (loseResponse && submissions.length === 1) return route.abort('connectionreset');
    return route.fulfill({ json: { order_id: 41, payment_before_prep: true } });
  });
  await page.route('**/api/menu/qa-table/order/41/request-payment', route => {
    counterRequests++;
    assert.equal(route.request().postDataJSON().payment_method, 'card_terminal');
    draft = null; // Released counter rounds are no longer editable guest drafts.
    return route.fulfill({ json: { status: 'payment_requested', order_id: 41 } });
  });
  await page.route('**/api/orders/41/create-hitpay-payment-request?*', route => {
    hitPayRequests++;
    return route.fulfill({ status: 409, json: {} });
  });
  await page.goto(new URL('/menu/qa-table?qr_access=local-fixture', base).href);
  await page.getByRole('button', { name: `Add ${tea.name} to cart`, exact: true }).first().click();
  await page.getByRole('button', { name: 'Review current cart' }).click();
  await page.locator('.cart-expanded-content').getByRole('button', { name: 'Pay at counter' }).click();
  await page.getByText('Your order has been sent to the kitchen. Please pay at the counter.').waitFor();
  await page.getByRole('button', { name: 'Done', exact: true }).click();
  await page.getByRole('button', { name: `Add ${tea.name} to cart`, exact: true }).first().click();
  await page.getByRole('button', { name: 'Review current cart' }).click();
  assert.ok(await page.locator('.cart-expanded-content').getByRole('button', { name: 'Pay at counter' }).isEnabled());
  assert.equal(counterRequests, 1);
  assert.equal(hitPayRequests, 0);
  assert.equal(submissions.length, loseResponse ? 2 : 1);
  assert.ok(submissions[0].idempotency_key);
  if (loseResponse) assert.deepEqual(submissions[0], submissions[1]);
  console.log('PASS counter checkout: one bill request, lost response recovery =', loseResponse);
  await page.close();
}

async function verifyDelayedHitPay(browser) {
  const page = await pageFor(browser, { width: 390, height: 844 });
  const reads = [];
  let confirms = 0;
  let creations = 0;
  await page.route('**/api/orders/424/create-hitpay-payment-request*', route => {
    creations++;
    return route.abort();
  });
  await page.route('**/api/orders/424/confirm-hitpay-payment?*', route => {
    confirms++;
    return route.fulfill({ status: 409, json: { detail: { code: 'HITPAY_PENDING' } } });
  });
  await page.route('**/api/orders/424/hitpay-status?*', route => {
    const req = route.request();
    assert.equal(req.method(), 'GET');
    assert.equal(new URL(req.url()).searchParams.get('checkout'), 'pos-order-424');
    reads.push(Date.now());
    if (reads.length === 2) return route.fulfill({ status: 502, json: {} });
    return route.fulfill({ json: { order_id: 424, status: reads.length >= 4 ? 'paid' : 'pending' } });
  });
  await page.goto(new URL('/menu/qa-table/payment-success?order_id=424&checkout=pos-order-424&status=completed', base).href);
  await page.getByText(/Please do not pay again/).waitFor();
  await page.getByRole('heading', { name: 'Payment successful' }).waitFor();
  await page.waitForTimeout(1250);
  assert.equal(confirms, 1);
  assert.equal(creations, 0);
  assert.equal(reads.length, 4);
  const gaps = reads.slice(1).map((t, i) => t - reads[i]);
  assert.ok(gaps.every(ms => ms > 750 && ms < 1500), JSON.stringify(gaps));
  console.log('PASS delayed HitPay: pending, outage, recovery, no new link, checks stopped; intervals (ms)', gaps);
  await page.close();
}

async function verifyCustomerEditsUnpaidOrder(browser) {
  const page = await pageFor(browser, { width: 390, height: 844 }, true);
  let draft = { ...pendingBill, total_cents: 1055, subtotal_cents: 880, online_checkout_started: false, items: [...pendingBill.items,
    { id: 2, product_id: tea.id, product_name: tea.name, price_cents: tea.price_cents, quantity: 1, status: 'pending' }] };
  let removed = 0;
  let checkouts = 0;
  const original = new URL('/qa-hitpay/original-checkout', base).href;
  const revised = new URL('/qa-hitpay/revised-checkout', base).href;
  await page.route('**/api/menu/qa-table/order?*', route => route.fulfill({ json: { order: draft } }));
  await page.route('**/api/orders/41/create-hitpay-payment-request?*', route => {
    checkouts++;
    assert.equal(draft.total_cents, checkouts === 1 ? 1055 : 719);
    draft = { ...draft, online_checkout_started: true };
    return route.fulfill({ json: { status: 'payable', checkout_url: checkouts === 1 ? original : revised, order_id: 41 } });
  });
  await page.route(original, route => route.fulfill({ contentType: 'text/html', body: '<h1>Original hosted checkout</h1>' }));
  await page.route(revised, route => route.fulfill({ contentType: 'text/html', body: '<h1>Revised hosted checkout</h1>' }));
  await page.route('**/api/orders/41/confirm-hitpay-payment?*', route => {
    assert.equal(new URL(route.request().url()).searchParams.get('checkout'), 'old-attempt');
    return route.fulfill({ status: 409, json: { detail: 'This checkout was replaced. Return to your order for the latest payment status.' } });
  });
  await page.route('**/api/menu/qa-table/order/41/items/2?*', route => {
    assert.equal(route.request().method(), 'DELETE');
    assert.equal(new URL(route.request().url()).searchParams.get('qr_access'), 'local-fixture');
    removed++;
    draft = { ...pendingBill, online_checkout_started: false };
    return route.fulfill({ json: { status: 'item_removed', order_id: 41, items_remaining: 1 } });
  });
  await page.goto(new URL('/menu/qa-table?qr_access=local-fixture', base).href);
  const tracker = page.getByRole('region', { name: 'Your orders' });
  await tracker.getByRole('button', { name: 'Pay with HitPay' }).click();
  await page.getByRole('heading', { name: 'Original hosted checkout' }).waitFor();
  await page.goBack();
  await tracker.locator('.order-item-row').filter({ hasText: tea.name }).getByRole('button', { name: 'Remove item' }).click();
  await tracker.locator('.order-item-row').filter({ hasText: tea.name }).waitFor({ state: 'detached' });
  assert.equal(removed, 1);
  await tracker.locator('.order-item-row').filter({ hasText: chicken.name }).waitFor();
  await tracker.getByRole('button', { name: 'Pay with HitPay' }).click();
  await page.getByRole('heading', { name: 'Revised hosted checkout' }).waitFor();
  assert.equal(checkouts, 2);
  await page.goto(new URL('/menu/qa-table/payment-success?order_id=41&checkout=old-attempt', base).href);
  await page.getByText('This checkout was replaced.', { exact: false }).waitFor();
  console.log('PASS UX-C11 customer: HitPay → Back → remove one item → pay revised total; stale return cannot confirm');
  await page.close();
}

async function verifyCustomerCancellation(browser) {
  const page = await pageFor(browser, { width: 390, height: 844 }, true);
  const orderPath = '**/api/menu/qa-table/order';
  let draft = pendingBill;
  let attempts = 0;
  page.on('dialog', dialog => dialog.accept());
  await page.route(`${orderPath}?*`, route => route.fulfill({ json: { order: draft } }));
  await page.route(`${orderPath}/41?*`, route => {
    assert.equal(route.request().method(), 'DELETE');
    attempts++;
    draft = null;
    return route.fulfill({ json: { status: 'order_cancelled', order_id: 41 } });
  });
  await page.goto(new URL('/menu/qa-table?qr_access=local-fixture', base).href);
  const tracker = page.getByRole('region', { name: 'Your orders' });
  const cancel = tracker.getByRole('button', { name: 'Cancel', exact: true });
  await cancel.click();
  await tracker.waitFor({ state: 'detached' });
  assert.equal(attempts, 1);
  assert.equal(await page.getByText('Ask staff to check HitPay', { exact: false }).count(), 0);
  console.log('PASS UX-C12 customer: one cancellation clears an unpaid HitPay order without a staff step');
  await page.close();
}

async function verifyUnavailableCustomerTable(browser) {
  const page = await pageFor(browser, { width: 390, height: 844 });
  let closed = true;
  await page.route('**/api/menu/qa-table?*', route => route.fulfill({
    status: closed ? 403 : 404,
    json: closed ? { detail: { code: 'TABLE_CLOSED', table_name: 'T09', tenant_name: settings.name } } : {},
  }));
  const menuUrl = new URL('/menu/qa-table?qr_access=local-fixture', base).href;
  await page.goto(menuUrl);
  await page.getByText(/table (is )?closed|table.*not accepting orders/i).first().waitFor();
  assert.equal(await page.locator('.add-to-cart-btn').count(), 0);
  closed = false;
  await page.reload();
  await page.getByRole('heading', { name: 'Menu link not available' }).waitFor();
  assert.equal(await page.locator('.add-to-cart-btn').count(), 0);
  console.log('PASS UX-C01 customer: closed and invalid QR states never expose ordering controls');
  await page.close();
}

async function verifyStaffPaymentReturn(browser) {
  const page = await pageFor(browser, { width: 1024, height: 600 });
  let confirmationCalls = 0;
  let retries = 0;
  let settleCalls = 0;
  let verified = false;
  let releaseConfirmation;
  const confirmationGate = new Promise(resolve => { releaseConfirmation = resolve; });
  const context = page.context();
  const hosted = new URL('/qa-hitpay/reopen/41', base).href;
  await context.route(hosted, route => route.fulfill({ contentType: 'text/html', body: '<h1>Original HitPay link</h1>' }));
  await page.route('**/api/tables/with-status', route => route.fulfill({ json: [{ ...table, active_order_id: 41 }, otherTable] }));
  await page.route('**/api/orders', route => route.fulfill({ json: [verified
    ? { ...pendingBill, status: 'paid', payment_method: 'hitpay', paid_at: new Date().toISOString() }
    : pendingBill] }));
  await page.route('**/api/tables/9/staff-menu-token', route => route.fulfill({ json: { token: 'fixture', table_token: 'qa-table' } }));
  await page.route('**/api/orders/41/mark-paid', route => { settleCalls++; return route.fulfill({ status: 409, json: {} }); });
  await page.route('**/api/orders/41/confirm-hitpay-payment?*', async route => {
    confirmationCalls++;
    await confirmationGate;
    if (confirmationCalls === 2) {
      verified = true;
      return route.fulfill({ json: { status: 'paid', order_id: 41 } });
    }
    return route.fulfill({ status: 409, json: { detail: 'HitPay has not confirmed payment.' } });
  });
  await page.route('**/api/orders/41/create-hitpay-payment-request?*', async route => {
    assert.equal(route.request().postDataJSON().check_only, undefined);
    retries++;
    return retries === 1
      ? route.fulfill({ status: 409, json: { detail: 'HitPay payment not confirmed.' } })
      : route.fulfill({ json: { status: 'payable', checkout_url: hosted, order_id: 41 } });
  });
  await page.goto(new URL('/pos?tableId=9&orderId=41&paymentReturn=hitpay&status=pending', base).href);
  const drawer = page.locator('.pos-service-drawer');
  const retry = drawer.getByRole('button', { name: /Reopen HitPay link/ });
  await retry.waitFor();
  assert.equal(confirmationCalls, 0);
  assert.equal(await drawer.getByText(/HitPay needs attention|Do not close the table/).count(), 0);
  assert.equal(await drawer.getByRole('button', { name: /Check HitPay status|Counter cash|Close table/ }).count(), 0);
  await drawer.getByRole('button', { name: 'Use terminal instead' }).waitFor();
  await retry.click();
  await drawer.getByRole('alert').filter({ hasText: 'HitPay payment not confirmed' }).waitFor();
  await drawer.getByRole('button', { name: 'Back to tables' }).click();
  await drawer.waitFor({ state: 'detached' });
  await page.locator('.table-card-main').filter({ hasText: 'T10' }).click();
  await drawer.getByRole('heading', { name: 'T10' }).waitFor();
  await drawer.locator('.pos-service-menu-pane').getByRole('button', { name: /Oolong Tea/ }).click();
  await drawer.getByRole('button', { name: /^Cart 1$/ }).waitFor();
  await drawer.getByRole('button', { name: 'Back to tables' }).click();
  await drawer.waitFor({ state: 'detached' });
  await page.locator('.table-card-main').filter({ hasText: 'T09' }).click();
  // Reopening a table with a pending phone order starts on the separate staff cart.
  await drawer.getByRole('button', { name: /^Bill \/ Pay/ }).click();
  await retry.waitFor();
  assert.equal(await drawer.getByRole('button', { name: /^Cart 1$/ }).count(), 0);
  const popup = page.waitForEvent('popup');
  await retry.click();
  const hostedPage = await popup;
  await hostedPage.getByRole('heading', { name: 'Original HitPay link' }).waitFor();
  await hostedPage.close();
  await drawer.getByRole('button', { name: 'Back to tables' }).click();
  await drawer.waitFor({ state: 'detached' });
  await page.locator('.table-card-main').filter({ hasText: 'T10' }).click();
  await drawer.getByRole('button', { name: /^Cart 1$/ }).waitFor();
  assert.equal(settleCalls, 0);
  assert.equal(retries, 2);
  console.log('PASS UX-S04–S06 staff: pending return, optional retry, table switch, original link, preserved table-specific cart');

  await page.goto(new URL('/pos?tableId=9&orderId=41&paymentReturn=hitpay&status=completed', base).href);
  await retry.waitFor();
  await drawer.getByRole('button', { name: 'Back to tables' }).click();
  await drawer.waitFor({ state: 'detached' });
  await page.waitForFunction(() => !new URL(location.href).searchParams.has('tableId'));
  assert.equal(confirmationCalls, 1);
  const confirmationFinished = page.waitForResponse(response => response.url().includes('confirm-hitpay-payment'));
  releaseConfirmation();
  await confirmationFinished;
  assert.equal(await drawer.count(), 0);
  console.log('PASS UX-S07 staff: in-flight confirmation does not lock navigation or reopen the table');

  await page.reload();
  await page.goto(new URL('/pos?tableId=9&orderId=41&paymentReturn=hitpay&status=completed', base).href);
  await drawer.getByText(/HitPay (payment )?(confirmed|completed)/i).first().waitFor();
  assert.equal(await retry.count(), 0);
  assert.equal(confirmationCalls, 2);
  assert.equal(settleCalls, 0);
  console.log('PASS UX-S07 staff: verified confirmation shows paid outcome and removes retry without a manual tender');
  await page.close();
}

async function verifyStaffUnpaidRemoval(browser) {
  const page = await pageFor(browser, { width: 1024, height: 768 });
  let bill = { ...pendingBill, table_name: table.name, requires_hitpay: false, online_checkout_started: false,
    prep_released_at: new Date().toISOString(), counter_payment_requested: true, total_cents: 1055,
    items: [...pendingBill.items, { id: 2, product_name: tea.name, quantity: 1, price_cents: 280 }] };
  const calls = [];
  await page.route('**/api/tables/with-status', route => route.fulfill({ json: [{
    ...table, active_order_id: bill?.id ?? null, always_open: true,
  }] }));
  await page.route('**/api/orders', route => route.fulfill({ json: bill ? [bill] : [] }));
  await page.route('**/api/orders/41/items/2?*', route => {
    calls.push([route.request().method(), new URL(route.request().url()).searchParams.get('reason')]);
    bill = { ...bill, items: bill.items.slice(0, 1), total_cents: 719 };
    return route.fulfill({ json: { order_cancelled: false, new_total_cents: 719 } });
  });
  await page.route('**/api/orders/41/clear-unpaid', route => {
    calls.push([route.request().method(), route.request().postDataJSON()]);
    bill = null;
    return route.fulfill({ json: { order_cancelled: true, new_total_cents: 0 } });
  });
  await page.goto(new URL('/pos?tableId=9&orderId=41', base).href);
  const drawer = page.locator('.pos-service-drawer');
  await drawer.waitFor();
  await drawer.getByRole('button', { name: /^Cart/ }).click();
  const remove = drawer.locator('.pos-service-cart-line').filter({ hasText: tea.name }).getByText('Remove');
  await remove.click();
  const dialog = page.locator('.modal-card:visible');
  await dialog.getByText('Cancel').click();
  assert.equal(calls.length, 0);
  await remove.click();
  await dialog.getByLabel('Removal reason').fill('No tea');
  await dialog.getByRole('button', { name: 'Remove item' }).click();
  await remove.waitFor({ state: 'detached' });
  await drawer.locator('.pos-service-live-bill').getByText(/7\.19/).waitFor();
  await drawer.getByText('Clear unpaid order').click();
  await dialog.getByLabel('Removal reason').fill('Guest left');
  await dialog.getByRole('button', { name: 'Clear unpaid order' }).click();
  await drawer.getByText('Clear unpaid order').waitFor({ state: 'detached' });
  assert.deepEqual(calls, [['DELETE', 'No tea'], ['POST', { reason: 'Guest left', expected_item_ids: [1] }]]);
  await page.close();
  console.log('PASS staff tablet: cancel dialog, remove one released item, reprice bill, clear remainder');
}

async function verifyStaffTerminalAndNavigation(browser, loseReply = false, offline = false) {
  const page = await pageFor(browser, { width: 390, height: 844 });
  let bill = pendingBill;
  let active = true;
  let terminalAttempts = 0;
  let terminalPayments = 0;
  let closes = 0;
  await page.route('**/api/tables/with-status', route => route.fulfill({ json: [{
    ...table, is_active: active, active_order_id: active ? 41 : null,
  }, otherTable] }));
  await page.route('**/api/orders', route =>
    offline && terminalPayments ? route.abort('failed') : route.fulfill({ json: [bill] }));
  await page.route('**/api/orders/41/prepare-terminal-payment', route => {
    terminalAttempts++;
    bill = { ...bill, staff_terminal_checkout: true };
    return route.fulfill({ json: { status: 'terminal_ready', total_cents: 719, order_id: 41 } });
  });
  await page.route('**/api/orders/41/mark-paid', route => {
    terminalPayments++;
    assert.deepEqual(route.request().postDataJSON(), { payment_method: 'card_terminal', expected_total_cents: 719 });
    bill = { ...bill, status: 'paid', payment_method: 'terminal', paid_at: new Date().toISOString() };
    if (loseReply) return route.abort('failed');
    return route.fulfill({ json: { status: 'paid' } });
  });
  await page.route('**/api/tables/9/close', route => {
    closes++;
    assert.deepEqual(route.request().postDataJSON(), { confirm_served: true });
    active = false;
    return route.fulfill({ json: { id: 9, is_active: false } });
  });
  const pos = new URL('/pos?tableId=9&orderId=41', base).href;
  await page.goto(pos);
  const drawer = page.locator('.pos-service-drawer');
  const terminal = drawer.getByRole('button', { name: 'Use terminal instead' });
  await drawer.getByRole('button', { name: /^Bill \/ Pay/ }).click();
  await terminal.click();
  await drawer.getByText('Ask the guest not to use the old HitPay link.', { exact: false }).waitFor();
  assert.equal(terminalPayments, 0);
  const nav = page.getByRole('button', { name: 'Navigation menu' });
  const sidebar = page.locator('aside.sidebar');
  await nav.click();
  const settingsLink = sidebar.getByRole('link', { name: 'Settings' });
  await settingsLink.click();
  await page.waitForURL('**/settings');
  await page.goto(pos);
  await drawer.getByRole('button', { name: /^Bill \/ Pay/ }).click();
  const record = drawer.getByRole('button', { name: /Record terminal payment/ });
  await record.waitFor();
  assert.equal(terminalAttempts, 1);
  assert.equal(await record.isEnabled(), true);
  assert.equal(await drawer.getByRole('button', { name: /Reopen HitPay link/ }).count(), 0);
  assert.equal(terminalPayments, 0);
  page.once('dialog', dialog => dialog.dismiss());
  await record.click();
  assert.equal(terminalPayments, 0);
  page.once('dialog', dialog => dialog.accept());
  await record.click();
  if (offline) {
    await drawer.getByText(/Do not collect again/).first().waitFor();
    await drawer.getByRole('button', { name: /^Orders 0$/ }).waitFor();
    assert.match(await drawer.innerText(), /Do not collect again/);
    assert.equal(terminalPayments, 1);
    console.log('PASS sustained outage preserves the cashier warning without repeating settlement');
    await page.close();
    return;
  }
  await drawer.getByText(/Terminal settled/).waitFor();
  assert.equal(terminalPayments, 1);
  assert.doesNotMatch(await drawer.innerText(), /retry sending the ticket/i);
  await drawer.locator('header').getByRole('button', { name: 'Close table' }).click();
  await page.getByRole('button', { name: 'Mark served and close table' }).click();
  await drawer.waitFor({ state: 'detached' });
  assert.equal(closes, 1);
  console.log('PASS UX-S08 staff: terminal fallback, Settings navigation, confirmed terminal payment, and close served table');
  await page.close();
}

(async () => {
  const browser = await chromium.launch({ executablePath: process.env.CHROME_PATH });
  try {
    if (process.env.COUNTER_ONLY === '1') {
      await verifyStaffUnpaidRemoval(browser);
      await verifyReceiptFilters(browser);
      await verifyCounterCheckout(browser);
      await verifyCounterCheckout(browser, true);
      return;
    }
    if (process.env.HITPAY_ONLY === '1') {
      await verifyDelayedHitPay(browser);
      await verifyCustomerEditsUnpaidOrder(browser);
      await verifyStaffPaymentReturn(browser);
      return;
    }
    await verifyDrinkOrder(browser, false);
    await verifyDrinkOrder(browser, true);
    if (process.env.DRINKS_ONLY === '1') return;
    await verifyNoodleFeatures(browser, true);
    await verifyNoodleFeatures(browser, false);
    for (const viewport of [{ width: 390, height: 844 }, { width: 768, height: 450 }, { width: 1024, height: 600 }]) {
      await verifyStaff(browser, viewport);
      await verifyCustomer(browser, viewport);
    }
    await verifyPendingCustomerOrder(browser);
    await verifyMobileCartPage(browser);
    await verifyStaffUnpaidRemoval(browser);
    await verifyReceiptFilters(browser);
    await verifyFreshCustomerCheckout(browser);
    await verifyCounterCheckout(browser);
    await verifyCounterCheckout(browser, true);
    await verifyDelayedHitPay(browser);
    await verifyCustomerEditsUnpaidOrder(browser);
    await verifyCustomerCancellation(browser);
    await verifyUnavailableCustomerTable(browser);
    await verifyStaffPaymentReturn(browser);
    await verifyStaffTerminalAndNavigation(browser);
    await verifyStaffTerminalAndNavigation(browser, true);
    await verifyStaffTerminalAndNavigation(browser, true, true);
  } finally { await browser.close(); }
})().catch(error => { console.error(error); process.exitCode = 1; });
