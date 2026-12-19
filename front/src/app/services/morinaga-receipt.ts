import type { EscposReceiptPayload } from './escpos-receipt-renderer';

// 80 mm Epson models can have either 512 or 576 printable dots. Centre the
// narrower raster on both. Rendering the glyphs here avoids printer code pages.
const WIDTH = 512;
const MARGIN = 9;
const INNER = WIDTH - MARGIN * 2;
const STRIP = 128;
const KITCHEN_TEXT = { size: 41, bold: true };
const japanese: Record<string, string> = {
  A1: 'キムチ', A2: 'たこわさ', A3: '鰊の麹漬け', A4: 'イカの塩辛',
  A5: 'チャンジャ', A6: '梅水晶', A7: 'さっぱり生姜風味きゅうり和え', A8: '柚子大根漬物',
  A9: '冷奴', A10: '坦々豆腐', A11: '煮卵', A12: '枝豆', A13: 'おつまみメンマ',
  A14: '水餃子ポン酢ソース', A15: 'ピリ辛ネギチャーシュー', A16: '炙りチャーシュー',
  B1: 'もやし炒め', B2: '麻婆豆腐', B3: 'エビと木耳の玉子炒め',
  B4: '豚ハツニラもやし', B5: '豚レバニラ', B6: '焼き餃子',
  C1: '鶏唐揚げ', C2: '鶏唐揚げ 油淋鶏ソース', C3: '揚げ餃子', C4: 'エビマヨ', C5: 'エビチリ',
  D1: 'フレンチフライ', D2: '十勝ごぼう揚げ', D3: 'クリームコロッケ', D4: 'たこの唐揚げ',
  D5: '粗挽きソーセージ', D6: '甘えび唐揚げ', D7: 'メヒカリ唐揚げ',
  R1: '豚骨拉麺', R2: '和風豚骨拉麺', R3: 'こってり拉麺', R4: '特製豚骨拉麺',
  R5: '特製和風豚骨拉麺', R6: '特製こってり拉麺', R7: '豚骨醤油拉麺', R8: '特製豚骨醤油拉麺',
  R9: '喜多方風醤油ラーメン',
  T1: '魚介系つけ麺', T2: 'スパイシーつけ麺', T3: '特製もりそば（つけ麺）', T4: '麻婆魚介つけ麺', M1: '油そば',
  'Green Tea': '緑茶', 'Oolong Tea': 'ウーロン茶', 'Coca-Cola': 'コカ・コーラ',
  'Coca-Cola Zero': 'コカ・コーラ ゼロ', Sprite: 'スプライト', Calpis: 'カルピス',
  'Bottled Water': '水', Water: '水',
};

function localTime(value?: string): string {
  if (!value) return '';
  const date = new Date(/[zZ]|[+-]\d\d:\d\d$/.test(value) ? value : value + 'Z');
  if (Number.isNaN(date.getTime())) return '';
  return new Intl.DateTimeFormat('en-SG', {
    timeZone: 'Asia/Singapore', day: '2-digit', month: '2-digit', year: '2-digit',
    hour: 'numeric', minute: '2-digit', hour12: true,
  }).format(date).toUpperCase();
}

let cachedLogo: { name: string; image: Promise<HTMLImageElement | null> } | undefined;

function loadLogo(name?: string): Promise<HTMLImageElement | null> | null {
  if (!name || !/^[\w-]+\.(jpg|jpeg|png|webp)$/i.test(name)) return null;
  if (cachedLogo?.name === name) return cachedLogo.image;
  const image = new Promise<HTMLImageElement | null>((resolve) => {
    const logo = new Image();
    logo.crossOrigin = 'anonymous';
    const timeout = setTimeout(() => resolve(null), 1200);
    logo.onload = () => { clearTimeout(timeout); resolve(logo); };
    logo.onerror = () => { clearTimeout(timeout); resolve(null); };
    logo.src = 'https://api.sakorio.com/uploads/3/logo/' + name;
  }).then(logo => {
    if (!logo && cachedLogo?.name === name) cachedLogo = undefined;
    return logo;
  });
  cachedLogo = { name, image };
  return image;
}

type Draw = (ctx: CanvasRenderingContext2D) => void;
type Style = { size?: number; bold?: boolean; center?: boolean; price?: string; fit?: boolean };

function customizationRows(summary?: string | null): string[] {
  // Product questions are separated by middle dots. Only the toppings answer
  // is a comma-separated list; leave punctuation in other answers and notes alone.
  return (summary || '').split(' · ').flatMap(answer => {
    const toppings = /^Additional toppings:\s*(.*)$/i.exec(answer.trim());
    if (!toppings) return [answer];
    const choices = toppings[1].split(',').map(value => value.trim()).filter(Boolean);
    return choices.length ? ['Additional toppings:', ...choices.map(value => '+ ' + value)] : [];
  });
}

