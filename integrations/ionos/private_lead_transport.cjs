"use strict";

const SEGMENTS = new Set(["learn_before_you_trade", "build_financial_confidence", "trade_with_discipline"]);
const TOKEN = /^[A-Za-z0-9._~:+-]{1,100}$/;
const ATTRIBUTION = {
  utm_source: TOKEN, utm_medium: TOKEN, utm_campaign: TOKEN, utm_content: TOKEN, utm_term: TOKEN,
  referral_code: TOKEN, product_interest: TOKEN, page_source: /^\/[A-Za-z0-9._~\/-]{0,199}$/,
};

// Campaign attribution never blocks lead delivery: values that fail the server's rules are dropped.
function attributionOf(record) {
  const stored = record.payload && typeof record.payload === "object" ? record.payload : {};
  const out = {};
  for (const [key, pattern] of Object.entries(ATTRIBUTION)) {
    const value = key === "page_source" ? record.page_source : stored[key];
    if (typeof value === "string" && pattern.test(value)) out[key] = value;
  }
  if (SEGMENTS.has(stored.acquisition_segment)) out.acquisition_segment = stored.acquisition_segment;
  return Object.keys(out).length ? out : undefined;
}

// Load only from the existing server dispatcher, after its claim and consent checks.
async function forwardLead(record, decision, config, fetchWithoutRedirect) {
  const id = record.event_id;
  const destination = config.origin + "/api/leads/intake";
  if (!/^https:\/\/[a-z0-9][a-z0-9-]*\.onrender\.com$/.test(config.origin) ||
      typeof config.token !== "string" || config.token.length < 32 ||
      typeof id !== "string" || !/^evt_[A-Za-z0-9_-]{12,156}$/.test(id) ||
      ["crm_allowed", "receipt_requested", "email_suppressed"].some(
        (name) => typeof decision[name] !== "boolean"
      )) {
    return { state: "needs_review" };
  }

  const payload = {
    source_event_id: id,
    source_created_at: record.created,
    submitted_at: record.submitted_at,
    form_name: record.form_name,
    email: record.email,
    name: record.name,
    phone: record.phone,
    consent_marketing_email: record.consent_marketing_email,
    consent_sms: record.consent_sms,
    consent_ai_voice: decision.ai_voice_verified === true,
    program_consent: record.program_consent,
    consent_detail: record.consent_detail,
    crm_allowed: decision.crm_allowed,
    receipt_requested: decision.receipt_requested,
    email_suppressed: decision.email_suppressed,
  };
  const attribution = attributionOf(record);
  if (attribution) payload.attribution = attribution;
  try {
    // The caller must provide a standards-compliant fetch with a bounded timeout
    // and redirect:error enforcement. PocketBase's default $http.send follows redirects.
    const response = await fetchWithoutRedirect(destination, {
      method: "POST",
      redirect: "error",
      headers: { "Content-Type": "application/json", Authorization: "Bearer " + config.token },
      body: JSON.stringify(payload),
    });
    if (response.status >= 400 && response.status < 500 && response.status !== 429) {
      return { state: "needs_review" };
    }
    if (![200, 201].includes(response.status)) return { state: "retryable" };
    const receipt = await response.json();
    if (receipt.accepted !== true || receipt.source_event_id !== id ||
        !/^[a-f0-9]{16}$/.test(receipt.lead_id)) {
      return { state: "retryable" };
    }
    return { state: "accepted", lead_id: receipt.lead_id };
  } catch {
    // Retry this idempotent intake with the identical source record and decisions.
    // Never fall back to old outbound mail or Zapier after an ambiguous response.
    return { state: "retryable" };
  }
}

module.exports = { forwardLead, attributionOf };
