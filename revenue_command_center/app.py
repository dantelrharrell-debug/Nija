"""NIJA revenue command center: fail-closed, read-only owner access."""
import hmac
import os
import json
import stat
from datetime import datetime, timedelta, timezone
from flask import jsonify

from permanent_capital import capital_plan
from permanent_capital_evidence import plan_from_evidence
from flask import Flask, Response, request, send_from_directory

app = Flask(__name__)
OWNERS = {
    "dante.harrell@nijaaitrading.com": "NIJA_OWNER_BUSINESS_PASSWORD",
    "dantelrharrell@gmail.com": "NIJA_OWNER_PERSONAL_PASSWORD",
}

@app.after_request
def headers(response):
    response.headers["Cache-Control"] = "no-store"
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["Referrer-Policy"] = "no-referrer"
    response.headers["Content-Security-Policy"] = "default-src 'self'; style-src 'self' 'unsafe-inline'; script-src 'self' 'unsafe-inline'; base-uri 'none'; frame-ancestors 'none'; form-action 'self'"
    return response

@app.get("/healthz")
def health():
    return ("ready", 200) if all(len(os.environ.get(k, "")) >= 20 for k in OWNERS.values()) else ("unconfigured", 503)

def owner_access_error():
    if not all(len(os.environ.get(k, "")) >= 20 for k in OWNERS.values()):
        return Response("Owner authentication not configured", status=503)
    auth = request.authorization
    if not auth or auth.type.lower() != "basic":
        return Response("Owner login required", status=401, headers={"WWW-Authenticate": 'Basic realm="NIJA Revenue Owner"'})
    secret_key = OWNERS.get((auth.username or "").lower())
    expected = os.environ.get(secret_key, "") if secret_key else ""
    if not expected or not hmac.compare_digest((auth.password or "").encode("utf-8"), expected.encode("utf-8")):
        return Response("Unauthorized", status=401, headers={"WWW-Authenticate": 'Basic realm="NIJA Revenue Owner"'})
    return None


@app.get("/")
def dashboard():
    error = owner_access_error()
    if error is not None:
        return error
    return send_from_directory(os.path.dirname(__file__), "index.html")


@app.get("/api/treasury")
def treasury():
    error = owner_access_error()
    if error is not None:
        return error
    # Only a separately authenticated reconciliation process may write this file.
    # No request parameter, header or browser-supplied evidence is consumed.
    blocked = capital_plan({})
    path = os.environ.get("NIJA_TREASURY_EVIDENCE_FILE")
    owner_id = os.environ.get("NIJA_TREASURY_OWNER_ID")
    if not path or not owner_id:
        return jsonify(blocked), 503
    try:
        # Reject special files on the opened descriptor before reading evidence.
        def open_without_blocking(filename, flags):
            return os.open(filename, flags | getattr(os, "O_NONBLOCK", 0))

        with open(path, "rb", opener=open_without_blocking) as source:
            if not stat.S_ISREG(os.fstat(source.fileno()).st_mode):
                return jsonify(blocked), 503
            raw = source.read(65537)
        if len(raw) > 65536:
            return jsonify(blocked), 503
        records = json.loads(raw.decode("utf-8"))
        if type(records) is not list:
            return jsonify(blocked), 503
        for record in records:
            if type(record) is not dict:
                return jsonify(blocked), 503
            record["observed_at"] = datetime.fromisoformat(record["observed_at"])
        now = datetime.now(timezone.utc)
        result = plan_from_evidence(records, now=now, owner_id=owner_id)
        if result["status"] == "planning_only":
            expires = min(record["observed_at"] for record in records) + timedelta(hours=24)
            # Monthly outflow is valid only for the latest completed UTC month.
            # Do not let cached planning results retain it after that period rolls over.
            if any(record["category"] == "monthly_operating_cash_outflow" for record in records):
                month_start = now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
                next_month = (month_start + timedelta(days=32)).replace(day=1)
                expires = min(expires, next_month)
            checked = datetime.now(timezone.utc)
            if expires <= checked:
                return jsonify(blocked), 503
            result = dict(result, evidence_expires_at=expires.astimezone(timezone.utc).isoformat(),
                          server_checked_at=checked.isoformat())
    except (OSError, ValueError, TypeError, KeyError, OverflowError):
        return jsonify(blocked), 503
    return jsonify(result), 200 if result["status"] == "planning_only" else 503
