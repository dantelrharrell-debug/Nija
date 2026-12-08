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
from http.client import HTTPException
from pathlib import Path
from sqlite3 import Error as SQLiteError
from threading import Event, Thread
from uuid import uuid4
from wsgiref.types import StartResponse, WSGIEnvironment

import render_lead_crm_sync as crm
import render_lead_intake as intake

LOG = logging.getLogger(__name__)
FORMS = {"free_trader_assessment", "founding_100_waitlist", "pilot_application"}
DECISIONS = ("crm_allowed", "receipt_requested", "email_suppressed")
FIELDS = {
    "source_event_id", "source_created_at", "submitted_at", "form_name", "email",
    "name", "phone", "consent_marketing_email", "consent_sms", "consent_ai_voice",
    "program_consent", "consent_detail", "attribution", *DECISIONS,
}
ACQUISITION_SEGMENTS = {"learn_before_you_trade", "build_financial_confidence", "trade_with_discipline"}
ATTRIBUTION_TOKEN = re.compile(r"[A-Za-z0-9._~:+-]{1,100}")
ATTRIBUTION_PATH = re.compile(r"/[A-Za-z0-9._~/-]{0,199}")
ATTRIBUTION_FIELDS = {
    "utm_source": ATTRIBUTION_TOKEN, "utm_medium": ATTRIBUTION_TOKEN, "utm_campaign": ATTRIBUTION_TOKEN,
    "utm_content": ATTRIBUTION_TOKEN, "utm_term": ATTRIBUTION_TOKEN, "referral_code": ATTRIBUTION_TOKEN,
    "product_interest": ATTRIBUTION_TOKEN, "page_source": ATTRIBUTION_PATH, "acquisition_segment": None,
}
ATTRIBUTION_COLUMNS = ("utm_source", "utm_medium", "utm_campaign", "utm_content", "utm_term",
                       "referral_code", "product_interest", "page_source", "acquisition_segment")
MAX_BODY = 16384
CLAIM_SECONDS = 90
WORKER_STALE_SECONDS = 60
RESEND_URL = "https://api.resend.com/emails"
STARTER_KIT_URL = "https://nijaaitrading.com/static/NIJA_Starter_Kit.pdf"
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
    _checked_attribution(payload.get("attribution"))
    return created


def _checked_attribution(value):
    """Bounded campaign attribution: no free text, no contact data, closed segment list."""
    if value is None:
        return {}
    if not isinstance(value, dict) or not value or set(value) - set(ATTRIBUTION_FIELDS):
        raise ValueError("invalid_attribution")
    for key, item in value.items():
        pattern = ATTRIBUTION_FIELDS[key]
        if not isinstance(item, str) or (
            item not in ACQUISITION_SEGMENTS if pattern is None else not pattern.fullmatch(item)
        ):
            raise ValueError("invalid_attribution")
    return value