function paperContext(): CanvasRenderingContext2D {
  const canvas = document.createElement('canvas');
  canvas.width = WIDTH;
  canvas.height = STRIP;
  canvas.lang = 'ja';
  const context = canvas.getContext('2d', { willReadFrequently: true });
  if (!context) throw new Error('Receipt drawing is unavailable.');
  return context;
}

// Print integer-sized modules with a four-module quiet zone, even on
// printers without a built-in QR command. No staff or session URLs.
export async function renderTableQrLabel(name: string, url: string): Promise<Uint8Array> {
  const qr = (await import('qrcode')).default;
  const { modules } = qr.create(url, { errorCorrectionLevel: 'M' });
  const scale = Math.floor((WIDTH - 32) / (modules.size + 8));
  const left = (WIDTH - modules.size * scale) / 2;
  const top = 92 + 4 * scale;
  const bottom = top + (modules.size + 4) * scale;
  const ctx = paperContext();
  return rasterize(ctx, [c => {
    c.textAlign = 'center';
    c.font = 'bold 60px Arial, sans-serif';
    c.fillText(/^table\s/i.test(name) ? name : 'Table ' + name, WIDTH / 2, 71, INNER);
    for (let row = 0; row < modules.size; row++) {
      for (let col = 0; col < modules.size; col++) {
        if (modules.data[row * modules.size + col]) {
          c.fillRect(Math.floor(left) + col * scale, top + row * scale, scale, scale);
        }
      }
    }
    c.font = 'bold 32px Arial, sans-serif';
    c.fillText('Scan To Order', WIDTH / 2, bottom + 32);
  }], bottom + 53);
}

// Lay out once, then print bounded-height strips, even for long bills.
export async function renderMorinagaReceipt(p: EscposReceiptPayload): Promise<Uint8Array> {
  const ctx = paperContext();
  const draw: Draw[] = [];
  let y = 12;
  function rule() {
    const top = y + 6;
    draw.push(c => c.fillRect(MARGIN, top, INNER, 2));
    y += 15;
  }
  function row(text: string, { size = 21, bold, center, price, fit }: Style = {}) {
    const font = `${bold ? 700 : 500} ${size}px Arial, sans-serif`;
    ctx.font = font;
    const width = INNER - (price ? Math.ceil(ctx.measureText(price).width) + 14 : 0);
    // Allow modest horizontal compression without reducing the chef's reading height.
    const lines: string[] = [];
    let line = '';
    const wrapWidth = fit ? width * 1.35 : width;
    for (const word of text.trim().split(/\s+/)) {
      const next = line ? line + ' ' + word : word;
      if (ctx.measureText(next).width <= wrapWidth) {
        line = next;
        continue;
      }
      if (line) lines.push(line);
      line = '';
      for (const char of word) {
        if (line && ctx.measureText(line + char).width > wrapWidth) {
          lines.push(line);
          line = '';
        }
        line += char;
      }
    }
    if (line) lines.push(line);
    lines.forEach((label, i) => {
      const baseline = y + size;
      draw.push(c => {
        c.font = font;
        c.textAlign = center ? 'center' : 'left';
        c.fillText(label, center ? WIDTH / 2 : MARGIN, baseline, fit ? width : undefined);
        if (!i && price) {
          c.textAlign = 'right';
          c.fillText(price, WIDTH - MARGIN, baseline);
        }
      });
      y += Math.ceil(size * 1.29);
    });
  }
  const unpaid = p.receipt_type === 'UNPAID BILL';
  const bill = unpaid || p.receipt_type === 'CUSTOMER RECEIPT';
  const table = (p.table_name || 'Counter').replace(/^table\s+/i, '').toUpperCase();
  const number = p.order_number || '#' + p.order_id;
  const stamp = localTime(p.submitted_at);
  const money = (cents = 0) => (p.currency_code && p.currency_code !== 'SGD' ? p.currency_code + ' ' : 'S$') +
    (cents / 100).toFixed(2);
  if (bill) {
    if (unpaid) {
      row('(UNPAID)', { center: true, bold: true, size: 41 });
      rule();
    }
    const logo = await loadLogo(p.logo_filename);
    if (logo) {
      const scale = Math.min(150 / logo.naturalWidth, 115 / logo.naturalHeight);
      const w = logo.naturalWidth * scale, h = logo.naturalHeight * scale;
      const top = y;
      draw.push(c => c.drawImage(logo, (WIDTH - w) / 2, top, w, h));
      y += Math.ceil(h) + 6;
    }
    row((p.tenant_name || '').toUpperCase(), { center: true, bold: true, size: 23 });
    row(p.address || '', { center: true, size: 19 });
    row('Thank you for visiting our restaurant!', { center: true });
    row('Quattro - 21 Pte. Ltd.', { center: true });
    row(p.registration || '202002300E', { center: true });
    y += 8;
    if (!unpaid) row(p.station_name || 'Customer Copy', { center: true, bold: true, size: 25 });
    y += 9;
    row(`Order: TABLE ${table}    ${number}`, { bold: true });
    row(`POS: ${p.order_source || 'Sakorio'}`);
  } else {
    const name = p.items?.[0]?.name || '';
    const station = /^(R[1-9]|T[1-4]|M1)\s/i.test(name)
      ? 'Ramen & Tsukemen' : (p.station_name || 'Kitchen').replace(/\s*[—–-]\s*Printer \d+$/i, '');
    row(`*** ${station} ***`, { center: true, bold: true, size: 24 });
    row(number, { center: true, bold: true, size: 42 });
    row(`TABLE ${table}`, { ...KITCHEN_TEXT, center: true });
    y += 21;
    row(stamp, { size: 24 });
    row(p.order_source || 'Sakorio POS', { bold: true });
  }
  rule();
  for (const [index, item] of (p.items || []).entries()) {
    if (!bill && index > 0) {
      // Leave one chef-sized blank line between dishes, never between toppings.
      y += KITCHEN_TEXT.size;
      rule();
    }
    const name = item.name || '';
    const jp = /[ぁ-鿿]/u.test(name) ? '' : japanese[name.split(' ')[0]] || japanese[name] || '';
    const qty = item.quantity || 1;
    if (bill) {
      row([name, jp].filter(Boolean).join(' '), { price: money(item.line_total_cents) });
      row(`${qty} x ${money(item.unit_price_cents ?? (item.line_total_cents || 0) / qty)}`, { size: 19 });
    } else {
      const kotteri = jp && /^(.*\bKotteri Collagen) (Ramen)$/i.exec(name.trim());
      if (kotteri) {
        row(`${qty} x ${kotteri[1]}`, { ...KITCHEN_TEXT, fit: true });
        row(`${kotteri[2]} ${jp}`, { ...KITCHEN_TEXT, fit: true });
      } else {
        row(`${qty} x ${name} ${jp}`, KITCHEN_TEXT);
      }
      if (item.customization || item.modifiers || item.notes) y += 9;
    }
    for (const detail of [...customizationRows(item.customization), item.modifiers, item.notes]) {
      if (detail) row(detail, bill ? { size: 19 } : KITCHEN_TEXT);
    }
    if (bill) y += 10;
  }
  if (!bill && p.order_notes) row('Note: ' + p.order_notes, KITCHEN_TEXT);
  rule();
  if (bill) {
    row('Subtotal', { bold: true, price: money(p.subtotal_cents) });
    if (p.tax_cents) {
      // The server's GST total already includes the tax on service.
      const rate = p.tax_rate_percent ? ` (${p.tax_rate_percent}%)` : '';
      row('GST' + rate + (p.tax_included ? ' (included)' : ''), { price: money(p.tax_cents) });
    }
    if (p.service_charge_cents) {
      const rate = p.service_charge_percent ? ` (${p.service_charge_percent}%)` : '';
      row('Service Charge' + rate, { price: money(p.service_charge_cents) });
    }
    if (p.tip_cents) row('Tip', { price: money(p.tip_cents) });
    rule();
    row(unpaid ? 'Amount due' : 'Total', { bold: true, size: 30, price: money(p.total_cents) });
    if (!unpaid) row((p.payment_method || 'Paid').replace(/_/g, ' ').toUpperCase(), { price: money(p.total_cents) });
    rule();
    row(stamp, { center: true, size: 19 });
    if (p.phone) row('Tel: ' + p.phone, { center: true, size: 19 });
  }
  return rasterize(ctx, draw, y + 10);
}

