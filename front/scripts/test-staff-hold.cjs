// Local Docker bridge, real staff API + PostgreSQL. Run with production-static or extracted APK assets/public.
// node front/scripts/test-staff-hold.cjs front/dist/front/browser [--android] [--combined | --clear | --menu | --stir-fry | --tickets]
const { chromium } = require(process.env.PLAYWRIGHT_MODULE || 'playwright');
const assert = require('node:assert/strict');
const { spawn, execFileSync } = require('node:child_process');
const { createInterface } = require('node:readline');
const path = require('node:path');

const db = 'dinnerqa' + Date.now() + process.pid;
assert.match(db, /^dinnerqa\d+$/);
const proc = spawn('docker', [
  'exec', '-i', '-e', 'PYTHONPATH=/app', '-e', 'DB_NAME=' + db,
  'pos-back', 'python', '-u', 'tests/dinner_bridge.py',
], { stdio: ['pipe', 'pipe', 'inherit'] });
const wait = new Map();
let seq = 0;
let created = false;
createInterface({ input: proc.stdout }).on('line', line => {
  if (!line.startsWith('{"seq":')) return;
  const message = JSON.parse(line);
  wait.get(message.seq)?.(message);
  wait.delete(message.seq);
});
function rpc(data) {
  return new Promise((resolve, reject) => {
    const id = ++seq;
    wait.set(id, reply => reply.error ? reject(Error(reply.error)) : resolve(reply.result));
    proc.stdin.write(JSON.stringify({ ...data, seq: id }) + '\n');
  });
}
proc.on('exit', () => {
  for (const go of wait.values()) go({ error: 'bridge exited' });
  // Init only succeeds when the local bridge created a fresh database for this run.
  if (created) execFileSync('docker', ['exec', 'pos-postgres', 'sh', '-c',
    'dropdb -U "$POSTGRES_USER" "$1"', 'cleanup', db]);
});

