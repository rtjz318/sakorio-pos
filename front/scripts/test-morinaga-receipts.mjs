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
      tenant_name: 'Morinaga Ramen Izakaya', table_name: 'C1', order_number: '#3-143',
      order_source: 'Table QR', submitted_at: '2026-12-14T11:02:00Z',
      address: '150 Orchard Road, #04-21 Orchard Plaza, Singapore 238841', phone: '+65 9145 1636',
      logo_filename: logo, currency_code: 'SGD', payment_method: 'terminal',
      subtotal_cents: 4960, service_charge_percent: 10, service_charge_cents: 496,
      tax_rate_percent: 9, tax_cents: 491, service_tax_cents: 45, total_cents: 5947,
    };
    const items = [
      { quantity: 1, name: 'R3 KOTTERI Collagen Ramen',
        customization: 'Noodle size: Large · Additional toppings: Boiled seasoned egg, Spring onion',
        unit_price_cents: 1780, line_total_cents: 1780 },
      { quantity: 1, name: 'M1 Mazesoba Dry Noodles',
        customization: 'Noodle size: Extra Large · Additional toppings: Kimchi, Spring onion',
        unit_price_cents: 1780, line_total_cents: 1780 },
      { quantity: 2, name: 'C1 Deep Fried Chicken (Karaage)', customization: 'Portion: 2 pcs',
        unit_price_cents: 600, line_total_cents: 1200 },
      { quantity: 1, name: 'Water', unit_price_cents: 200, line_total_cents: 200 },
    ];
    const jobs = [
      { ...base, receipt_type: 'KITCHEN', station_name: 'P2 Xprinter - Ramen & Dry Ramen', items: items.slice(0, 2) },
      { ...base, receipt_type: 'KITCHEN', station_name: 'FRIED FOOD', items: [items[2]] },
      { ...base, receipt_type: 'KITCHEN', station_name: 'DRINKS', items: [items[3]] },
      ...['Restaurant Copy', 'Customer Copy'].map(station_name =>
        ({ ...base, station_name, receipt_type: 'CUSTOMER RECEIPT', items })),
      { ...base, receipt_type: 'UNPAID BILL', station_name: 'AMOUNT DUE: SGD 59.47', items, payment_method: null },
    ];
    document.body.style.cssText = 'background:#ddd;display:grid;grid-template-columns:512px 512px;gap:12px;width:1036px';
    const labels = [];
    const original = CanvasRenderingContext2D.prototype.fillText;
    CanvasRenderingContext2D.prototype.fillText = function (text, ...args) {
      // The renderer repeats the draw list for each clipped raster strip.
      // Capture the first pass only so duplicate receipt rows remain detectable.
      if (this.getTransform().f === 0) {
        if (Math.min(this.measureText(text).width, args[2] ?? Infinity) > 494) throw Error('Receipt overflow: ' + text);
        if (labels[0]?.startsWith('***') && labels.includes('Table QR') && !this.font.includes('41px')) {
          throw Error('Small kitchen item or instruction: ' + text);
        }
        labels.push(text);
      }
      return original.call(this, text, ...args);
    };
    const outputs = [];
    for (const [customization, topping] of [
      ['Noodle size: Free Upsize', null],
      ['Noodle size: Extra Large · Additional toppings: Kimchi', 'Kimchi'],
    ]) {
      labels.length = 0;
      await renderMorinagaReceipt({ ...jobs[0], items: [{
        ...jobs[0].items[0], customization, notes: 'No oil, less salt',
      }] });
      assertRow(customization.split(' · ')[0]);
      assertRow('No oil, less salt');
      if (labels.includes('Additional toppings:') !== Boolean(topping)) throw Error('Incorrect toppings heading');
      if (topping) assertRow('+ ' + topping);
    }
    function assertRow(label) {
      if (!labels.includes(label)) throw Error('Missing receipt row: ' + label);
    }
    for (const [name, jp] of [
      ['R9 Kitakata-Style Flat Noodle Rich Soy Sauce Ramen', '喜多方風醤油ラーメン'],
      ['T4 Spicy Mapo Style Tsukemen', '麻婆魚介つけ麺'],
    ]) {
      labels.length = 0;
      await renderMorinagaReceipt({ ...jobs[0], items: [{ name, quantity: 1 }] });
      if (!labels.includes('*** Ramen & Tsukemen ***') || !labels.some(line => line.includes(jp))) {
        throw Error('Missing noodle station or translation: ' + name);
      }
    }
    for (const [title, jp] of [
      ['R3 Kotteri Collagen', 'こってり拉麺'],
      ['R6 Special KOTTERI Collagen', '特製こってり拉麺'],
    ]) {
      labels.length = 0;
      await renderMorinagaReceipt({ ...jobs[0], items: [{ name: title + ' Ramen', quantity: 1 }] });
      assertRow('1 x ' + title);
      assertRow('Ramen ' + jp);
    }
    for (const job of jobs) {
      labels.length = 0;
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
      document.body.append(canvas);
      outputs.push(labels.join('\n'));
    }
    return outputs;
  }, process.env.RECEIPT_LOGO || null);
  assert.equal(results.length, 6);
  const [ramen, food, drinks, restaurant, customer, unpaid] = results;
  for (const slip of [ramen, food, drinks]) {
    assert.match(slip, /TABLE C1/);
    assert.match(slip, /#3-143/);
    assert.match(slip, /[12] x /);
    assert.doesNotMatch(slip, /Subtotal|S\$/);
  }
  assert.match(ramen, /^1 x R3 KOTTERI Collagen\nRamen こってり拉麺$/m);
  for (const slip of [ramen, restaurant, customer, unpaid]) {
    assert.match(slip, /^Noodle size: Large\nAdditional toppings:\n\+ Boiled seasoned egg\n\+ Spring onion$/m);
  }
  assert.match(ramen, /1 x M1 Mazesoba[\s\S]*Noodle size: Extra Large\nAdditional toppings:\n\+ Kimchi\n\+ Spring onion/);
  assert.doesNotMatch(ramen, /Water|Chicken/);
  assert.match(food, /^\*\*\* FRIED FOOD \*\*\*[\s\S]*2 x C1 Deep Fried[\s\S]*Portion: 2 pcs/);
  assert.doesNotMatch(food, /Mazesoba|KOTTERI|Water/);
  assert.match(drinks, /^\*\*\* DRINKS \*\*\*[\s\S]*1 x Water/);
  assert.doesNotMatch(drinks, /Mazesoba|KOTTERI|Chicken/);
  assert.match(restaurant, /Restaurant Copy/);
  assert.match(customer, /Customer Copy/);
  assert.equal(restaurant.replace('Restaurant Copy', 'Customer Copy'), customer);
  assert.match(unpaid, /^\(UNPAID\)\nMORINAGA RAMEN IZAKAYA/);
  assert.doesNotMatch(unpaid, /Copy|TERMINAL|^PAID|AMOUNT DUE: SGD/m);
  assert.equal(unpaid.replace('(UNPAID)\n', '').replace('Amount due', 'Total'),
    customer.replace('Customer Copy\n', '').replace('TERMINAL\nS$59.47\n', ''));
  for (const bill of [restaurant, customer]) {
    assert.match(bill, /^Subtotal\nS\$49\.60\nGST \(9%\)\nS\$4\.91\nService Charge \(10%\)\nS\$4\.96\nTotal\nS\$59\.47$/m);
    assert.equal(bill.match(/^GST/gm)?.length, 1);
    assert.equal(bill.match(/^Service Charge/gim)?.length, 1);
  }
  for (const expected of ['1 x S$17.80', '2 x S$6.00', 'TERMINAL']) {
    assert.ok(customer.includes(expected), expected);
  }
  if (process.env.RECEIPT_PREVIEW) {
    await page.screenshot({ path: process.env.RECEIPT_PREVIEW, fullPage: true });
  }
  if (process.env.RAMEN_PREVIEW) {
    const slip = await page.$('canvas');
    await slip.screenshot({ path: process.env.RAMEN_PREVIEW });
  }
  if (process.env.UNPAID_PREVIEW) {
    const bills = await page.$$('canvas');
    await bills[5].screenshot({ path: process.env.UNPAID_PREVIEW });
  }
  if (process.env.KITCHEN_PREVIEW) {
    await page.evaluate(() => {
      document.querySelectorAll('canvas').forEach((c, i) => { if (i !== 1 && i !== 2) c.remove(); });
      document.body.style.cssText += ';align-items:start;margin:0;padding:24px;gap:24px;width:1048px;background:#eceae5';
    });
    await page.screenshot({ path: process.env.KITCHEN_PREVIEW, fullPage: true });
  }
  console.log('PASS: 3 grouped kitchen slips + 2 paid copies; separate itemised unpaid bill.');
} finally {
  await browser.close();
}
