const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const vm = require('node:vm');

const html = fs.readFileSync(path.join(__dirname, '../revenue_command_center/index.html'), 'utf8');
const firstScript = html.match(/<script>([\s\S]*?)<\/script>/)[1];

test('ships one valid dashboard document with unambiguous controls', () => {
  assert.equal((html.match(/<!doctype html>/gi) || []).length, 1);
  assert.equal((html.match(/<main(?:\s|>)/gi) || []).length, 1);
  const ids = [...html.matchAll(/\sid="([^"]+)"/g)].map(match => match[1]);
  assert.equal(new Set(ids).size, ids.length);
  for (const id of ['week-ending', 'bind-0', 'bind-1', 'profit', 'prior', 'metrics']) {
    assert.ok(ids.includes(id), 'Missing dashboard control: ' + id);
  }
});

function boot(raw, now = '2028-03-02T12:00:00Z') {
  const inputs = new Map();
  const element = () => ({append() {}, setAttribute(name, value) {
    if (name === 'aria-label') inputs.set(value, this);
  }});
  const nodes = new Map();
  const downloads = [];
  class TestDate extends Date {
    constructor(...args) { super(...(args.length ? args : [now])); }
  }
  const context = vm.createContext({
    Date: TestDate,
    Blob,
    URL: {
      createObjectURL(blob) { downloads.push(blob); return 'blob:fixture'; },
      revokeObjectURL() {},
    },
    document: {
      getElementById(key) {
        if (!nodes.has(key)) nodes.set(key, element());
        return nodes.get(key);
      },
      createElement(tag) { return tag === 'a' ? {click() {}} : element(); },
    },
    localStorage: {getItem: () => raw, setItem() {}},
  });
  vm.runInContext(firstScript, context);
  return {context, nodes, inputs, downloads};
}

function bind(raw, period = 0, weekEnding = '2026-11-29') {
  const app = boot(raw);
  const input = app.nodes.get('week-ending');
  input.value = weekEnding;
  input.oninput();
  app.nodes.get('bind-' + period).onclick();
  return app;
}

const complete = {
  'Visitors-0': '25',
  'Gross recognized revenue USD-0': '99.99',
  'Course purchases-0': '900',
  'Trading IQ purchases-0': '8',
  'Refunds USD-0': '10',
  'Payment fees USD-0': '2.99',
  'Fulfillment costs USD-0': '5.25',
  'Marketing spend USD-0': '0',
  'Other attributable costs USD-0': '6.75',
};

test('uses recognized revenue and complete cost evidence, not list-price purchase counts', () => {
  const {nodes} = bind(JSON.stringify(complete));
  assert.equal(nodes.get('profit').textContent, 'Provisional net operating profit: 75.00 USD. 3.00 USD per verified unique visitor.');
  assert.match(nodes.get('prior').textContent, /^Unavailable/);
});

test('holds a comparison period with any blank or missing monetary input', () => {
  for (const key of Object.keys(complete).filter(key => key.includes(' USD'))) {
    assert.match(bind(JSON.stringify({...complete, [key]: ''})).nodes.get('profit').textContent, /^Unavailable/);
    const data = {...complete};
    delete data[key];
    assert.match(bind(JSON.stringify(data)).nodes.get('profit').textContent, /^Unavailable/);
  }
});

test('only explicit zero is reported as zero and a valid loss remains visible', () => {
  const zero = Object.fromEntries(Object.entries(complete).map(([key, value]) => [key, key.includes(' USD') ? '0' : value]));
  assert.match(bind(JSON.stringify(zero)).nodes.get('profit').textContent, /0\.00 USD\. 0\.00 USD per verified/);
  assert.match(bind(JSON.stringify({...zero, 'Refunds USD-0': '5'})).nodes.get('profit').textContent, /-5\.00 USD\. -0\.20 USD per verified/);
});

test('a missing, unsafe, zero, or fractional visitor denominator cannot show a ratio', () => {
  for (const value of ['', '0', '25.5', '-5', '9007199254740992']) {
    const {nodes} = bind(JSON.stringify({...complete, 'Visitors-0': value}));
    assert.match(nodes.get('profit').textContent, /75\.00 USD\. Per visitor unavailable/);
  }
});

test('invalid amounts fail closed; old saved list-price counts and corrupt storage cannot report profit', () => {
  for (const value of ['NaN', '-1', '1.001', '1e2', '1000000000000', ' ']) {
    assert.match(bind(JSON.stringify({...complete, 'Refunds USD-0': value})).nodes.get('profit').textContent, /^Unavailable/);
  }
  for (const raw of ['{', 'null', '[1]', JSON.stringify({'Visitors-0': '25', 'Course purchases-0': '5'})]) {
    assert.match(boot(raw).nodes.get('profit').textContent, /^Unavailable/);
  }
});


