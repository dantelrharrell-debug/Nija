# NIJA Vercel Services preview

This configuration is for one authenticated, generated preview URL in the
existing staging project. Do not use a production/custom domain or point
the staging alias at the preview. Git auto-deploy is disabled for the
implementation branch; do not deploy the full repository. Vercel Services
is in Beta.

| Ingress | Service | Deliberate limits |
| --- | --- | --- |
| /trading-iq-challenge and its payment-return route | Existing Vite v515 frontend | Builds with TEST checkout return disabled; no Vite commerce functions are packaged. |
| /preview-api/healthz | Stateless FastAPI | Safe metadata only; neither the trading launcher nor platform API is packaged. |
| /preview-game/healthz | Flask sandbox status | No Stripe client, writable storage, or trial/checkout endpoints. |
| /preview-revenue and /api/treasury | Existing owner-gated Flask dashboard | Standalone preview-only credentials. No production finance evidence or Render connection. |

Use the current reviewed Git checkout and stage the allowlisted source into a new
temporary directory outside it:

    python -I scripts/stage_vercel_services.py /tmp/unique-project-preview > /tmp/preview-source-sha256.json

The staging command copies and fingerprints the exact existing Revenue Command Center
and its two pure treasury helper modules without copying any evidence. It omits
the root trading launcher and dependency set, dotenv files, stateful game code,
v515 commerce functions, database contents, and test or production credentials.
The original Render deployments and durable storage remain unchanged. No service
binding has been added because no durable backend was verified for this Vercel
preview.

For the owner-only dashboard, the Flask wrapper requires the two existing owner
identities with separate preview-only environment variables, each at least 20
characters: NIJA_VERCEL_PREVIEW_NIJA_OWNER_BUSINESS_PASSWORD and
NIJA_VERCEL_PREVIEW_NIJA_OWNER_PERSONAL_PASSWORD. Use no production passwords.
Absent values fail closed. The treasury route cannot read evidence even for the
owner. Vercel Deployment Protection is a separate requirement for every route.

Before uploading, verify the active team, exact existing staging project,
Deployment Protection, cost limits, release commit and manifest. Deploy the
staged files to Preview only, not the named staging environment, which updates
an alias. Verify anonymous denial and then inspect the generated URL with the
project's existing authorization. The preview is not certification of payment
flows, protected database access, or trading readiness.
