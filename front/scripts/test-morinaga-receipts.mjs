// Run with Node 22.13+ and CHROME_PATH pointing at the local Chrome binary.
import { readFileSync } from 'node:fs';
import { stripTypeScriptTypes } from 'node:module';
import { strict as assert } from 'node:assert';
import { createRequire } from 'node:module';

const require = createRequire(import.meta.url);
const browser = process.env.PLAYWRIGHT_PATH
  ? await require(process.env.PLAYWRIGHT_PATH).chromium.launch({ executablePath: process.env.CHROME_PATH })
  : await require('puppeteer-core').launch({ executablePath: process.env.CHROME_PATH });
try {
  const page = await browser.newPage();
  if (process.env.RECEIPT_LOGO && process.env.PLAYWRIGHT_PATH) {
    // Use the same origin as the tablet so the public logo's CORS policy applies.
    await page.route('https://staff.sakorio.com/receipt-test', route =>
      route.fulfill({ contentType: 'text/html', body: '<!doctype html><html><body></body></html>' }));
    await page.goto('https://staff.sakorio.com/receipt-test');
    page.on('requestfailed', req => console.log('Logo request:', req.failure()?.errorText));
  }
  const source = readFileSync(new URL('../src/app/services/morinaga-receipt.ts', import.meta.url), 'utf8');
  await page.addScriptTag({ content: stripTypeScriptTypes(source).replaceAll('export async function', 'async function') });
  const results = await page.evaluate(async (logo) => {
    const base = {
      tenant_name: 'Morinaga Ramen Izakaya', table_name: 'T1', order_number: '#3-143',
      order_source: 'Staff POS', submitted_at: '2026-12-14T07:02:00Z',
      address: '150 Orchard Road, #04-21 Orchard Plaza, Singapore 238841', phone: '+65 9145 1636',
      logo_filename: logo, currency_code: 'SGD', payment_method: 'terminal',
      subtotal_cents: 4360, service_charge_percent: 10, service_charge_cents: 436,
      tax_rate_percent: 9, tax_cents: 431, service_tax_cents: 39, total_cents: 5227,
    };
    const items = [
      { quantity: 2, name: 'R3 KOTTERI Collagen Ramen', customization: 'Noodle size: Large',
        unit_price_cents: 1480, line_total_cents: 2960 },
      { quantity: 2, name: 'C1 Deep Fried Chicken (Karaage)', customization: 'Portion: 2 pcs',
        unit_price_cents: 600, line_total_cents: 1200 },
      { quantity: 1, name: 'Green Tea', customization: 'Cold', unit_price_cents: 200, line_total_cents: 200 },
    ];
    const jobs = [
      ...items.flatMap(item => Array.from({ length: item.quantity }, () => ({
        ...base, receipt_type: 'KITCHEN', station_name: 'Other Food & Drinks — Printer 2',
        items: [{ ...item, quantity: 1 }],
      }))),
      ...['Restaurant Copy', 'Customer Copy'].map(station_name =>
        ({ ...base, station_name, receipt_type: 'CUSTOMER RECEIPT', items })),
    ];
    document.body.style.cssText = 'background:#ddd;display:grid;grid-template-columns:512px 512px;gap:12px;width:1036px';
    const labels = new Set();
    const original = CanvasRenderingContext2D.prototype.fillText;
    CanvasRenderingContext2D.prototype.fillText = function (text, ...args) {
      labels.add(text);
      return original.call(this, text, ...args);
    };
    const outputs = [];
    for (const [name, jp] of [
      ['R9 Kitakata-Style Flat Noodle Rich Soy Sauce Ramen', '喜多方風醤油ラーメン'],
      ['T4 Spicy Mapo Style Tsukemen', '麻婆魚介つけ麺'],
    ]) {
      labels.clear();
      await renderMorinagaReceipt({ ...jobs[0], items: [{ name, quantity: 1 }] });
      if (!labels.has('*** Ramen & Tsukemen ***') || !labels.has(jp)) {
        throw Error('Missing noodle station or translation: ' + name);
      }
    }
    for (const job of jobs) {
      labels.clear();
      const bytes = await renderMorinagaReceipt(job);
      const view = new DataView(bytes.buffer);
      if (bytes[0] !== 27 || bytes[1] !== 64) throw Error('Missing initialisation');
      let pos = 5;
      const data = [];
      while (bytes[pos] === 29 && bytes[pos + 1] === 118 && bytes[pos + 2] === 48) {
        const width = view.getUint16(pos + 4, true);
        const rows = view.getUint16(pos + 6, true);
        if (width !== 64 || !rows || rows > 128) throw Error('Invalid raster strip');
        if (pos === 5 && rows > 32) throw Error('Slow first raster strip');
        pos += 8;
        data.push(...bytes.subarray(pos, pos + width * rows));
        pos += width * rows;
      }
      if (bytes.slice(pos).join() !== '27,100,4,29,86,0') throw Error('Expected exactly one feed and cut');
      if (!data.some(Boolean)) throw Error('Blank receipt');
      const canvas = document.createElement('canvas');
      canvas.width = 512;
      canvas.height = data.length / 64;
      const ctx = canvas.getContext('2d');
      ctx.fillStyle = 'white';
      ctx.fillRect(0, 0, 512, canvas.height);
      ctx.fillStyle = 'black';
      data.forEach((byte, n) => {
        for (let b = 0; b < 8; b++) {
          if (byte & (128 >> b)) ctx.fillRect(n % 64 * 8 + b, n >> 6, 1, 1);
        }
      });
      if (outputs.length === 5) document.body.append(document.createElement('div'));
      document.body.append(canvas);
      outputs.push([...labels].join('\n'));
    }
    return outputs;
  }, process.env.RECEIPT_LOGO || null);
  assert.equal(results.length, 7);
  results.slice(0, 5).forEach(slip => {
    assert.match(slip, /TABLE T1/);
    assert.match(slip, /#3-143/);
    assert.match(slip, /1 x /);
    assert.doesNotMatch(slip, /Subtotal|S\$/);
  });
  assert.match(results[0], /こってり拉麺/);
  assert.match(results[0], /Noodle size: Large/);
  assert.match(results[2], /Portion: 2 pcs/);
  assert.match(results[4], /Cold/);
  assert.match(results[5], /Restaurant Copy/);
  assert.match(results[6], /Customer Copy/);
  assert.equal(results[5].replace('Restaurant Copy', 'Customer Copy'), results[6]);
  for (const expected of ['S$52.27', 'S$4.36', 'S$0.39', 'S$3.92', '2 x S$14.80', 'TERMINAL']) {
    assert.ok(results[6].includes(expected), expected);
  }
  if (process.env.RECEIPT_PREVIEW) {
    await page.screenshot({ path: process.env.RECEIPT_PREVIEW, fullPage: true });
  }
  console.log('PASS: 5 individual kitchen slips, 2 identical itemised bills, 7 separate cuts.');
} finally {
  await browser.close();
}
