#!/bin/sh
# Configured manually only on the existing TIQ72 Render TEST service.
# This is an internal rehearsal launcher, not the protected buyer preview host.
set -eu

deny() {
    printf '%s\n' 'TIQ72 internal TEST launch denied: verify service, release and TEST flags' >&2
    exit 2
}

[ "$#" -le 1 ] || deny
[ "$#" -eq 0 ] || [ "$1" = "--check" ] || deny
[ "${RENDER_SERVICE_ID:-}" = "srv-dbqeqgqfngtc73fcphhg" ] || deny
approved=${TIQ72_APPROVED_TEST_COMMIT:-}
[ "${#approved}" -eq 40 ] || deny
case "$approved" in *[!a-f0-9]*) deny ;; esac
[ "${RENDER_GIT_COMMIT:-}" = "$approved" ] || deny
[ "${TIQ72_INTERNAL_SANDBOX_ROUTE_REVIEW:-}" = "APPROVED_INTERNAL_TEST_ONLY" ] || deny
[ "${TIQ72_ISOLATED_BUILD_SCOPE:-}" = "holding-test-only" ] || deny
[ "${TIQ72_LIVE_PAYMENTS_ENABLED:-}" = "false" ] || deny
[ "${STRIPE_LIVE_MODE:-}" = "false" ] || deny
[ "${NIJA_GAME_REPORTS_ENABLED:-}" = "false" ] || deny
[ "${NIJA_GAME_BROWSER_CHECKOUT_ENABLED:-}" = "false" ] || deny

if [ "$#" -eq 1 ]; then
    printf '%s\n' 'TIQ72 internal TEST launch scope accepted; no startup performed'
    exit 0
fi

# The existing host still validates origin, schema and Stripe TEST identity.
exec node web/trading-challenge/server/tiq72-internal-sandbox-http-host.mjs
