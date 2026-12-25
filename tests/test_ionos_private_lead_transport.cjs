"use strict";
const assert = require("node:assert/strict");
const { randomBytes, randomUUID } = require("node:crypto");
const { test } = require("node:test");
const { forwardLead } = require("../integrations/ionos/private_lead_transport.cjs");

const config = { origin: "https://isolated-lead-fixture.onrender.com", token: randomBytes(32).toString("hex") };
const record = {
  event_id: "evt_" + randomUUID(), created: new Date().toISOString(),
  submitted_at: new Date().toISOString(), email: "qa@example.com",
  form_name: "free_trader_assessment", consent_detail: { ai_voice_claimed: true },
};
const decision = { crm_allowed: true, receipt_requested: false, email_suppressed: true };

test("private transport binds the authoritative event and rejects redirects", async () => {
  const receipt = await forwardLead(record, decision, config, async (url, options) => {
    assert.equal(url, config.origin + "/api/leads/intake");
    assert.equal(options.redirect, "error");
    assert.equal(options.headers.Authorization, "Bearer " + config.token);
    const payload = JSON.parse(options.body);
    assert.equal(payload.source_event_id, record.event_id);
    assert.equal(payload.source_created_at, record.created);
    assert.equal(payload.consent_ai_voice, false);
    assert.equal(payload.email_suppressed, true);
    return { status: 201, json: async () => ({ accepted: true, source_event_id: record.event_id,
      lead_id: "a".repeat(16) }) };
  });
  assert.deepEqual(receipt, { state: "accepted", lead_id: "a".repeat(16) });
});

test("mismatched receipts and uncertain transport outcomes leave the claim retryable", async () => {
  const mismatch = await forwardLead(record, decision, config, async () => ({
    status: 200, json: async () => ({ accepted: true, source_event_id: "mismatch", lead_id: "a".repeat(16) }),
  }));
  assert.deepEqual(mismatch, { state: "retryable" });
  assert.deepEqual(await forwardLead(record, decision, config, async () => { throw new Error(); }),
    { state: "retryable" });
});

test("invalid destination, missing suppression evidence and auth rejection are held", async () => {
  const doNotSend = () => assert.fail("must not contact the provider");
  assert.deepEqual(await forwardLead(record, decision, { ...config, origin: "https://example.com" }, doNotSend),
    { state: "needs_review" });
  assert.deepEqual(await forwardLead(record, { ...decision, email_suppressed: undefined }, config, doNotSend),
    { state: "needs_review" });
  assert.deepEqual(await forwardLead(record, decision, config, async () => ({ status: 401 })),
    { state: "needs_review" });
});

test("valid campaign attribution is forwarded; invalid values are dropped, never blocking", async () => {
  const withAttribution = { ...record, page_source: "/free", payload: {
    utm_source: "tiktok", utm_campaign: "learn-before-you-trade", utm_term: "bad value <x>",
    acquisition_segment: "learn_before_you_trade", email: "leak@example.com" } };
  let sent;
  const receipt = await forwardLead(withAttribution, decision, config, async (url, options) => {
    sent = JSON.parse(options.body);
    return { status: 201, json: async () => ({ accepted: true, source_event_id: record.event_id,
      lead_id: "b".repeat(16) }) };
  });
  assert.equal(receipt.state, "accepted");
  assert.deepEqual(sent.attribution, { utm_source: "tiktok", utm_campaign: "learn-before-you-trade",
    page_source: "/free", acquisition_segment: "learn_before_you_trade" });
  await forwardLead(record, decision, config, async (url, options) => {
    assert.equal("attribution" in JSON.parse(options.body), false);
    return { status: 201, json: async () => ({ accepted: true, source_event_id: record.event_id,
      lead_id: "b".repeat(16) }) };
  });
});
