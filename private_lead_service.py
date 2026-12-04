"""Standalone PocketBase intake and transactional delivery for a dedicated Render service."""
from __future__ import annotations

import hashlib
import hmac
import json
import logging
import os
import re
import time
import urllib.error
import urllib.request
from contextlib import closing
from datetime import datetime
from pathlib import Path
from sqlite3 import Error as SQLiteError
from threading import Event, Thread
from wsgiref.types import StartResponse, WSGIEnvironment

import render_lead_crm_sync as crm
import render_lead_intake as intake

LOG = logging.getLogger(__name__)
FORMS = {"free_trader_assessment", "founding_100_waitlist", "pilot_application"}
DECISIONS = ("crm_allowed", "receipt_requested", "email_suppressed")
FIELDS = {
    "source_event_id", "source_created_at", "submitted_at", "form_name", "email",
    "name", "phone", "consent_marketing_email", "consent_sms", "consent_ai_voice",
    "program_consent", "consent_detail", *DECISIONS,
}
MAX_BODY = 16384
CLAIM_SECONDS = 90
RESEND_URL = "https://api.resend.com/emails"
NO_REDIRECT = urllib.request.build_opener(intake._NoLeadForwardRedirect())


def _parse_time(value):
    if not isinstance(value, str) or len(value) > 40:
        raise ValueError("invalid_source_time")
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        raise ValueError("invalid_source_time")
    return parsed.timestamp()


def _checked_payload(payload):
    if not isinstance(payload, dict) or set(payload) - FIELDS:
        raise ValueError("invalid_lead_fields")
    if any(type(payload.get(flag)) is not bool for flag in DECISIONS):
        raise ValueError("missing_server_dispatch_decision")
    if not isinstance(payload.get("form_name"), str) or payload["form_name"] not in FORMS:
        raise ValueError("invalid_lead_form")
    source_id = payload.get("source_event_id")
    if not isinstance(source_id, str) or not re.fullmatch(r"evt_[a-zA-Z0-9_-]{12,156}", source_id):
        raise ValueError("invalid_source_id")
    created = _parse_time(payload.get("source_created_at"))
    _parse_time(payload.get("submitted_at"))
    return created


def _json_response(start, status, body):
    data = json.dumps(body, separators=(",", ":")).encode()
    start(status, [("Content-Type", "application/json"), ("Cache-Control", "no-store"),
                   ("Content-Length", str(len(data)))])
    return [data]


