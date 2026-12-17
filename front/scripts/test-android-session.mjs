// Exercise the exact Angular assets extracted from the Android package, offline.
import assert from 'node:assert/strict';
import { createRequire } from 'node:module';
import { resolve } from 'node:path';

const require = createRequire(import.meta.url);
const { chromium } = require(process.env.PLAYWRIGHT_PATH || 'playwright');
assert.ok(process.env.ANDROID_PUBLIC_DIR, 'Set ANDROID_PUBLIC_DIR to the APK assets/public folder');
const assets = resolve(process.env.ANDROID_PUBLIC_DIR);
const tenant = Number(process.env.SAKORIO_TENANT_ID);
assert.ok(tenant > 0, 'Set SAKORIO_TENANT_ID to the expected restaurant');
const browser = await chromium.launch({
  executablePath: process.env.CHROME_PATH,
  args: ['--host-resolver-rules=MAP * ~NOTFOUND', '--disable-background-networking'],
});
const origin = 'https://tablet.invalid';
try {
  for (const scenario of ['valid', 'expired', 'revoked', 'other tenant', 'no identity after refresh']) {
    const page = await browser.newPage({ offline: true, serviceWorkers: 'block' });
    page.setDefaultTimeout(10000);
    await page.addInitScript(() => {
      window.Capacitor = { isNativePlatform: () => true, Plugins: {} };
    });
    await page.routeWebSocket(/.*/, () => {});
    let refreshes = 0;
    const writes = [];
    await page.route('**/*', route => {
      const req = route.request();
      const url = new URL(req.url());
      if (url.origin === origin) {
        const path = url.pathname === '/' ? 'index.html' : url.pathname.slice(1);
        if (path.includes('..') || !/^[\w./-]+$/.test(path)) return route.abort();
        return route.fulfill({ path: resolve(assets, path) });
      }
      if (url.origin !== 'https://api.sakorio.com') return route.abort();
      if (url.pathname === '/refresh') {
        refreshes++;
        return route.fulfill({ status: scenario === 'revoked' ? 401 : 200, json: {} });
      }
      if (req.method() !== 'GET') writes.push(url.pathname);
      if (url.pathname === '/users/me') {
        const known = scenario === 'valid' || scenario === 'other tenant' ||
          (scenario === 'expired' && refreshes > 0);
        const user = { id: 1, role: 'owner', tenant_id: scenario === 'other tenant' ? tenant + 1 : tenant };
        return route.fulfill({ body: JSON.stringify(known ? user : null), contentType: 'application/json' });
      }
      return route.fulfill({ json: {} });
    });
    await page.goto(origin);
    const allowed = scenario === 'valid' || scenario === 'expired';
    await page.waitForURL(origin + (allowed ? '/dashboard' : '/login?tenant=' + tenant));
    await page.locator(allowed ? 'app-dashboard' : '#email').waitFor();
    assert.equal(refreshes, scenario === 'valid' ? 0 : 1);
    assert.deepEqual(writes, []);
    console.log('PASS:', scenario);
    await page.close();
  }
} finally {
  await browser.close();
}
