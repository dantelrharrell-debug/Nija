const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const vm = require('node:vm');

const html = fs.readFileSync(path.join(__dirname, '../revenue_command_center/index.html'), 'utf8');
const firstScript = html.match(/<script>([\s\S]*?)<\/script>/)[1];

function boot(raw) {
  const element = () => ({append() {}, setAttribute() {}});
  const nodes = new Map();
  const context = vm.createContext({
    document: {
      getElementById(key) {
        if (!nodes.has(key)) nodes.set(key, element());
        return nodes.get(key);
      },
      createElement: element,
    },
    localStorage: {getItem: () => raw, setItem() {}},
  });
  vm.runInContext(firstScript, context);
  return {context, nodes};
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
  const {nodes} = boot(JSON.stringify(complete));
  assert.equal(nodes.get('profit').textContent, 'Provisional net operating profit: 75.00 USD. 3.00 USD per verified unique visitor.');
  assert.match(nodes.get('prior').textContent, /^Unavailable/);
});

test('holds a comparison period with any blank or missing monetary input', () => {
  for (const key of Object.keys(complete).filter(key => key.includes(' USD'))) {
    assert.match(boot(JSON.stringify({...complete, [key]: ''})).nodes.get('profit').textContent, /^Unavailable/);
    const data = {...complete};
    delete data[key];
    assert.match(boot(JSON.stringify(data)).nodes.get('profit').textContent, /^Unavailable/);
  }
});

test('only explicit zero is reported as zero and a valid loss remains visible', () => {
  const zero = Object.fromEntries(Object.entries(complete).map(([key, value]) => [key, key.includes(' USD') ? '0' : value]));
  assert.match(boot(JSON.stringify(zero)).nodes.get('profit').textContent, /0\.00 USD\. 0\.00 USD per verified/);
  assert.match(boot(JSON.stringify({...zero, 'Refunds USD-0': '5'})).nodes.get('profit').textContent, /-5\.00 USD\. -0\.20 USD per verified/);
});

test('a missing, unsafe, zero, or fractional visitor denominator cannot show a ratio', () => {
  for (const value of ['', '0', '25.5', '-5', '9007199254740992']) {
    const {nodes} = boot(JSON.stringify({...complete, 'Visitors-0': value}));
    assert.match(nodes.get('profit').textContent, /75\.00 USD\. Per visitor unavailable/);
  }
});

test('invalid amounts fail closed; old saved list-price counts and corrupt storage cannot report profit', () => {
  for (const value of ['NaN', '-1', '1.001', '1e2', '1000000000000', ' ']) {
    assert.match(boot(JSON.stringify({...complete, 'Refunds USD-0': value})).nodes.get('profit').textContent, /^Unavailable/);
  }
  for (const raw of ['{', 'null', '[1]', JSON.stringify({'Visitors-0': '25', 'Course purchases-0': '5'})]) {
    assert.match(boot(raw).nodes.get('profit').textContent, /^Unavailable/);
  }
});
