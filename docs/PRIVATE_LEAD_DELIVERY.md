# Private website lead delivery

The IONOS server dispatch claim owns handoff to Render. Render owns Apollo contact synchronization and Resend transactional acknowledgments for this route. Before enabling the private route, bind it to the current IONOS consent ledger and suppression checks and verify that IONOS mail and the legacy `lead.received` automation cannot acknowledge the same submissions. Keep other transactional purposes on their existing routes.

## Isolated Render runtime

Use a lead-only service with manual deploys and a dedicated persistent mount. Leave the trading and billing services outside this deployment.

- Build with `python -m pip install -r requirements-private-leads.txt`.
- Start with `python -I -m gunicorn -c python:private_lead_service --workers 1 --threads 4 private_lead_service:application`. Python isolation keeps the repository's trading `sitecustomize.py` out of interpreter startup. Gunicorn loads the lead service from the repository after initialization.
- Set the Render HTTP health check to `/healthz`. With provider delivery enabled, it returns 503 when the outbox worker stops or its heartbeat goes stale.
- Set `NIJA_PRIVATE_LEAD_MOUNT` to the mount path and `NIJA_LEAD_DB_PATH` to `nija_private_leads.sqlite3` inside it. The service refuses to boot on an ephemeral directory.
- Provision the same generated, dedicated `NIJA_LEAD_WEBHOOK_TOKEN` privately to Render and the IONOS server only. Use a domain-scoped Resend sending key and a dedicated Apollo key with contact-write access. Set `NIJA_LEAD_RESEND_FROM` to the verified transactional sender.
- Set `NIJA_PRIVATE_LEAD_ACTIVATED_AT` to the authorized cutoff and `NIJA_PRIVATE_LEADS_ENABLED=true` only on the intended target. Use distinct QA and production credentials and cutoffs. The service rejects events created before its cutoff. Set `NIJA_PRIVATE_LEAD_DELIVERY_ENABLED=true` only when the outbox is authorized to contact providers. With delivery disabled, authenticated intake still persists an event and its queued work.

## IONOS dispatcher contract

Integrate `integrations/ionos/private_lead_transport.cjs` inside the existing server-owned claim handler after loading the committed PocketBase record and resolving consent and suppression. Read `created` from the authoritative server record. Source decision fields must come from server policy and the consent ledger. Preserve the original submission ID, creation time, consent metadata and the frozen dispatch decision on retries. Confirm other senders cannot handle this claim.

The adapter requires a server HTTP implementation that enforces a bounded timeout and disables redirects before sending the body. PocketBase's default JS `$http.send` follows redirects and does not satisfy this contract. Confirm the IONOS runtime exposes an appropriate server transport before installing the adapter. Store the token outside collections, browser JavaScript, editor prompts and logs.

Record Render's correlated acceptance on the existing claim. Retry only the same source event on transient failures. Keep rejected events for review and leave historical claims in their original state. Preserve the private claim and consent collection rules and verify a restorable PocketBase backup before cutover.

## Acceptance and recovery

Use a controlled nonmarketing submission and privately correlate the PocketBase event, Render lead ID, Apollo contact acknowledgment and Resend provider message ID. Verify final delivery or suppression in Resend independently of API acceptance. `private_lead_dispatch.mail_state='uncertain'` requires reconciliation against the provider and must never be reset automatically. Use the source event tag when manually matching a provider record. Keep provider details and lead data in protected evidence.

SQLite serializes CRM claims across overlapping workers. A truncated provider response or an expired claim puts the CRM row into `uncertain` for read-only reconciliation. On its first startup with an older database, the worker moves all pending and in-flight CRM rows into `uncertain`, including rows with zero recorded attempts. Stop the older outbox before upgrading. Reconcile uncertain rows against Apollo before any approved retry.

For rollback, disable the IONOS private transport while keeping lead capture and claims intact. Leave pending and uncertain deliveries on hold and preserve the current database. Take an encrypted off-host snapshot using SQLite's online backup API and verify it in a separate environment with sends disabled. An older snapshot may predate provider acceptance. Reconcile its pending rows against provider records before allowing that backup to dispatch.
