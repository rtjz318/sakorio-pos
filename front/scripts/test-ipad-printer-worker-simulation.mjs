import { readFileSync } from 'node:fs';
import { join } from 'node:path';
import vm from 'node:vm';
import ts from 'typescript';

const root = process.cwd();

function compileCommonJs(path) {
  const source = readFileSync(join(root, path), 'utf8');
  return ts.transpileModule(source, {
    compilerOptions: {
      module: ts.ModuleKind.CommonJS,
      target: ts.ScriptTarget.ES2022,
    },
  }).outputText;
}

function loadModule(path, requireMap = {}) {
  const sandbox = {
    exports: {},
    require: (name) => {
      if (requireMap[name]) return requireMap[name];
      throw new Error(`Unexpected require(${name}) while loading ${path}`);
    },
    TextEncoder,
    Uint8Array,
    setInterval,
    clearInterval,
    performance,
    console,
  };
  vm.createContext(sandbox);
  vm.runInContext(compileCommonJs(path), sandbox, { filename: path });
  return sandbox.exports;
}

const renderer = loadModule('src/app/services/escpos-receipt-renderer.ts');
const runnerModule = loadModule('src/app/services/ipad-printer-job-runner.ts', {
  './escpos-receipt-renderer': renderer,
});

const { runIpadPrintJob } = runnerModule;
const failures = [];

function assert(condition, message) {
  if (!condition) failures.push(message);
}

function makeJob(id, payload) {
  return {
    id,
    lease_token: `lease-token-${id}`,
    job_type: payload.receipt_type === 'CUSTOMER RECEIPT' ? 'customer_receipt' : 'kitchen_receipt',
    order_id: 9000 + id,
    kitchen_station_id: payload.receipt_type === 'CUSTOMER RECEIPT' ? null : 1,
    payload,
  };
}

async function runSuccessCase() {
  const events = [];
  const job = makeJob(1, {
    receipt_type: 'KITCHEN',
    station_name: 'Main Kitchen',
    order_id: 9001,
    table_name: 'T09',
    items: [
      {
        quantity: 1,
        name: 'Deep Fried Dumpling',
        notes: 'No chilli',
      },
    ],
  });

  const result = await runIpadPrintJob(job, {
    async printEscPos(jobId, bytes) {
      events.push(['print', jobId, bytes.length, bytes[0], bytes[1]]);
    },
    async complete(jobId, leaseToken) {
      events.push(['complete', jobId, leaseToken]);
    },
    async fail(jobId, leaseToken, error) {
      events.push(['fail', jobId, leaseToken, error]);
    },
  });

  assert(result.printed === true, 'success case should mark job printed');
  assert(result.error === null, 'success case should not return error');
  assert(result.byteLength > 40, 'success case should render non-empty ESC/POS bytes');
  assert(events.length === 2, 'success case should call print and complete only');
  assert(events[0][0] === 'print', 'success case first event should be print');
  assert(events[0][3] === 0x1b && events[0][4] === 0x40, 'success case should initialize ESC/POS');
  assert(events[1][0] === 'complete', 'success case should complete job');
  assert(events[1][2] === 'lease-token-1', 'success case should complete with lease token');
}

async function runCustomerReceiptCase() {
  const events = [];
  const job = makeJob(2, {
    receipt_type: 'CUSTOMER RECEIPT',
    station_name: 'Cashier',
    order_id: 9002,
    table_name: 'T03',
    currency_code: 'SGD',
    payment_method: 'terminal',
    subtotal_cents: 2800,
    tip_cents: 200,
    total_cents: 3000,
    items: [
      {
        quantity: 2,
        name: 'Daiyame Glass',
        line_total_cents: 2000,
      },
      {
        quantity: 1,
        name: 'Deep Fried C1 Dumpling',
        line_total_cents: 800,
      },
    ],
  });

  const result = await runIpadPrintJob(job, {
    async printEscPos(jobId, bytes) {
      events.push(['print', jobId, bytes.length]);
    },
    async complete(jobId, leaseToken) {
      events.push(['complete', jobId, leaseToken]);
    },
    async fail(jobId, leaseToken, error) {
      events.push(['fail', jobId, leaseToken, error]);
    },
  });

  assert(result.printed === true, 'customer receipt should print');
  assert(events.some((event) => event[0] === 'complete'), 'customer receipt should complete');
  assert(result.byteLength > 100, 'customer receipt should include totals and footer bytes');
}

async function runFailureCase() {
  const events = [];
  const job = makeJob(3, {
    receipt_type: 'KITCHEN',
    station_name: 'Main Kitchen',
    order_id: 9003,
    table_name: 'T05',
    items: [{ quantity: 1, name: 'Printer Failure Test' }],
  });

  const result = await runIpadPrintJob(job, {
    async printEscPos() {
      events.push(['print']);
      throw new Error('Simulated Bluetooth disconnect');
    },
    async complete(jobId, leaseToken) {
      events.push(['complete', jobId, leaseToken]);
    },
    async fail(jobId, leaseToken, error) {
      events.push(['fail', jobId, leaseToken, error]);
    },
  });

  assert(result.printed === false, 'failure case should not mark printed');
  assert(result.error === 'Simulated Bluetooth disconnect', 'failure case should preserve error');
  assert(events.length === 2, 'failure case should call print then fail');
  assert(events[0][0] === 'print', 'failure case first event should be print');
  assert(events[1][0] === 'fail', 'failure case should call fail endpoint');
  assert(events[1][1] === 3, 'failure case should fail the same job id');
  assert(events[1][2] === 'lease-token-3', 'failure case should fail with lease token');
}