def _record_attribution(conn, event_key, form_name, attribution):
    # The first attribution recorded for a lead is kept; later retries cannot rewrite it.
    conn.execute(
        """INSERT OR IGNORE INTO website_lead_attribution(event_key, form_name, recorded_at,
               utm_source, utm_medium, utm_campaign, utm_content, utm_term, referral_code,
               product_interest, page_source, acquisition_segment)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        (event_key, form_name, time.time(), *(attribution.get(c) for c in ATTRIBUTION_COLUMNS)),
    )


def _digest(payload):
    return hashlib.sha256(json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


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
        self._worker: Thread | None = None
        self._worker_heartbeat = 0.0
        with closing(intake._connect()) as conn, conn:
            intake._ensure_schema(conn)
            crm._prepare(conn, recover_recent=False)
            conn.execute("BEGIN IMMEDIATE")
            conn.execute("""CREATE TABLE IF NOT EXISTS private_lead_dispatch (
                source_id TEXT PRIMARY KEY, payload_sha256 TEXT NOT NULL,
                event_key TEXT NOT NULL UNIQUE REFERENCES website_leads(event_key),
                mail_state TEXT NOT NULL, mail_id TEXT,
                claim_until REAL NOT NULL DEFAULT 0, next_attempt REAL NOT NULL DEFAULT 0,
                attempts INTEGER NOT NULL DEFAULT 0,
                crm_claim_token TEXT, crm_claim_until REAL NOT NULL DEFAULT 0
            )""")
            columns = {row["name"] for row in conn.execute("PRAGMA table_info(private_lead_dispatch)")}
            if "crm_claim_token" not in columns:
                conn.execute("ALTER TABLE private_lead_dispatch ADD COLUMN crm_claim_token TEXT")
                conn.execute("ALTER TABLE private_lead_dispatch ADD COLUMN crm_claim_until REAL NOT NULL DEFAULT 0")
            if conn.execute("PRAGMA user_version").fetchone()[0] == 0:
                # The old worker may have reached Apollo before recording an attempt.
                conn.execute(
                    """UPDATE website_lead_crm_sync
                       SET state='uncertain', next_attempt_at=0,
                           last_error_code='legacy_dispatch_requires_reconciliation', updated_at=?
                       WHERE state IN ('pending', 'sending')
                         AND event_key IN (SELECT event_key FROM private_lead_dispatch)""",
                    (crm._now_iso(),),
                )
                conn.execute("PRAGMA user_version = 1")
            conn.execute("""CREATE INDEX IF NOT EXISTS idx_private_lead_mail_due
                            ON private_lead_dispatch(mail_state, next_attempt)""")
            conn.execute("""CREATE TABLE IF NOT EXISTS website_lead_attribution (
                event_key TEXT PRIMARY KEY REFERENCES website_leads(event_key),
                form_name TEXT NOT NULL, utm_source TEXT, utm_medium TEXT, utm_campaign TEXT,
                utm_content TEXT, utm_term TEXT, referral_code TEXT, product_interest TEXT,
                page_source TEXT, acquisition_segment TEXT, recorded_at REAL NOT NULL
            )""")

    def accept(self, payload: dict) -> dict:
        """Store one authenticated source event and its eligible work atomically."""
        created = _checked_payload(payload)
        source_id = payload["source_event_id"]
        digest = _digest(payload)
        attribution = _checked_attribution(payload.get("attribution"))
        with closing(intake._connect()) as conn, conn:
            conn.execute("BEGIN IMMEDIATE")
            prior = conn.execute("SELECT * FROM private_lead_dispatch WHERE source_id=?", (source_id,)).fetchone()
            if prior:
                # A retry of an event first accepted before attribution was forwarded only
                # adds attribution; every contact, consent and decision field must still match.
                legacy = attribution and hmac.compare_digest(
                    prior["payload_sha256"], _digest({k: v for k, v in payload.items() if k != "attribution"}))
                if not (hmac.compare_digest(prior["payload_sha256"], digest) or legacy):
                    raise ValueError("conflicting_source_id")
                event_key, mail_state = prior["event_key"], prior["mail_state"]
                if legacy:
                    _record_attribution(conn, event_key, payload["form_name"], attribution)
            else:
                if not self.activation <= created <= time.time() + 60:
                    raise ValueError("source_event_outside_activation")
                canonical, event_key, existing = intake.record_lead(payload, transaction=conn)
                if existing:
                    raise ValueError("existing_lead_requires_reconciliation")
                if payload["crm_allowed"]:
                    crm.enqueue_sqlite_lead(conn, canonical, event_key)
                if attribution:
                    _record_attribution(conn, event_key, payload["form_name"], attribution)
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
            if self._worker is not None and (
                not self._worker.is_alive() or time.monotonic() - self._worker_heartbeat > WORKER_STALE_SECONDS
            ):
                return _json_response(start, "503 Service Unavailable", {"error": "outbox_unavailable"})
            try:
                with closing(intake._connect()) as conn:
                    conn.execute("SELECT 1 FROM private_lead_dispatch LIMIT 1").fetchone()
            except (SQLiteError, OSError):
                return _json_response(start, "503 Service Unavailable", {"error": "storage_unavailable"})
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
        message = "NIJA AI Trading received your website request. This email confirms receipt."
        if row["form_name"] == "free_trader_assessment":
            message += "\n\nDownload the free NIJA Starter Kit: " + STARTER_KIT_URL
        body = json.dumps({
            "from": self.sender, "to": [row["email"]],
            "subject": "We received your NIJA request",
            "text": message,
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
        except (OSError, ValueError, AttributeError, HTTPException):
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
                """SELECT d.*, l.email, l.form_name FROM private_lead_dispatch d JOIN website_leads l USING(event_key)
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

    def _send_crm_contact(self, row: dict) -> tuple[str, str]:
        try:
            confirmed = crm._deliver_batch([row], self.apollo_key)
        except urllib.error.HTTPError as exc:
            with exc:
                if exc.code == 429 and row["attempts"] < 6:
                    return "pending", "HTTP_429"
                if exc.code in {400, 401, 403, 404, 422, 429}:
                    return "needs_review", f"HTTP_{exc.code}"
                return "uncertain", f"HTTP_{exc.code}"
        except (OSError, ValueError, HTTPException) as exc:
            return "uncertain", type(exc).__name__
        if row["email"].strip().lower() in confirmed:
            return "synced", ""
        return "uncertain", "not_acknowledged"

    def dispatch_crm(self) -> bool:
        """Send one private intake claim and fence any stale finalization."""
        token = uuid4().hex
        with closing(intake._connect()) as conn, conn:
            conn.execute("BEGIN IMMEDIATE")
            now = time.time()
            conn.execute(
                """UPDATE website_lead_crm_sync
                   SET state='uncertain', last_error_code='claim_expired', updated_at=?
                   WHERE state='sending' AND event_key IN (
                       SELECT event_key FROM private_lead_dispatch WHERE crm_claim_until<=?
                   )""",
                (crm._now_iso(), now),
            )
            row = conn.execute(
                """SELECT q.event_key, q.email, q.name, q.phone, q.attempts
                   FROM website_lead_crm_sync q JOIN private_lead_dispatch d USING(event_key)
                   WHERE q.state='pending' AND q.next_attempt_at<=?
                   ORDER BY q.next_attempt_at, q.updated_at, q.event_key LIMIT 1""",
                (now,),
            ).fetchone()
            if row is None:
                return False
            conn.execute(
                """UPDATE private_lead_dispatch SET crm_claim_token=?, crm_claim_until=?
                   WHERE event_key=?""",
                (token, now + CLAIM_SECONDS, row["event_key"]),
            )
            conn.execute(
                """UPDATE website_lead_crm_sync SET state='sending', attempts=attempts+1, updated_at=?
                   WHERE event_key=?""",
                (crm._now_iso(), row["event_key"]),
            )

        state, error = self._send_crm_contact(dict(row))
        with closing(intake._connect()) as conn, conn:
            conn.execute("BEGIN IMMEDIATE")
            now = time.time()
            next_attempt = now + 60 * 2 ** row["attempts"] if state == "pending" else 0
            updated = conn.execute(
                """UPDATE website_lead_crm_sync
                   SET state=?, last_error_code=?, next_attempt_at=?, updated_at=?
                   WHERE event_key=? AND state='sending' AND EXISTS (
                       SELECT 1 FROM private_lead_dispatch d
                       WHERE d.event_key=website_lead_crm_sync.event_key
                         AND d.crm_claim_token=? AND d.crm_claim_until>?
                   )""",
                (state, error, next_attempt, crm._now_iso(), row["event_key"], token, now),
            )
            if updated.rowcount:
                conn.execute(
                    """UPDATE private_lead_dispatch SET crm_claim_token=NULL, crm_claim_until=0
                       WHERE event_key=? AND crm_claim_token=?""",
                    (row["event_key"], token),
                )
        return True

    def start_worker(self) -> None:
        """Start the outbox and enable worker-aware readiness checks."""
        self._worker_heartbeat = time.monotonic()
        self._worker = Thread(target=self.run_worker, name="private-lead-outbox", daemon=True)
        self._worker.start()

    def run_worker(self) -> None:
        """Resume the outbox after a worker restart without replaying legacy leads."""
        while True:
            self.wake.clear()
            for _ in range(20):
                self._worker_heartbeat = time.monotonic()
                try:
                    crm_work = self.dispatch_crm()
                    self._worker_heartbeat = time.monotonic()
                    receipt_work = self.dispatch_receipt()
                except (OSError, SQLiteError):
                    LOG.error("lead_outbox_storage_error")
                    break
                if not crm_work and not receipt_work:
                    break
            self._worker_heartbeat = time.monotonic()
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
        _service.start_worker()


def application(environ: WSGIEnvironment, start: StartResponse) -> list[bytes]:
    """Gunicorn entry point. A missing worker initialization is fail-closed."""
    if _service is None:
        return _json_response(start, "503 Service Unavailable", {"error": "lead_service_unavailable"})
    return _service.app(environ, start)