test('legacy values remain visible but cannot create an undated or unattested summary', () => {
  const {nodes, inputs} = boot(JSON.stringify(complete));
  assert.equal(inputs.get('Gross recognized revenue USD, selected week').value, '99.99');
  assert.match(nodes.get('profit').textContent, /choose a valid reporting week/);
  const week = nodes.get('week-ending');
  week.value = '2026-11-29';
  week.oninput();
  assert.match(nodes.get('profit').textContent, /reconcile and bind/);
  assert.equal(nodes.get('window-0').textContent, '2026-11-23 to 2026-11-29 (Pacific Time)');
  assert.equal(nodes.get('window-1').textContent, '2026-11-16 to 2026-11-22 (Pacific Time)');
});

test('changing a bound calculation input invalidates only that period', () => {
  const both = {...complete, ...Object.fromEntries(Object.entries(complete).map(([key, value]) => [key.replace(/-0$/, '-1'), value]))};
  const {nodes, inputs} = bind(JSON.stringify(both));
  nodes.get('bind-1').onclick();
  assert.match(nodes.get('prior').textContent, /75\.00 USD/);
  const amount = inputs.get('Refunds USD, selected week');
  amount.value = '20';
  amount.oninput();
  assert.match(nodes.get('profit').textContent, /reconcile and bind/);
  assert.match(nodes.get('prior').textContent, /75\.00 USD/);
  nodes.get('bind-0').onclick();
  assert.match(nodes.get('profit').textContent, /65\.00 USD/);
});

test('switching the reporting week invalidates both bindings and cannot resurrect stale values', () => {
  const both = {...complete, ...Object.fromEntries(Object.entries(complete).map(([key, value]) => [key.replace(/-0$/, '-1'), value]))};
  const {nodes} = bind(JSON.stringify(both));
  nodes.get('bind-1').onclick();
  const week = nodes.get('week-ending');
  for (const val of ['2026-12-06', '2026-11-29']) {
    week.value = val;
    week.oninput();
    for (const output of ['profit', 'prior']) assert.match(nodes.get(output).textContent, /reconcile and bind/);
  }
});

test('strict date validation, leap day and Pacific DST dates do not shift the windows', () => {
  for (const value of ['2026-02-29', '2026-2-28', '2026-13-01', 'invalid', {}]) {
    const {nodes} = bind(JSON.stringify(complete), 0, value);
    assert.equal(nodes.get('bind-0').disabled, true);
    assert.match(nodes.get('profit').textContent, /choose a valid reporting week/);
  }
  const leap = bind(JSON.stringify(complete), 0, '2028-02-29');
  assert.equal(leap.nodes.get('window-0').textContent, '2028-02-23 to 2028-02-29 (Pacific Time)');
  const dst = bind(JSON.stringify(complete), 0, '2026-11-03');
  assert.equal(dst.nodes.get('window-0').textContent, '2026-10-28 to 2026-11-03 (Pacific Time)');
});

test('a stored binding does not authorize modified financial inputs or a new date', () => {
  const {context} = bind(JSON.stringify(complete));
  const saved = vm.runInContext('JSON.stringify(state)', context);
  assert.match(boot(saved).nodes.get('profit').textContent, /75\.00 USD/);
  for (const change of [{weekEnding: '2026-12-13'}, {'Visitors-0': '1'}, {'Refunds USD-0': '0'}]) {
    assert.match(boot(JSON.stringify({...JSON.parse(saved), ...change})).nodes.get('profit').textContent, /reconcile and bind/);
  }
});

test('requires all seven days to be complete in Pacific Time', () => {
  const {nodes} = boot(JSON.stringify(complete), '2026-12-02T07:59:59Z');
  const week = nodes.get('week-ending');
  for (const value of ['2026-12-01', '2026-12-02']) {
    week.value = value;
    week.oninput();
    assert.equal(nodes.get('bind-0').disabled, true);
    assert.match(nodes.get('profit').textContent, /^Unavailable/);
  }
  week.value = '2026-11-30';
  week.oninput();
  nodes.get('bind-0').onclick();
  assert.equal(nodes.get('bind-0').disabled, false);
  assert.match(nodes.get('profit').textContent, /75\.00 USD/);
});

test('exports the owner-selected dates, not a different rolling period', async () => {
  const {downloads, nodes} = boot(JSON.stringify(complete));
  nodes.get('export').onclick();
  assert.equal(downloads.length, 0);
  const ending = nodes.get('week-ending');
  ending.value = '2026-11-29';
  ending.oninput();
  nodes.get('export').onclick();
  assert.equal(downloads.length, 1);
  const payload = JSON.parse(await downloads[0].text());
  assert.deepEqual(payload.periods, [['2026-11-23', '2026-11-29'], ['2026-11-16', '2026-11-22']]);
  assert.equal(payload.timezone, 'America/Los_Angeles');
  assert.equal(payload.provisional, true);
});