(async () => {
  console.log('Test database:', db);
  const tables = await rpc({init:true});
  created = true;
  const root = path.resolve(process.argv[2]);
  const native = process.argv.includes('--android');
  const browser = await chromium.launch({ executablePath: process.env.CHROME_PATH });
  try {
    const page = await browser.newPage({
      viewport: native ? { width: 1024, height: 768 } : { width: 1366, height: 850 },
      serviceWorkers: 'block',
    });
    page.setDefaultTimeout(8000);
    const errors = [], orders = [], payments = [];
    page.on('pageerror', error => errors.push(error.message));
    if (native) await page.addInitScript(() => {
      window.Capacitor = { isNativePlatform: () => true, getPlatform: () => 'android', isPluginAvailable: () => false };
    });
    await page.routeWebSocket(/.*/, () => {});
    await page.route('**/*', async route => {
      const req = route.request(), url = new URL(req.url());
      if (url.origin === 'https://staff.sakorio.com' && !url.pathname.startsWith('/api/')) {
        const file = path.resolve(root, ['/pos','/tables'].includes(url.pathname) ? 'index.html' : url.pathname.slice(1));
        return file.startsWith(root + path.sep) ? route.fulfill({ path: file }) : route.abort();
      }
      if (!['staff.sakorio.com', 'api.sakorio.com'].includes(url.hostname)) return route.abort();
      const endpoint = url.pathname.replace(/^\/api\//, '/');

      if (endpoint.includes('websocket') || endpoint.includes('ws-token')) return route.fulfill({json: {}});
      const ans = await rpc({staff:true, method:req.method(), path:endpoint+url.search, body:req.postData()});
      if (ans.status >= 400) console.log(endpoint, ans.status, ans.body.slice(0,120));
      if (endpoint === '/orders/staff/hold') {
        orders.push(req.postDataJSON());
        if (orders.length === 1 && ans.status === 200) return route.abort('connectionreset');
      }
      if (endpoint.endsWith('/mark-paid')) payments.push(req.postDataJSON());
      if (endpoint.endsWith('/counter-payment')) {
        payments.push(req.postDataJSON());
        if (payments.length === 1 && ans.status === 200) return route.abort('connectionreset');
      }
      await route.fulfill({status:ans.status,body:ans.body,contentType:ans.type});
    });
    try {
      const button = name => page.getByRole('button', {name, exact:true});
      const open = async () => {
        await page.goto('https://staff.sakorio.com/pos');
        await page.locator('.table-card-main').filter({hasText:'C20'}).click();
      };
      if (['--combined', '--menu', '--stir-fry', '--tickets'].some(flag => process.argv.includes(flag))) {
        await testCombined(browser, tables[19], page, open, payments, errors);
        return;
      }
      if (process.argv.includes('--clear')) {
        await testClear(tables, page, button, errors);
        return;
      }
      const round = async (name, price, action) => {
        await button('Open Item').click();
        const dialog=page.locator('dialog[open]');
        await dialog.getByLabel('Menu Item').fill(name);
        await dialog.getByLabel('Price').fill(price);
        await dialog.getByRole('button',{name:'Add to cart'}).click();
        await page.locator('.pos-service-tabs').getByRole('button',{name:/^Cart/}).click();
        await page.locator('.pos-service-cart-actions').getByText(action).click();
      };
      await open();
      await round('First dish','10','Hold Bill');
      const held = page.locator('.service-status').filter({hasText:'Held bill'});
      await held.filter({hasText:'11.99'}).waitFor();
      assert.equal(orders.length,2);
      assert.deepEqual(orders[0],orders[1]);
      await open();
      await held.waitFor();
      await round('Second dish','10','Hold Bill');
      await held.filter({hasText:'23.98'}).waitFor();
      const audit=await rpc({audit:true});
      assert.equal(audit.orders.length,1);
      assert(!audit.orders[0].paid && audit.orders[0].released && !audit.orders[0].requested);
      assert.equal(audit.jobs.length,2);
      assert.equal(payments.length,0);
      await round('Third dish','10','Send & review bill');
      await page.locator('.mode-card').filter({hasText:'Use terminal'}).click();
      await Promise.all([page.waitForResponse(r=>r.url().includes('/mark-paid')), page.locator('#pos-drawer-settlement-submit').click()]);
      const paid=await rpc({audit:true});
      assert.equal(payments.length,1);
      assert.equal(paid.orders.length,1);
      assert(paid.orders[0].paid);
      assert.equal(paid.cents,3597);
      assert.equal(paid.jobs.length,5);
      await page.goto('https://staff.sakorio.com/tables');
      await button('Start order').first().click();
      const fries=page.locator('.quick-product-card').filter({hasText:'French Fries'});
      await fries.click();
      await button('Hold Bill').click();
      await page.getByRole('button',{name:/Review bill.*5.99|Review bill.*6.00/}).waitFor();
      await fries.click();
      await button('Hold Bill').click();
      await page.getByRole('button',{name:/Review bill.*11.99/}).click();
      await held.filter({hasText:'11.99'}).waitFor();
      const quick=await rpc({audit:true});
      assert.equal(quick.orders.length,2);
      assert.equal(quick.jobs.length,7);
      assert.equal(payments.length,1);
      assert.deepEqual(errors,[]);
      console.log('PASS',native?'Android':'Web','POS and Tables: retry, held rounds, one settlement, kitchen and final copies');
    } catch(e) { console.error((await page.locator('body').innerText()).slice(-900), errors); throw e; }
  } finally { await browser.close(); }
})().catch(e=>{console.error(e);process.exitCode=1;}).finally(()=>proc.stdin.end());

async function testClear(tables, page, button, errors) {
  const draft = async (table, key) => {
    const result = await rpc({method:'POST', path:'/menu/' + table.token + '/order',
      body:JSON.stringify({items:[{product_id:5,quantity:1}], qr_access:table.qr,
        session_id:key, idempotency_key:key})});
    assert.equal(result.status, 200, result.body.slice(0,100));
    return JSON.parse(result.body).order_id;
  };
  const first = await draft(tables[19], 'phone-one');
  const second = await draft(tables[19], 'phone-two');
  const other = await draft(tables[18], 'other-table');
  await page.goto('https://staff.sakorio.com/pos');
  const clear = button('Clear Table C20');
  const dialog = page.locator('.table-reset-dialog[open]');
  const confirm = dialog.getByRole('button', {name:'Confirm Clear Table'});
  const posted = [];
  page.on('request', req => {
    if (req.method() === 'POST' && req.url().includes('abandoned-carts')) posted.push(req.postDataJSON());
  });
  await clear.click();
  await confirm.waitFor();
  assert.equal(await dialog.locator('.pos-service-order-head').count(), 2);
  assert.equal(posted.length, 0);
  await dialog.getByRole('button', {name:'Cancel'}).click();
  await clear.click();
  await confirm.waitFor();
  assert.equal(posted.length, 0);
  await confirm.click();
  await dialog.waitFor({state:'hidden'});
  const c20 = page.locator('.table-card').filter({has:clear});
  await c20.getByRole('button', {name:'Start order', exact:true}).waitFor();
  assert.equal(posted.length, 1);
  const states = await rpc({staff:true, method:'GET', path:'/orders'});
  const ids = JSON.parse(states.body).map(o => o.id);
  assert(ids.includes(other) && !ids.includes(first) && !ids.includes(second));
  await c20.locator('.table-card-main').click();
  await button('Open Item').click();
  const openItem = page.locator('.open-item-dialog[open]');
  await openItem.getByLabel('Menu Item').fill('Unsent special');
  await openItem.getByLabel('Price').fill('5');
  await openItem.getByRole('button',{name:'Add to cart'}).click();
  await button('Back to tables').click();
  await clear.click();
  await dialog.getByText('Unsent cart on this device').waitFor();
  await confirm.click();
  await dialog.waitFor({state:'hidden'});
  await c20.locator('.table-card-main').click();
  await page.locator('.pos-service-tabs').getByRole('button',{name:/Cart.*0/}).waitFor();
  await button('Back to tables').click();
  await clear.click();
  await dialog.getByText('No abandoned carts to clear.').waitFor();
  assert.equal(await confirm.count(), 0);
  await page.keyboard.press('Escape');
  await dialog.waitFor({state:'hidden'});
  assert.equal(posted.length, 2);
  const fresh = await draft(tables[19], 'new-party');
  assert(fresh > second);
  await clear.click();
  await confirm.waitFor();
  const late = await draft(tables[19], 'late-arrival');
  await confirm.click();
  await dialog.getByRole('alert').filter({hasText:/carts changed/i}).waitFor();
  assert.equal(await confirm.count(), 0);
  const after = await rpc({staff:true, method:'GET', path:'/orders'});
  const retained = JSON.parse(after.body).map(o => o.id);
  assert(retained.includes(fresh) && retained.includes(late) && retained.includes(other));
  const audit = await rpc({audit:true});
  assert.equal(audit.jobs.length, 0);
  assert.equal(audit.cents, 0);
  assert.deepEqual(errors, []);
  console.log('PASS Clear Table: preview, cancel, confirmation, multiple QR carts, other table, local cart, empty table, QR reuse and stale review');
}

async function testCombined(browser, table, staff, open, payments, errors) {
  const web = path.resolve('front/dist/front/browser');
  async function phoneRound(name, category, extras = []) {
    const phone = await browser.newPage({ viewport: { width: 390, height: 844 }, serviceWorkers: 'block' });
    phone.setDefaultTimeout(10000);
    phone.on('pageerror', e => errors.push(e.message));
    await phone.routeWebSocket(/.*/, () => {});
    await phone.route('**/*', async route => {
      const req = route.request(), url = new URL(req.url());
      if (!['phone.invalid', 'api.sakorio.com'].includes(url.hostname)) return route.abort();
      if (url.hostname === 'phone.invalid' && !url.pathname.startsWith('/api/')) {
        const file = path.resolve(web, url.pathname.startsWith('/menu/') ? 'index.html' : url.pathname.slice(1));
        return file.startsWith(web + path.sep) && require('node:fs').existsSync(file)
          ? route.fulfill({path: file}) : route.fulfill({status:404, body:''});
      }
      const endpoint = url.pathname.replace(/^\/api\//, '/') + url.search;
      if (endpoint.startsWith('/ws-token')) return route.fulfill({json:{}});
      const result = await rpc({method:req.method(), path:endpoint, body:req.postData()});
      await route.fulfill({status:result.status, body:result.body, contentType:result.type});
    });
    await phone.goto('https://phone.invalid/menu/' + table.token + '?qr_access=' + table.qr);
    const menu = category ? phone.getByRole('region', {name:category, exact:true}) : phone;
    await menu.getByRole('button', {name:'Add ' + name + ' to cart', exact:true}).first().click();
    for (const extra of extras) {
      await phone.getByRole('button', {name:'Add ' + extra + ' to cart', exact:true}).first().click();
    }
    await phone.getByRole('button', {name:'Review current cart'}).click();
    if (name === 'Ajitama Egg') {
      const egg = phone.locator('.cart-expanded-content .cart-item-card').filter({hasText:name});
      await egg.locator('.plus').click();
      await egg.getByText('2', {exact:true}).waitFor();
      await phone.locator('.cart-expanded-content').getByText(/4\.00/).first().waitFor();
    }
    await phone.getByRole('button', {name:'Pay at counter', exact:true}).first().click();
    await phone.getByText(/Your order has been sent to the kitchen/).waitFor();
    await phone.close();
  }
  if (process.argv.includes('--tickets')) {
    const items = ['Sprite', 'D1 French Fries', 'Coca-Cola', 'D3 Cream Croquette'];
    const checkBills = async (order, expected) => {
      const bills = await rpc({lane:0});
      assert.deepEqual(bills.map(j => j.payload.receipt_type), expected);
      for (const j of bills) {
        assert.equal(j.order_id, order);
        assert.deepEqual(j.payload.items.map(i => i.name).sort(), [...items].sort());
        await rpc({lane:0, finish:j.id, token:j.lease_token});
      }
      return bills[0]?.payload.total_cents;
    };
    const checkTickets = async (method) => {
      const jobs = await rpc({lane:1});
      assert.deepEqual(jobs.map(j => j.payload.station_name), ['FRIED FOOD', 'DRINKS']);
      assert.equal(jobs[0].order_id, jobs[1].order_id);
      assert.deepEqual(jobs.map(j => j.payload.items.map(i => i.name).sort()),
        [[items[1], items[3]], [items[2], items[0]]]);
      assert.deepEqual(await rpc({lane:0}), []);
      for (const j of jobs) await rpc({lane:1, finish:j.id, token:j.lease_token});
      const order = jobs[0].order_id;
      if (method === 'hold') return checkBills(order, []);
      if (method === 'counter') {
        const total = await checkBills(order, ['UNPAID BILL']);
        const paid = await rpc({staff:true, method:'PUT', path:'/orders/' + order + '/mark-paid',
          body:JSON.stringify({payment_method:'cash', expected_total_cents:total})});
        assert.equal(paid.status, 200, paid.body.slice(0, 120));
        assert.deepEqual(await rpc({lane:1}), []);
      }
      await checkBills(order, ['CUSTOMER RECEIPT', 'CUSTOMER RECEIPT']);
    };
    for (const service of ['Lunch', 'Dinner']) {
      await staff.goto('https://staff.sakorio.com/pos');
      await staff.getByRole('button', {name:'Force ' + service, exact:true}).click();
      await staff.locator('.meal-options button[aria-pressed=true]:enabled').filter({hasText:service}).waitFor();
      await open();
      for (const name of items) {
        const category = name.startsWith('D') ? 'Izakaya Menu' : 'Drinks';
        await staff.locator('.pos-service-categories button').filter({hasText:category}).first().click();
        await staff.locator('.pos-service-product-card').filter({hasText:name}).first().click();
      }
      await staff.locator('.pos-service-tabs').getByRole('button', {name:/^Cart/}).click();
      if (service === 'Lunch') {
        await staff.locator('.pos-service-cart-actions').getByText('Pay bill').click();
        await staff.locator('.mode-card').filter({hasText:'Use terminal'}).click();
        await Promise.all([staff.waitForResponse(r => r.url().includes('/mark-paid')),
          staff.locator('#pos-drawer-settlement-submit').click()]);
        await checkTickets('terminal');
      } else {
        await staff.locator('.pos-service-cart-actions').getByText('Hold Bill').click();
        await staff.locator('.service-status').filter({hasText:'Held bill'}).waitFor();
        await checkTickets('hold');
      }
      await phoneRound(items[0], null, items.slice(1));
      await checkTickets('counter');
      console.log('PASS', service, 'staff and QR: separate same-table food and drinks, whole bills only');
    }
    assert.deepEqual(errors, []);
    return;
  }
  if (process.argv.includes('--stir-fry')) {
    const toggle = staff.getByRole('switch', {name:/Stir Fry/});
    const mode = label => staff.getByRole('button', {name:label, exact:true});
    const check = async (enabled, visible) => {
      await staff.locator('.meal-options button[aria-pressed=true]:enabled')
        .filter({hasText:visible && !enabled ? 'Force Dinner' : 'Force Lunch'}).waitFor();
      await staff.locator('.meal-panel [role=switch][aria-checked="' + enabled + '"]:enabled').waitFor();
      const response = await rpc({method:'GET', path:'/menu/' + table.token + '?qr_access=' + table.qr});
      const dishes = JSON.parse(response.body).products.filter(p => p.category === 'Stir Fried Menu');
      assert.equal(dishes.length, visible ? 6 : 0);
      await staff.locator('.table-card-main').filter({hasText:'C20'}).click();
      await mode('Open Item').waitFor();
      const chip = staff.locator('.pos-service-categories button').filter({hasText:'Stir Fried Menu'});
      assert.equal(await chip.count(), Number(visible));
      if (visible) {
        await chip.click();
        await staff.locator('.pos-service-categories button.active').filter({hasText:'Stir Fried Menu'}).waitFor();
        await staff.locator('.pos-service-product-copy').getByText('B2 Mapo Tofu', {exact:true}).waitFor();
        assert.equal(await staff.locator('.pos-service-product-copy strong').count(), 6);
      }
      await mode('Back to tables').click();
    };
    await staff.goto('https://staff.sakorio.com/pos');
    await check(false, true);
    await mode('Force Lunch').click();
    await check(false, false);
    await toggle.click();
    await check(true, true);
    await staff.reload();
    await check(true, true);
    await phoneRound('B1 Stir-Fried Bean Sprouts', 'Stir Fried Menu');
    await toggle.click();
    await check(false, false);
    await mode('Force Dinner').click();
    await check(false, true);
    const audit = await rpc({audit:true});
    assert.equal(audit.orders.length, 1);
    assert.equal(audit.jobs.filter(j => j.station === 'FRIED FOOD').length, 1);
    assert.deepEqual(errors, []);
    console.log('PASS lunch Stir Fry: dinner, lunch off/on, reload, QR checkout, kitchen ticket, off and dinner restore');
    return;
  }
  if (process.argv.includes('--menu')) {
    await open();
    const categories = staff.locator('.pos-service-categories button');
    const cards = staff.locator('.pos-service-product-copy');
    for (const [category, names] of [
      ['Tsukumen & Mazesoba', ['T2 Spicy Tsukemen', 'M1 Mazesoba Dry Noodles', 'Ajitama Egg']],
      ['Ramen', ['R3 Kotteri Collagen Ramen', 'Ajitama Egg']],
      ['Quick Bites', ['A1 Kimchi', 'A9 Cold Tofu']],
      ['Rice', ['Rice', 'Half Rice', 'Pork Chashu Fried Rice', 'R3 Kimchi Fried Rice', 'Shrimp Fried Rice']],
    ]) {
      const chip = categories.filter({hasText:category});
      await chip.click();
      await staff.locator('.pos-service-categories button.active').filter({hasText:category}).waitFor();
      await cards.locator('strong').first().waitFor();
      const labels = await cards.locator('strong').allTextContents();
      assert.deepEqual(labels.map(s => s.trim()).sort(), names.sort());
      if (names.includes('Ajitama Egg')) {
        assert((await cards.filter({hasText:'Ajitama Egg'}).locator('b').innerText()).includes('2.00'));
        await phoneRound('Ajitama Egg', category);
      }
    }
    assert.equal(await categories.filter({hasText:/Ready Quick Bites|Dry Noodle Menu|Rice Category|Noodle & Rice Menu/}).count(), 0);
    for (const [name, price] of [['Rice', '3.00'], ['Half Rice', '1.50'], ['Pork Chashu Fried Rice', '13.80'],
      ['R3 Kimchi Fried Rice', '13.80'], ['Shrimp Fried Rice', '13.80']]) {
      const card = cards.filter({has:staff.locator('strong').and(staff.getByText(name, {exact:true}))});
      assert((await card.locator('b').innerText()).includes(price));
      await phoneRound(name, 'Rice');
    }
    const audit = await rpc({audit:true});
    assert.equal(audit.orders.length, 7);
    assert.equal(audit.jobs.filter(j => j.station === 'P2 Xprinter - Ramen & Dry Ramen').length, 2);
    assert.equal(audit.jobs.filter(j => j.station === 'FRIED FOOD').length, 5);
    assert.equal(audit.jobs.filter(j => j.kind === 'UNPAID BILL').length, 7);
    assert.deepEqual(errors, []);
    console.log('PASS POS categories, prices, QR extra eggs and rice, kitchen tickets and counter bills');
    return;
  }
  for (const name of ['Sprite', 'D1 French Fries', 'Coca-Cola']) await phoneRound(name);
  await open();
  const combine = staff.getByRole('button', {name:/Pay together/});
  await combine.click();
  const boxes = staff.locator('.combined-rounds input');
  await boxes.last().waitFor();
  assert.equal(await boxes.count(), 3);
  await boxes.last().uncheck();
  const pay = staff.locator('#combined-submit');
  await pay.filter({hasText:/9\.36/}).waitFor();
  assert.match(await pay.innerText(), /9\.36/);
  await staff.getByRole('button', {name:'Cash', exact:true}).click();
  await pay.click();
  await staff.getByRole('status').filter({hasText:'recorded by cash'}).waitFor();
  assert.equal(payments.length, 2);
  assert.deepEqual(payments[0], payments[1]);
  const audit = await rpc({audit:true});
  assert.equal(audit.cents, 936);
  assert.equal(audit.orders.filter(o => o.paid).length, 2);
  assert.equal(audit.orders.filter(o => !o.paid).length, 1);
  assert.equal(audit.jobs.length, 8);
  await phoneRound('Sprite');
  await open();
  await staff.getByRole('button', {name:/Bill \/ Pay/}).click();
  await combine.click();
  await pay.waitFor();
  assert.match(await pay.innerText(), /6\.72/);
  const other = audit.orders.find(o => !o.paid);
  const elsewhere = await rpc({staff:true, method:'PUT', path:'/orders/' + other.id + '/mark-paid',
    body:JSON.stringify({payment_method:'cash',expected_total_cents:336})});
  assert.equal(elsewhere.status, 200);
  await pay.click();
  await staff.getByRole('alert').filter({hasText:/changed/}).first().waitFor();
  const after = await rpc({audit:true});
  assert.equal(after.orders.filter(o => !o.paid).length, 1);
  assert.equal(after.cents, 1272);
  await phoneRound('Coca-Cola');
  await open();
  await combine.click();
  await pay.filter({hasText:/Record terminal payment.*6\.72/}).click();
  await staff.getByRole('status').filter({hasText:'recorded by terminal'}).waitFor();
  const done = await rpc({audit:true});
  assert.equal(done.cents, 1944);
  assert.equal(done.orders.length, 5);
  assert(done.orders.every(o => o.paid));
  assert.equal(done.jobs.filter(j => j.kind === 'CUSTOMER RECEIPT').length, 6);
  assert.equal(done.jobs.filter(j => j.kind === 'UNPAID BILL').length, 5);
  assert.equal(done.jobs.length, 16);
  assert.equal(await combine.count(), 0);
  assert.deepEqual(errors, []);
  console.log('PASS QR to combined cashier: cash, terminal, partial selection, exact tax, lost reply, stale second cashier, print queue');
}
