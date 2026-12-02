"""Owner-only dashboard preview; production evidence remains in its own custody."""
from flask import jsonify

import bundled_dashboard

app = bundled_dashboard.app
for identity, name in tuple(bundled_dashboard.OWNERS.items()):
    bundled_dashboard.OWNERS[identity] = "NIJA_VERCEL_PREVIEW_" + name


def unavailable_treasury():
    error = bundled_dashboard.owner_access_error()
    if error is not None:
        return error
    return jsonify(status="preview_evidence_unavailable", execution_authorized=False), 503


app.view_functions["treasury"] = unavailable_treasury
