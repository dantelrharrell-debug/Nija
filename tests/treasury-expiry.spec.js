// Offline browser regressions against the actual dashboard; no production access.
const { test, expect } = require('@playwright/test');
const fs = require('node:fs');
const path = require('node:path');
const html = fs.readFileSync(path.join(__dirname, '../revenue_command_center/index.html'), 'utf8');
const origin = 'http://treasury.test';
const checked = new Date('2026-11-30T12:00:00Z');
const valid = {
  status: 'planning_only', execution_authorized: false, surplus_cents: 500,
  allocations_cents: {ai_research:100, expansion:100, additional_reserves:100, long_term_assets:100, owner_distributions:100},
  server_checked_at: checked.toISOString(),
  evidence_expires_at: new Date(+checked + 60000).toISOString()
};
async function setup(page) {
  let reply = {json: valid};
  await page.clock.install({time: checked});
  await page.route('**/*', route => route.abort());
  await page.route(origin + '/', route => route.fulfill({contentType:'text/html',body:html}));
  await page.route(origin + '/api/treasury', route => route.fulfill(reply));
  await page.goto(origin + '/');
  await expect(page.locator('#treasury-allocations tr')).toHaveCount(5);
  return next => {reply=next;};
}
test('expiry clears allocation and surplus automatically', async ({page}) => {
  await setup(page);
  await page.clock.fastForward(61000);
  await expect(page.locator('#treasury-allocations tr')).toHaveCount(0);
  await expect(page.locator('#treasury-surplus')).toBeEmpty();
});
for (const status of [401, 503]) {
  test('refresh fails closed on HTTP '+status, async ({page}) => {
    const reply=await setup(page);
    reply({status,body:''});
    await page.locator('#treasury-refresh').click();
    await expect(page.locator('#treasury-status')).toContainText('unavailable');
    await expect(page.locator('#treasury-allocations tr')).toHaveCount(0);
    await expect(page.locator('#treasury-surplus')).toBeEmpty();
  });
}
test('missing expiry fails closed', async ({page}) => {
  const reply=await setup(page);
  const { evidence_expires_at, ...invalid }=valid;
  reply({json:invalid});
  await page.locator('#treasury-refresh').click();
  await expect(page.locator('#treasury-status')).toContainText('unavailable');
  await expect(page.locator('#treasury-allocations tr')).toHaveCount(0);
});
test('hidden page clears and visible page revalidates', async ({page}) => {
  const reply=await setup(page);
  await page.evaluate(() => {
    Object.defineProperty(document,'hidden',{configurable:true,value:true});
    document.dispatchEvent(new Event('visibilitychange'));
  });
  await expect(page.locator('#treasury-allocations tr')).toHaveCount(0);
  reply({status:503,body:''});
  await page.evaluate(() => {
    Object.defineProperty(document,'hidden',{configurable:true,value:false});
    document.dispatchEvent(new Event('visibilitychange'));
  });
  await expect(page.locator('#treasury-status')).toContainText('unavailable');
  await expect(page.locator('#treasury-allocations tr')).toHaveCount(0);
});
test('restored page revalidates', async ({page}) => {
  const reply=await setup(page);
  reply({status:503,body:''});
  await page.evaluate(()=>window.dispatchEvent(new PageTransitionEvent('pageshow',{persisted:true})));
  await expect(page.locator('#treasury-status')).toContainText('unavailable');
  await expect(page.locator('#treasury-allocations tr')).toHaveCount(0);
});