async function runWorkerCase() {
  const writes = [], completed = [], failed = [];
  let releasePoll, offline = false, loseAck = true, reconnected = 0;
  let polls = 0;
  const queue = { RAMEN: [], OTHER: [] };
  const firstPoll = new Promise(resolve => { releasePoll = resolve; });
  const printer = {
    isNativeAvailable: true,
    refreshStatus: async () => ({ connected: !offline }),
    connect: async () => {
      reconnected++;
      offline = false;
      return { connected: true };
    },
    printEscPos: async (id, bytes, device) => {
      if (id === 4 && !failed.includes(id)) {
        offline = true;
        throw new Error('Bluetooth disconnected');
      }
      writes.push([device, id]);
    },
  };
  const http = {
    async post(url, body, { headers }) {
      const device = headers['X-Printer-Agent-Token'];
      if (url.endsWith('/lease?limit=5')) {
        polls++;
        if (polls === 1) return firstPoll;
        return queue[device].splice(0, 5);
      }
      const [, raw, action] = url.match(/jobs\/(\d+)\/(complete|fail)$/);
      const id = Number(raw);
      if (action === 'fail') { failed.push(id); return; }
      if (id === 3 && loseAck) { loseAck = false; throw new Error('Lost acknowledgement'); }
      completed.push(id);
      if (id === 1) queue.OTHER.push(...[2, 3].map(n => makeJob(n, { receipt_type: 'CUSTOMER RECEIPT' })));
    },
  };
  const workerModule = loadModule('src/app/services/ipad-printer-worker.service.ts', {
    '@angular/common/http': { HttpClient: http, HttpHeaders: class { constructor(values) { return values; } } },
    '@angular/core': {
      Injectable: () => () => {}, inject: value => value,
      signal: value => Object.assign(() => value, {
        set: next => { value = next; }, update: fn => { value = fn(value); },
      }),
    },
    rxjs: { firstValueFrom: value => value },
    '../../environments/environment': { environment: { apiUrl: '/api' } },
    './ipad-printer-job-runner': runnerModule,
    './xp80t-printer.service': { Xp80tPrinterService: printer },
  });
  const worker = new workerModule.IpadPrinterWorkerService();
  const flush = () => new Promise(resolve => setImmediate(resolve));
  worker.configureProfiles(Object.keys(queue).map(id => ({
    id, name: id, token: id, deviceId: id, deviceName: id,
  })));
  try {
    worker.startAll(60000); // No interval can help the event-driven path.
    await flush();
    queue.RAMEN.push(makeJob(1, { receipt_type: 'KITCHEN' }));
    worker.wake(9001);
    worker.wake(9001);
    await flush();
    assert(!writes.length, 'a busy station must not start overlapping leases');
    releasePoll([]);
    await flush();
    assert(JSON.stringify(writes) === JSON.stringify([['RAMEN', 1], ['OTHER', 2], ['OTHER', 3]]),
      'payment during an empty poll should immediately drain prep and unlock both copies');
    assert(failed.join() === '3', 'a failed acknowledgement must be reported');
    const timing = worker.profileStatuses().RAMEN.firstSlip;
    assert(timing?.orderId === 9001 && timing.beforeSendMs >= 0 && timing.bluetoothMs >= 0,
      'the first paid slip must report queue and Bluetooth timings separately');
    queue.OTHER.push(makeJob(3, { receipt_type: 'CUSTOMER RECEIPT' }));
    worker.wake();
    await flush();
    assert(writes.length === 3 && completed.join() === '1,2,3', 're-lease must retry the ACK without printing twice');
    queue.RAMEN.push(makeJob(4, {}));
    worker.wake();
    await flush();
    assert(failed.join() === '3,4', 'a disconnected write should be eligible for retry');
    queue.RAMEN.push(makeJob(4, {}));
    worker.wake();
    await flush();
    assert(reconnected > 0 && completed.join() === '1,2,3,4', 'the reconnect must deliver the unsent item');
    const beforeStop = polls;
    worker.wake();
    worker.wake();
    worker.stopAll();
    await flush();
    worker.wake();
    await flush();
    assert(polls <= beforeStop + 2, 'stopping must discard queued wake-ups');
  } finally {
    worker.stopAll();
  }
}

await runWorkerCase();
console.log('[ipad-printer-sim] Immediate pickup, two stations, lost ACK, reconnect and stop checked');

await runSuccessCase();
console.log('[ipad-printer-sim] XP80T-W01 OK — leased kitchen job prints and completes');

await runCustomerReceiptCase();
console.log('[ipad-printer-sim] XP80T-W02 OK — customer receipt prints and completes');

await runFailureCase();
console.log('[ipad-printer-sim] XP80T-W03 OK — Bluetooth failure marks job failed for retry');

if (failures.length) {
  console.error('[ipad-printer-sim] failed');
  for (const failure of failures) console.error(`- ${failure}`);
  process.exit(1);
}

console.log('[ipad-printer-sim] all no-hardware iPad printer worker simulations passed');
