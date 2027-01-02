// Local Docker bridge, real staff API + PostgreSQL. Run with production-static or extracted APK assets/public.
// node front/scripts/test-staff-hold.cjs front/dist/front/browser [--android] [--combined]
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
      if (process.argv.includes('--combined')) {
        await testCombined(browser, tables[19], page, open, payments, errors);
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

async function testCombined(browser, table, staff, open, payments, errors) {
  const web = path.resolve('front/dist/front/browser');
  async function phoneRound(name) {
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
    await phone.getByRole('button', {name:'Add ' + name + ' to cart', exact:true}).first().click();
    await phone.getByRole('button', {name:'Review current cart'}).click();
    await phone.getByRole('button', {name:'Pay at counter', exact:true}).first().click();
    await phone.getByText(/Your order has been sent to the kitchen/).waitFor();
    await phone.close();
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
