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

async function pageFor(browser, viewport, pendingOrder = false) {
  const page = await browser.newPage({ viewport });
  page.setDefaultTimeout(8000);
  await page.route('**/api/**', async route => {
    const req = route.request();
    const path = new URL(req.url()).pathname.replace(/^\/api/, '');
    let json;
    if (req.method() !== 'GET') return route.fulfill({ status: 405, json: {} });
    if (path === '/users/me') json = { id: 1, tenant_id: 3, role: 'owner', email: 'qa@localhost' };
    else if (path === '/tenant/service-settings' || path === '/tenant/settings') json = settings;
    else if (path === '/tables/with-status') json = [table];
    else if (path === '/products') json = products;
    else if (path === '/ws-token') json = {};
    else if (path === '/menu/qa-table/order') json = { order: pendingOrder ? {
      id: 41, status: 'pending', payment_before_prep: true, total_cents: 984,
      items: [{ id: 1, product_id: chicken.id, product_name: chicken.name, price_cents: 600,
        quantity: 1, customization_summary: '2 pcs', status: 'pending' }],
    } : null };
    else if (path === '/menu/qa-table') json = { products, table_is_active: true,
      tenant_id: 3, tenant_name: settings.name, table_name: table.name, tenant_currency_code: 'SGD',
      tenant_payment_before_prep: true, tenant_hitpay_configured: true, tenant_customer_online_payment_enabled: true,
      tenant_service_charge_percent: 10, tenant_prices_include_tax: false, tenant_default_tax_rate_percent: 9 };
    else json = [];
    await route.fulfill({ json });
  });
  return page;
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
  console.log(`PASS staff ${viewport.width}×${viewport.height}: menu, cart, options, notes, quantity, pay breakdown, orders and history`);
  await page.close();
}

async function verifyCustomer(browser, viewport) {
  const page = await pageFor(browser, viewport);
  await page.goto(new URL('/menu/qa-table?qr_access=local-fixture', base).href);
  const add = product => page.getByRole('button', { name: `Add ${product.name} to cart`, exact: true }).first().click();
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
  console.log(`PASS customer ${viewport.width}×${viewport.height}: required choice, noodle & topping price, 2/4-piece selection, cancellation, cart totals, HitPay-only CTA`);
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
  await pay.click();
  await payment.getByRole('alert').filter({ hasText: 'Ask staff to check HitPay' }).waitFor();
  await pay.click();
  await page.getByRole('status').filter({ hasText: /Paid.*41/s }).waitFor();
  assert.equal(attempts, 2);
  console.log('PASS pending customer order: accessible summary, payment review message, verified recovery without redirect');
  await page.close();
}

(async () => {
  const browser = await chromium.launch({ executablePath: process.env.CHROME_PATH });
  try {
    for (const viewport of [{ width: 390, height: 844 }, { width: 768, height: 450 }, { width: 1024, height: 600 }]) {
      await verifyStaff(browser, viewport);
      await verifyCustomer(browser, viewport);
    }
    await verifyPendingCustomerOrder(browser);
  } finally { await browser.close(); }
})().catch(error => { console.error(error); process.exitCode = 1; });
