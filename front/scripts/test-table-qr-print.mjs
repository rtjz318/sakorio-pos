// Local smoke test: emulate the tablet bridge and decode the actual ESC/POS payload.
// Use PLAYWRIGHT_PATH, CHROME_PATH and QR_DECODER_PATH for an external browser runtime.
import assert from 'node:assert/strict';
import { createRequire } from 'node:module';
import { resolve } from 'node:path';

const require = createRequire(import.meta.url);
const { chromium } = require(process.env.PLAYWRIGHT_PATH || 'playwright');
const browser = await chromium.launch({ executablePath: process.env.CHROME_PATH });
const base = process.env.BASE_URL || 'http://127.0.0.1:4202';
assert.ok(['127.0.0.1', 'localhost'].includes(new URL(base).hostname));
const context = await browser.newContext({ viewport: { width: 1024, height: 768 } });
const tables = ['C1', 'T2', 'Missing'].map((name, i) => ({
  id: i + 1, name, is_active: i === 1, tenant_id: 3, seat_count: 2, floor_id: 1,
  status: 'available', token: '00000000-0000-0000-0000-00000000000' + i,
  qr_access: i === 2 ? null : 'test-only-' + 'a'.repeat(31) + '_' + i,
}));
const writes = [];
// Test the optimized APK web assets too: the QR library is bundled as CommonJS.
const assets = process.env.ANDROID_PUBLIC_DIR;
if (assets) {
  await context.route('**/*', route => {
    const url = new URL(route.request().url());
    if (url.origin !== base) return route.abort();
    const path = ['/pos', '/tables'].includes(url.pathname) ? '/index.html' : url.pathname;
    return route.fulfill({ path: resolve(assets + path) });
  });
}
await context.route(assets ? 'https://api.sakorio.com/**' : '**/api/**', route => {
  const req = route.request();
  const path = new URL(req.url()).pathname.slice(assets ? 0 : 4);
  if (req.method() !== 'GET' && !path.startsWith('/printer-agent/')) writes.push(path);
  const fixtures = {
    '/users/me': { role: 'owner', id: 10, tenant_id: 3, full_name: 'Test', is_active: true },
    '/floors': [{ id: 1, name: 'Main' }],
    '/tenant/service-settings': { name: 'Test', currency_code: 'SGD' },
    '/tables/with-status': tables,
  };
  return route.fulfill({ json: fixtures[path] || [] });
});
await context.routeWebSocket(/.*\/ws\/.*/, () => {});
await context.addInitScript(() => {
  window.__PUBLIC_ORDER_ORIGIN__ = 'https://order.sakorio.com';
  window.prints = [];
  window.Capacitor = {
    isNativePlatform: () => true,
    Plugins: {
      SakorioSecureStorage: { get: async () => ({
        value: JSON.stringify(['Epson', 'Xprinter'].slice(0, Number(location.hash.slice(1))).map(name => ({
          name, id: name, deviceId: name.toUpperCase(), deviceName: name + ' BT', token: 'mock-' + name,
        }))),
      }) },
      Xp80tPrinter: {
        getStatus: async () => ({ connected: true }),
        print: async job => {
          window.prints.push(job);
          await new Promise(done => setTimeout(done, 150));
          return { printed: !window.failPrint };
        },
      },
    },
  };
});
const page = await context.newPage();
page.setDefaultTimeout(8000);
page.on('pageerror', e => console.error(e.message));
async function visit(route, num) {
  await page.goto('about:blank');
  await page.goto(base + route + '#' + num);
  await page.locator('app-table-qr-print').waitFor({ state: 'attached' });
}
async function verify(table, device) {
  await page.getByText(table.name + ' QR sent to ' + device + '.').waitFor();
  await page.addScriptTag({ path: process.env.QR_DECODER_PATH || resolve('node_modules/html5-qrcode/html5-qrcode.min.js') });
  const decoded = await page.evaluate(async expected => {
    const [job] = window.prints;
    if (window.prints.length !== 1 || job.deviceId !== expected || job.jobId !== 0) throw Error('Wrong printer or duplicate');
    const data = Uint8Array.from(atob(job.payloadBase64), ch => ch.charCodeAt(0));
    const pixels = [];
    let i = 5;
    while (data[i] === 29 && data[i + 1] === 118) {
      const stride = data[i + 4], rows = data[i + 6];
      if (stride !== 64 || !rows) throw Error('Invalid strip');
      i += 8;
      pixels.push(...data.subarray(i, i + stride * rows));
      i += stride * rows;
    }
    if (data.slice(i).join() !== '27,100,4,29,86,0') throw Error('Expected one cut');
    const canvas = document.createElement('canvas');
    canvas.width = 512;
    canvas.height = pixels.length / 64;
    const c = canvas.getContext('2d');
    c.fillStyle = 'white';
    c.fillRect(0, 0, canvas.width, canvas.height);
    c.fillStyle = 'black';
    pixels.forEach((byte, n) => {
      for (let bit = 0; bit < 8; bit++) if (byte & (128 >> bit)) c.fillRect(n % 64 * 8 + bit, n >> 6, 1, 1);
    });
    const reader = document.createElement('div');
    reader.id = 'label-reader';
    document.body.append(reader);
    const blob = await new Promise(done => canvas.toBlob(done));
    const url = await new Html5Qrcode(reader.id).scanFile(new File([blob], 'label.png', {type: 'image/png'}), false);
    reader.remove();
    return url;
  }, device.toUpperCase());
  assert.equal(decoded, 'https://order.sakorio.com/menu/' + table.token + '?qr_access=' + table.qr_access);
}
try {
  const print = name => page.getByRole('button', { name: 'Print QR for ' + name, exact: true });
  await visit('/pos', 2);
  await print('C1').click();
  const picker = page.getByRole('dialog');
  await picker.getByText('Cancel').click();
  assert.equal(await page.evaluate(() => window.prints.length), 0);
  await print('C1').click();
  await picker.getByText('Epson', { exact: true }).click();
  await verify(tables[0], 'Epson');
  await print('Missing').click();
  await page.getByText(/Missing table QR/).waitFor();
  assert.equal(await page.evaluate(() => window.prints.length), 1);
  await visit('/tables', 2);
  await page.getByTestId('print-fixed-qr-2').click();
  await picker.getByText('Xprinter', { exact: true }).click();
  await verify(tables[1], 'Xprinter');
  await visit('/pos', 1);
  await print('T2').evaluate(button => { button.click(); button.click(); });
  await verify(tables[1], 'Epson');
  await page.evaluate(() => { window.failPrint = true; });
  await print('C1').click();
  await page.getByText(/Check Epson for the C1 label/).waitFor();
  await visit('/pos', 0);
  await print('C1').click();
  await page.getByText(/No printer ready/).waitFor();
  assert.equal(await page.evaluate(() => window.prints.length), 0);
  assert.deepEqual(writes, []);
  console.log('PASS: signed QR decode, open/closed tables, one/two printers, cancel, double tap, missing QR, failure, no printers, no order/table writes.');
} finally {
  await browser.close();
}
