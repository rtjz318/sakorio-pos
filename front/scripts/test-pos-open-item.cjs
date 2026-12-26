// Run against production-static browser assets or the extracted APK's assets/public.
// All network traffic is mocked. Database, receipt and authorization checks live in test_paid_first_orders.
const { chromium } = require(process.env.PLAYWRIGHT_MODULE || 'playwright');
const path = require('node:path');
const assert = require('node:assert/strict');

(async () => {
  const root = path.resolve(process.argv[2]);
  const native = process.argv.includes('--android');
  const browser = await chromium.launch({ executablePath: process.env.CHROME_PATH });
  try {
    const page = await browser.newPage({
      viewport: native ? { width: 1024, height: 768 } : { width: 1366, height: 850 },
      serviceWorkers: 'block',
    });
    page.setDefaultTimeout(6000);
    const errors = [], orders = [], payments = [];
    page.on('pageerror', error => errors.push(error.message));
    if (native) await page.addInitScript(() => {
      window.Capacitor = { isNativePlatform: () => true, getPlatform: () => 'android', isPluginAvailable: () => false };
    });
    await page.routeWebSocket(/.*/, () => {});
    await page.route('**/*', async route => {
      const req = route.request(), url = new URL(req.url());
      if (url.origin === 'https://staff.sakorio.com' && !url.pathname.startsWith('/api/')) {
        const file = path.resolve(root, url.pathname === '/pos' ? 'index.html' : url.pathname.slice(1));
        return file.startsWith(root + path.sep) ? route.fulfill({ path: file }) : route.abort();
      }
      if (!['staff.sakorio.com', 'api.sakorio.com'].includes(url.hostname)) return route.abort();
      const endpoint = url.pathname.replace(/^\/api\//, '/');
      let json = [];
      if (endpoint === '/users/me') json = { id: 3, role: 'waiter', tenant_id: 3, full_name: 'QA Staff' };
      if (endpoint === '/tenant/service-settings') json = {
        id: 3, name: 'Morinaga Ramen Izakaya', payment_before_prep: true, currency_code: 'SGD',
        service_charge_percent: 10, default_tax_rate_percent: 9, prices_include_tax: false,
      };
      if (endpoint === '/tables/with-status') json = [{id: 9, tenant_id: 3, name: 'T9', is_active: true, always_open: true}];
      if (endpoint === '/orders/staff') {
        orders.push(req.postDataJSON());
        json = {order_id: 41, payment_before_prep: true};
      }
      if (endpoint === '/orders/41/mark-paid') {
        payments.push(req.postDataJSON());
        json = {status: 'paid'};
      }
      if (endpoint === '/products' && req.method() !== 'GET') errors.push('Unexpected catalogue write');
      await route.fulfill({json});
    });
    await page.goto('https://staff.sakorio.com/pos');
    if (native) assert.equal(await page.evaluate(() => window.__TENANT_ID__), 3);
    const button = name => page.getByRole('button', {name, exact: true});
    const table = page.locator('.table-card-main').filter({hasText: 'T9'});
    await table.waitFor();
    assert.equal(await button('Open Item').count(), 0);
    await table.click();
    await button('Open Item').click();
    const dialog = page.locator('dialog[open]');
    const add = dialog.getByRole('button', {name: 'Add to cart'});
    await dialog.getByLabel('Menu Item').fill('Daily special');
    for (const value of ['0', '-5', '1.555', '3abc']) {
      await dialog.getByLabel('Price').fill(value);
      assert(await add.isDisabled());
    }
    await dialog.getByLabel('Price').fill('15.80');
    await add.click();
    await button('Back to tables').click();
    await table.click();
    await page.locator('.pos-service-tabs').getByRole('button', {name: /^Cart/}).click();
    await page.locator('.pos-service-cart-line').getByText('Daily special').waitFor();
    await button('Add one Daily special').click();
    await button('Remove one Daily special').click();
    await page.locator('.pos-service-cart-actions').getByText('Pay bill').click();
    const totals = await page.locator('.pos-service-bill-breakdown').innerText();
    for (const value of ['15.80', '1.58', '1.56', '18.94']) assert(totals.includes(value), totals);
    await page.locator('.mode-card').filter({hasText: 'Use terminal'}).click();
    await Promise.all([
      page.waitForResponse(r => r.url().includes('/41/mark-paid')),
      page.locator('#pos-drawer-settlement-submit').click(),
    ]);
    assert.deepEqual(orders, [{table_id: 9, items: [{source: 'open_item', name: 'Daily special', price_cents: 1580, quantity: 1}]}]);
    assert.equal(payments.length, 1);
    assert.equal(payments[0].expected_total_cents, 1894);
    assert.deepEqual(errors, []);
    console.log('PASS', native ? 'Android' : 'Web', 'staff item, validation, parked cart, quantity, GST, service and terminal checkout');
  } finally {
    await browser.close();
  }
})().catch(error => {console.error(error); process.exitCode = 1;});