class PrivateLeadService:
    """Authenticated intake with a shared SQLite transaction and durable provider claims."""

    def __init__(self, *, token: str, activation: float, apollo_key: str, resend_key: str, sender: str):
        self.token = token
        self.activation = activation
        self.apollo_key = apollo_key
        self.resend_key = resend_key
        self.sender = sender
        self.wake = Event()
        with closing(intake._connect()) as conn, conn:
            intake._ensure_schema(conn)
            crm._prepare(conn, recover_recent=False)
            conn.execute("""CREATE TABLE IF NOT EXISTS private_lead_dispatch (
                source_id TEXT PRIMARY KEY, payload_sha256 TEXT NOT NULL,
                event_key TEXT NOT NULL UNIQUE REFERENCES website_leads(event_key),
                mail_state TEXT NOT NULL, mail_id TEXT,
                claim_until REAL NOT NULL DEFAULT 0, next_attempt REAL NOT NULL DEFAULT 0,
                attempts INTEGER NOT NULL DEFAULT 0
            )""")
            conn.execute("""CREATE INDEX IF NOT EXISTS idx_private_lead_mail_due
                            ON private_lead_dispatch(mail_state, next_attempt)""")

    def accept(self, payload: dict) -> dict:
        """Store one authenticated source event and its eligible work atomically."""
        created = _checked_payload(payload)
        source_id = payload["source_event_id"]
        digest = hashlib.sha256(json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
        with closing(intake._connect()) as conn, conn:
            conn.execute("BEGIN IMMEDIATE")
            prior = conn.execute("SELECT * FROM private_lead_dispatch WHERE source_id=?", (source_id,)).fetchone()
            if prior:
                if not hmac.compare_digest(prior["payload_sha256"], digest):
                    raise ValueError("conflicting_source_id")
                event_key, mail_state = prior["event_key"], prior["mail_state"]
            else:
                if not self.activation <= created <= time.time() + 60:
                    raise ValueError("source_event_outside_activation")
                canonical, event_key, existing = intake.record_lead(payload, transaction=conn)
                if existing:
                    raise ValueError("existing_lead_requires_reconciliation")
                if payload["crm_allowed"]:
                    crm.enqueue_sqlite_lead(conn, canonical, event_key)
                mail_state = "skipped"
                if payload["receipt_requested"]:
                    mail_state = "suppressed" if payload["email_suppressed"] else "pending"
                conn.execute(
                    """INSERT INTO private_lead_dispatch(source_id, payload_sha256, event_key, mail_state)
                       VALUES (?, ?, ?, ?)""", (source_id, digest, event_key, mail_state),
                )
        self.wake.set()
        return {"accepted": True, "duplicate": prior is not None, "source_event_id": source_id,
                "lead_id": event_key[:16], "receipt_state": mail_state}

    def app(self, environ: WSGIEnvironment, start: StartResponse) -> list[bytes]:
        """Expose health and a single authenticated endpoint, without browser CORS."""
        path, method = environ.get("PATH_INFO"), environ.get("REQUEST_METHOD")
        if path == "/healthz" and method == "GET":
            with closing(intake._connect()) as conn:
                conn.execute("SELECT 1 FROM private_lead_dispatch LIMIT 1").fetchone()
            return _json_response(start, "200 OK", {"status": "ok"})
        if path != "/api/leads/intake" or method != "POST":
            return _json_response(start, "404 Not Found", {"error": "not_found"})
        auth = environ.get("HTTP_AUTHORIZATION", "")
        provided = auth.removeprefix("Bearer ").encode() if auth.startswith("Bearer ") else b""
        if not hmac.compare_digest(self.token.encode(), provided):
            return _json_response(start, "401 Unauthorized", {"error": "unauthorized"})
        try:
            if environ.get("CONTENT_TYPE", "").split(";")[0].strip().lower() != "application/json":
                raise ValueError("invalid_content_type")
            length = int(environ.get("CONTENT_LENGTH", ""))
            if not 0 < length <= MAX_BODY:
                raise ValueError("invalid_body_size")
            result = self.accept(json.loads(environ["wsgi.input"].read(length)))
        except (ValueError, UnicodeError, OverflowError, RecursionError):
            return _json_response(start, "422 Unprocessable Entity", {"error": "lead_rejected"})
        except (SQLiteError, OSError):
            LOG.error("lead_storage_unavailable")
            return _json_response(start, "503 Service Unavailable", {"error": "storage_unavailable"})
        return _json_response(start, "200 OK" if result["duplicate"] else "201 Created", result)

    def _send_receipt(self, row):
        body = json.dumps({
            "from": self.sender, "to": [row["email"]],
            "subject": "We received your NIJA request",
            "text": "NIJA AI Trading received your website request. This email confirms receipt.",
            "tags": [{"name": "nija_source_event", "value": row["source_id"]}],
        }).encode()
        request = urllib.request.Request(RESEND_URL, data=body, method="POST", headers={
            "Authorization": "Bearer " + self.resend_key,
            "Content-Type": "application/json",
            "Idempotency-Key": "lead-receipt/" + row["event_key"],
        })
        try:
            with NO_REDIRECT.open(request, timeout=12) as response:
                message_id = json.loads(response.read(8192)).get("id")
                if response.status not in (200, 201) or not isinstance(message_id, str) or not re.fullmatch(
                    r"[a-zA-Z0-9_-]{1,128}", message_id,
                ):
                    return "uncertain", None
                return "accepted", message_id
        except urllib.error.HTTPError as exc:
            with exc:
                if exc.code == 429 and row["attempts"] < 6:
                    return "pending", None
                if exc.code in {400, 401, 403, 404, 422, 429}:
                    return "needs_review", None
                return "uncertain", None
        except (OSError, ValueError, AttributeError, TimeoutError):
            return "uncertain", None

    def dispatch_receipt(self) -> bool:
        """Claim one send, retaining unresolved provider outcomes for reconciliation."""
        now = time.time()
        with closing(intake._connect()) as conn, conn:
            conn.execute("BEGIN IMMEDIATE")
            conn.execute(
                """UPDATE private_lead_dispatch SET mail_state='uncertain'
                   WHERE mail_state='sending' AND claim_until<=?""", (now,),
            )
            row = conn.execute(
                """SELECT d.*, l.email FROM private_lead_dispatch d JOIN website_leads l USING(event_key)
                   WHERE d.mail_state='pending' AND d.next_attempt<=? ORDER BY d.next_attempt, d.rowid LIMIT 1""",
                (now,),
            ).fetchone()
            if row is None:
                return False
            lease = now + CLAIM_SECONDS
            conn.execute(
                """UPDATE private_lead_dispatch SET mail_state='sending', claim_until=?, attempts=attempts+1
                   WHERE source_id=?""", (lease, row["source_id"]),
            )
        state, message_id = self._send_receipt(row)
        with closing(intake._connect()) as conn, conn:
            conn.execute(
                """UPDATE private_lead_dispatch SET mail_state=?, mail_id=?, next_attempt=?
                   WHERE source_id=? AND mail_state='sending' AND claim_until=?""",
                (state, message_id, time.time() + 60 * 2 ** row["attempts"], row["source_id"], lease),
            )
        return True

    def run_worker(self) -> None:
        """Resume the outbox after a worker restart without replaying legacy leads."""
        while True:
            self.wake.clear()
            try:
                crm._sync_pending_sqlite(self.apollo_key, 20, recover_recent=False)
            except (OSError, SQLiteError, ValueError):
                LOG.error("lead_crm_worker_error")
            try:
                for _ in range(20):
                    if not self.dispatch_receipt():
                        break
            except (OSError, SQLiteError, ValueError):
                LOG.error("lead_receipt_worker_error")
            self.wake.wait(15)


_service = None


def post_worker_init(worker: object) -> None:
    """Guard the Render mount and start the outbox in Gunicorn's single worker."""
    global _service
    if int(worker.cfg.workers) != 1 or os.getenv("NIJA_PRIVATE_LEADS_ENABLED") != "true":
        raise RuntimeError("lead_service_requires_single_explicitly_enabled_worker")
    mount = Path(os.environ["NIJA_PRIVATE_LEAD_MOUNT"])
    db = Path(os.environ["NIJA_LEAD_DB_PATH"])
    if (not mount.is_absolute() or not mount.is_mount() or db.parent.resolve() != mount.resolve()
            or db.name != "nija_private_leads.sqlite3" or db.is_symlink()):
        raise RuntimeError("lead_service_requires_dedicated_durable_mount")
    token = os.getenv("NIJA_LEAD_WEBHOOK_TOKEN", "").strip()
    apollo_key = os.getenv("APOLLO_API_KEY", "").strip()
    resend_key = os.getenv("RESEND_API_KEY", "").strip()
    sender = os.getenv("NIJA_LEAD_RESEND_FROM", "").strip()
    activation = _parse_time(os.getenv("NIJA_PRIVATE_LEAD_ACTIVATED_AT"))
    dispatch_enabled = os.getenv("NIJA_PRIVATE_LEAD_DELIVERY_ENABLED") == "true"
    if not re.fullmatch(r"[A-Za-z0-9_-]{32,256}", token):
        raise RuntimeError("lead_service_missing_dedicated_token")
    if dispatch_enabled and (
        not apollo_key or not resend_key or not re.fullmatch(r"[\w.+-]+@nijaaitrading\.com", sender)
    ):
        raise RuntimeError("lead_service_missing_provider_configuration")
    _service = PrivateLeadService(token=token, activation=activation, apollo_key=apollo_key,
                                  resend_key=resend_key, sender=sender)
    if dispatch_enabled:
        Thread(target=_service.run_worker, name="private-lead-outbox", daemon=True).start()


def application(environ: WSGIEnvironment, start: StartResponse) -> list[bytes]:
    """Gunicorn entry point. A missing worker initialization is fail-closed."""
    if _service is None:
        return _json_response(start, "503 Service Unavailable", {"error": "lead_service_unavailable"})
    return _service.app(environ, start)