function rasterize(ctx: CanvasRenderingContext2D, draw: Draw[], height: number): Uint8Array {
  const start = [0x1b, 0x40, 0x1b, 0x61, 1];
  const end = [0x1b, 0x64, 4, 0x1d, 0x56, 0]; // feed past the cutter, full cut
  const stride = WIDTH / 8;
  // Send a short first raster command so the printer can start after 2 KB,
  // without waiting for a full 8 KB strip. Keep the remaining strips large.
  const firstRows = Math.min(32, height);
  const strips = 1 + Math.ceil((height - firstRows) / STRIP);
  const bytes = new Uint8Array(start.length + strips * 8 + stride * height + end.length);
  bytes.set(start);
  let cursor = start.length;
  for (let top = 0; top < height;) {
    const rows = top === 0 ? firstRows : Math.min(STRIP, height - top);
    ctx.fillStyle = 'white';
    ctx.fillRect(0, 0, WIDTH, STRIP);
    ctx.fillStyle = 'black';
    ctx.save();
    ctx.translate(0, -top);
    for (const paint of draw) paint(ctx);
    ctx.restore();
    const pixels = ctx.getImageData(0, 0, WIDTH, rows).data;
    bytes.set([0x1d, 0x76, 0x30, 0, stride, 0, rows, 0], cursor);
    cursor += 8;
    for (let i = 0; i < pixels.length; i += 4) {
      if (pixels[i] * 3 + pixels[i + 1] * 6 + pixels[i + 2] < 1650) {
        bytes[cursor + (i >> 5)] |= 0x80 >> ((i >> 2) & 7);
      }
    }
    cursor += stride * rows;
    top += rows;
  }
  bytes.set(end, cursor);
  return bytes;
}
