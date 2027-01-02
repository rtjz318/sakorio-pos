// Local Docker bridge, real staff API + PostgreSQL. Run with production-static or extracted APK assets/public.
// node front/scripts/test-staff-hold.cjs front/dist/front/browser [--android]
const { chromium } = require(process.env.PLAYWRIGHT_MODULE || 'playwright');
const assert = require('node:assert/strict');
const { spawn, execFileSync } = require('node:child_process');
const { createInterface } = require('node:readline');
const path = require('node:path');

const db = 'dinnerqa' + Date.now();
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
  await rpc({init:true});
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
      await route.fulfill({status:ans.status,body:ans.body,contentType:ans.type});
    });
    try {
      const button = name => page.getByRole('button', {name, exact:true});
      const open = async () => {
        await page.goto('https://staff.sakorio.com/pos');
        await page.locator('.table-card-main').filter({hasText:'C20'}).click();
      };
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
