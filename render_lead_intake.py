"""Canonical website-lead intake for NIJA's Render front door.

The IONOS/website form layer can emit payloads where ``formName`` is a nested
object and email addresses are rendered as Markdown ``[x](mailto:x)`` links.
This module accepts those shapes, normalizes them into a stable schema, stores a
deduplicated local record, and can forward the canonical payload to a configured
server-side webhook without leaking provider secrets.

It also exposes a narrow authenticated account-existence check for trusted
server-to-server automation. The lookup never accepts passwords and never
returns password hashes or broker credentials.

The module is stdlib-only because ``render_liveness_server.py`` runs under
``python -S`` during early Render startup.
"""

from __future__ import annotations

import hashlib
import hmac
import html
import json
import os
import pathlib
import re
import secrets
import sqlite3
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from contextlib import nullcontext
from datetime import datetime, timezone
from typing import Any

_LEAD_PATH = "/api/leads/intake"
_ACCOUNT_CHECK_PATH = "/api/leads/account-check"
_MAX_BODY_BYTES = 65536
_FORWARD_LOCK_LEASE_SECONDS = 120
_FORWARD_RETRY_BACKOFF_SECONDS = 60
_DB_LOCK = threading.RLock()
_SCHEMA_READY: set[str] = set()
_EMAIL_RE = re.compile(r"[A-Z0-9.!#$%&'*+/=?^_`{|}~-]+@[A-Z0-9](?:[A-Z0-9-]{0,61}[A-Z0-9])?(?:\.[A-Z0-9](?:[A-Z0-9-]{0,61}[A-Z0-9])?)+", re.IGNORECASE)
_MARKDOWN_MAILTO_RE = re.compile(r"^\s*\[([^\]]+)\]\(\s*mailto:([^\s)]+)\s*\)\s*$", re.IGNORECASE)


def _utcnow() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def _clean_text(value: object, *, max_length: int) -> str:
    text = html.unescape(str(value or "")).replace("\x00", " ")
    return " ".join(text.split())[:max_length]


def _valid_email(candidate: str) -> bool:
    if not candidate or len(candidate) > 254 or candidate.count("@") != 1:
        return False
    return _EMAIL_RE.fullmatch(candidate) is not None


def normalize_email(value: object) -> str:
    """Return a lowercase raw email address from plain/mailto/Markdown input."""
    text = _clean_text(value, max_length=1024)
    if not text:
        return ""

    markdown = _MARKDOWN_MAILTO_RE.fullmatch(text)
    if markdown:
        for candidate in (markdown.group(2), markdown.group(1)):
            cleaned = urllib.parse.unquote(candidate).strip().strip("<>\"'").lower()
            if _valid_email(cleaned):
                return cleaned

    if text.lower().startswith("mailto:"):
        text = text[7:]
    match = _EMAIL_RE.search(urllib.parse.unquote(text))
    if not match:
        return ""
    candidate = match.group(0).strip().lower()
    return candidate if _valid_email(candidate) else ""


def _parse_timestamp(value: object) -> str | None:
    """Return a stable ISO timestamp only when the source supplied one."""
    text = _clean_text(value, max_length=128)
    if not text:
        return None
    try:
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def _normalize_timestamp(value: object) -> str:
    return _parse_timestamp(value) or _utcnow()


def _lead_field_sources(payload: dict[str, Any]) -> list[dict[str, Any]]:
    """Read only explicit form field mappings; never extract emails from arbitrary mail bodies.

    Zapier and IONOS sometimes separate form metadata (formName) from the
    customer's data (data/fields/inputData). Limit traversal to known wrappers
    and two levels so unrelated webhook metadata cannot become a lead.
    """
    sources: list[dict[str, Any]] = []
    for key in ("formName", "form_name", "form", "data", "submission",
                "fields", "form_fields", "inputData"):
        value = payload.get(key)
        if not isinstance(value, dict):
            continue
        sources.append(value)
        for inner in ("formName", "form_name", "form", "data", "submission",
                      "fields", "form_fields", "inputData"):
            child = value.get(inner)
            if isinstance(child, dict):
                sources.append(child)
    sources.append(payload)
    return sources


def _first_form_field(sources: list[dict[str, Any]], keys: tuple[str, ...]) -> object:
    """Find the first scalar form value without coercing maps/lists into strings."""
    for source in sources:
        for key in keys:
            value = source.get(key)
            if value is not None and value != "" and not isinstance(value, (dict, list)):
                return value
    return ""


def _nested_form(payload: dict[str, Any]) -> dict[str, Any]:
    # Retain historical helper behavior for call sites outside this module.
    sources = _lead_field_sources(payload)
    return sources[0] if len(sources) > 1 else {}


def _raw_submission_timestamp(payload: dict[str, Any]) -> object:
    return _first_form_field(
        _lead_field_sources(payload),
        ("submitted_at", "submissionDate", "submission_date", "timestamp"),
    )


def _source_event_id(payload: dict[str, Any]) -> str:
    """Read one real upstream submission ID, not a generated forwarding key.

    NIJA's forwarded canonical payload includes an internal 64-hex event_id
    *and* source_event_id. They may differ: verify the internal marker against
    the original source ID rather than mistaking it for conflicting consent.
    """
    sources = _lead_field_sources(payload)
    original_keys = ("submission_id", "submissionId", "source_event_id", "sourceEventId")
    transport_keys = ("event_id", "eventId")
    originals: set[str] = set()
    transport: set[str] = set()
    source_marker_present = False
    for source in sources:
        for key in original_keys + transport_keys:
            if key not in source:
                continue
            if key in ("source_event_id", "sourceEventId"):
                source_marker_present = True
            value = source[key]
            if value is None or value == "":
                continue
            if isinstance(value, bool) or not isinstance(value, (str, int)):
                raise ValueError("Upstream submission ID must be scalar")
            if len(str(value).strip()) > 160:
                raise ValueError("Upstream submission ID is too long")
            cleaned = _clean_text(value, max_length=160)
            if not cleaned:
                continue
            if key in original_keys:
                originals.add(cleaned)
            else:
                transport.add(cleaned)
    if len(originals) > 1 or len(transport) > 1:
        raise ValueError("Conflicting upstream submission IDs")
    original = next(iter(originals), "")
    downstream_key = next(iter(transport), "")
    if original:
        if downstream_key and downstream_key != original:
            email = normalize_email(_first_form_field(
                sources, ("email", "email_address", "emailAddress", "Email", "Email Address")
            ))
            expected = hashlib.sha256(
                f"submission-id|{email.casefold()}|{original}".encode("utf-8")
            ).hexdigest() if email else ""
            if downstream_key != expected:
                raise ValueError("Conflicting upstream submission IDs")
        return original
    if source_marker_present and payload.get("send_acknowledgment") is False:
        # An explicit empty source marker in an internal forwarding envelope
        # means provenance is unknown. Never promote the delivery key to a
        # fabricated original website submission ID.
        return ""
    return downstream_key


def _stable_event_fallback(payload: dict[str, Any], serialized: str) -> str:
    """Use an upstream ID or deterministic payload digest; never a receive-time clock."""
    source_id = _source_event_id(payload)
    if source_id:
        return "upstream:" + source_id
    return "payload-sha256:" + hashlib.sha256(serialized.encode("utf-8")).hexdigest()

def normalize_lead_payload(payload: dict[str, Any]) -> dict[str, str]:
    """Flatten website-form payload variants into NIJA's canonical lead schema."""
    if not isinstance(payload, dict):
        raise ValueError("Lead payload must be a JSON object")

    sources = _lead_field_sources(payload)
    email_keys = ("email", "email_address", "emailAddress", "Email", "Email Address")
    email_sources: list[tuple[str, dict[str, Any]]] = []
    for source in sources:
        for key in email_keys:
            if key not in source or source[key] is None or source[key] == "":
                continue
            value = source[key]
            if not isinstance(value, str):
                raise ValueError("Lead email must be a string")
            normalized = normalize_email(value)
            if not normalized:
                raise ValueError("Lead email is missing or invalid")
            email_sources.append((normalized, source))
    # Never silently pick a billing/admin address over a customer's address.
    if len({address for address, _ in email_sources}) > 1:
        raise ValueError("Conflicting lead email fields")
    email = email_sources[0][0] if email_sources else ""
    # Prefer the person's name in the same map as their email; metadata can
    # contain a form name that must not be mistaken for a customer's name.
    person_sources = (
        [email_sources[0][1]] + [s for s in sources if s is not email_sources[0][1]]
        if email_sources else sources
    )
    raw_form_name = _first_form_field(
        sources, ("form_name", "formName", "form", "source", "Form", "Form Name")
    ) or "Website Lead"
    raw_name = ""
    for person_source in person_sources:
        raw_name = _first_form_field(
            [person_source], ("name", "full_name", "fullName", "Name")
        )
        if not raw_name:
            first = _first_form_field(
                [person_source], ("first_name", "firstName", "First Name")
            )
            last = _first_form_field(
                [person_source], ("last_name", "lastName", "Last Name")
            )
            raw_name = " ".join(
                part for part in (
                    _clean_text(first, max_length=100),
                    _clean_text(last, max_length=100),
                ) if part
            )
        if raw_name:
            break
    raw_submitted_at = _raw_submission_timestamp(payload)

    form_name = _clean_text(raw_form_name, max_length=160)
    name = _clean_text(raw_name, max_length=200)
    submitted_at = _normalize_timestamp(raw_submitted_at)

    if not email:
        raise ValueError("Lead email is missing or invalid")
    if not form_name:
        form_name = "Website Lead"
    # Email-only signup uses a placeholder, not a verified visitor identity.
    if not name and form_name.casefold().replace("_", "-") == "hero-email-optin":
        name = "Website Visitor"

    raw_phone = _first_form_field(
        person_sources, ("Phone Number", "phone", "phone_number", "phoneNumber", "Phone")
    )
    # Conflicting explicit consent in any recognized wrapper fails closed.
    marketing_keys = (
        "consent_marketing_email",
        "marketing_consent", "marketingConsent",
        "communications_consent", "communicationsConsent",
    )
    explicit_values = [
        src[key] for src in sources for key in marketing_keys if key in src
    ]
    generic_values = [
        src["consent"] for src in sources if "consent" in src
    ]
    values = explicit_values if explicit_values else generic_values
    phone = _clean_text(raw_phone, max_length=80)
    affirmative = {"1", "true", "yes", "on", "checked", "agree", "agreed"}
    communications_consent = bool(values) and all(
        _clean_text(value, max_length=32).casefold() in affirmative for value in values
    )
    # Source timestamps remain distinguishable from server receipt times.
    consent_timestamp = _parse_timestamp(raw_submitted_at) if communications_consent else None

    def channel_consent(keys: tuple[str, ...]) -> str:
        # A general form checkbox never grants SMS, AI-voice or program consent.
        # Preserve explicit restrictions; conflicting aliases fail closed.
        channel_values = [src[key] for src in sources for key in keys if key in src]
        allowed = bool(channel_values) and all(
            _clean_text(value, max_length=32).casefold() in affirmative
            for value in channel_values
        )
        return "true" if allowed else "false"

    return {
        "form_name": form_name,
        "name": name,
        "email": email,
        "submitted_at": submitted_at,
        # Keep source provenance separate from receive-time fallbacks and the
        # legacy downstream event_id (which is a forwarding deduplication key).
        "source_event_id": _source_event_id(payload),
        "source_submitted_at": _parse_timestamp(raw_submitted_at) or "",
        "consent_marketing_email": channel_consent(marketing_keys),
        "consent_sms": channel_consent(("consent_sms", "sms_consent", "smsConsent")),
        "consent_ai_voice": channel_consent(("consent_ai_voice", "ai_voice_consent", "aiVoiceConsent")),
        "program_consent": channel_consent(("program_consent", "programConsent")),
        "phone": phone,
        "communications_consent": "true" if communications_consent else "false",
        "consent_source": form_name if communications_consent else "",
        "consent_recorded_at": consent_timestamp or "",
    }


def _db_path() -> pathlib.Path:
    configured = str(
        os.getenv("NIJA_LEAD_DB_PATH")
        or os.getenv("NIJA_OUTREACH_DB_PATH")
        or "/app/data/nija_outreach.sqlite3"
    ).strip()
    return pathlib.Path(configured)


def _user_db_path() -> pathlib.Path:
    configured = str(os.getenv("NIJA_USER_DB_PATH") or "users.db").strip()
    return pathlib.Path(configured).expanduser()


def _connect() -> sqlite3.Connection:
    path = _db_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    connection = sqlite3.connect(str(path), timeout=10.0)
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA busy_timeout=10000")
    return connection


def _ensure_schema(connection: sqlite3.Connection) -> None:
    key = str(_db_path())
    with _DB_LOCK:
        if key in _SCHEMA_READY:
            return
        connection.executescript(
            """
            CREATE TABLE IF NOT EXISTS website_leads (
                event_key TEXT PRIMARY KEY,
                form_name TEXT NOT NULL,
                name TEXT NOT NULL,
                email TEXT NOT NULL,
                submitted_at TEXT NOT NULL,
                received_at TEXT NOT NULL,
                source_payload_json TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_website_leads_email
                ON website_leads(email, submitted_at);
            """
        )
        connection.commit()
        _SCHEMA_READY.add(key)


def _forward_key(payload: dict[str, Any], canonical: dict[str, str], event_key: str) -> str:
    """Form-agnostic key so one submission relabelled by two forms forwards once.

    An explicit upstream ID takes precedence so distinct same-time submissions
    are not merged merely because their timestamps match.
    """
    source_id = _source_event_id(payload)
    if source_id:
        identity = f"submission-id|{canonical['email'].casefold()}|{source_id}"
        return hashlib.sha256(identity.encode("utf-8")).hexdigest()
    stable_timestamp = _parse_timestamp(_raw_submission_timestamp(payload))
    if not stable_timestamp:
        return event_key
    identity = f"submission|{canonical['email'].casefold()}|{stable_timestamp}"
    return hashlib.sha256(identity.encode("utf-8")).hexdigest()


def _verified_legacy_forward_key(
    payload: dict[str, Any], canonical: dict[str, str]
) -> str | None:
    """Prove a legacy sent marker by its original stored source ID.

    Historical form aliases and submission timestamps may differ on replay,
    so never derive the old marker from the retry's form label or timestamp.
    Once proven, persist the alias on the durable forwarding disk; subsequent
    replays no longer depend on the replaceable intake database.
    """
    source_id = _source_event_id(payload)
    if not source_id:
        return None
    source_key = _forward_key(payload, canonical, "")
    try:
        with _DB_LOCK, _forward_connect() as conn:
            aliased = conn.execute(
                "SELECT legacy_key FROM website_lead_forward_aliases WHERE source_key=?",
                (source_key,),
            ).fetchone()
            if aliased:
                return aliased["legacy_key"]
    except (OSError, sqlite3.Error):
        return None

    try:
        with _DB_LOCK, _connect() as conn:
            _ensure_schema(conn)
            old_rows = conn.execute(
                """SELECT event_key, form_name, source_payload_json
                   FROM website_leads WHERE email=?
                   ORDER BY received_at DESC LIMIT 2000""",
                (canonical["email"],),
            ).fetchall()
    except (OSError, sqlite3.Error):
        return None

    for row in old_rows:
        try:
            old_payload = json.loads(row["source_payload_json"])
            if not isinstance(old_payload, dict) or _source_event_id(old_payload) != source_id:
                continue
            old_timestamp = _parse_timestamp(_raw_submission_timestamp(old_payload))
            if not old_timestamp:
                continue
            # Only pre-upgrade rows are valid evidence: current records are
            # keyed by the upstream ID, rather than this legacy timestamp.
            old_identity = "|".join(
                (str(row["form_name"]).casefold(), canonical["email"].casefold(), old_timestamp)
            )
            old_record_key = hashlib.sha256(old_identity.encode("utf-8")).hexdigest()
            if row["event_key"] != old_record_key:
                continue
            old_forward = f"submission|{canonical['email'].casefold()}|{old_timestamp}"
            legacy_key = hashlib.sha256(old_forward.encode("utf-8")).hexdigest()
            with _DB_LOCK, _forward_connect() as conn:
                conn.execute("BEGIN IMMEDIATE")
                prior_sent = conn.execute(
                    "SELECT 1 FROM website_lead_forwarding WHERE event_key=? AND state='sent'",
                    (legacy_key,),
                ).fetchone()
                if prior_sent:
                    conn.execute(
                        """INSERT OR IGNORE INTO website_lead_forward_aliases
                           (source_key, legacy_key, created_at) VALUES (?, ?, ?)""",
                        (source_key, legacy_key, _utcnow()),
                    )
                mapped = conn.execute(
                    "SELECT legacy_key FROM website_lead_forward_aliases WHERE source_key=?",
                    (source_key,),
                ).fetchone()
                conn.commit()
                if mapped:
                    return mapped["legacy_key"]
        except (TypeError, ValueError, OSError, sqlite3.Error):
            continue
    return None


def preseed_legacy_forward_aliases(*, dry_run: bool = True, max_rows: int = 50000) -> dict[str, int | bool]:
    """Pre-migrate proven old source IDs while the original intake DB exists.

    The intake DB can be replaced during a deployment; the forwarding DB must
    live on persistent storage. Run this in a controlled maintenance window,
    dry-run first. Never touch the trade ledger or contact customers.
    """
    if not isinstance(max_rows, int) or max_rows < 1 or max_rows > 50000:
        raise ValueError("max_rows must be between 1 and 50000")
    if not str(os.getenv("NIJA_LEAD_FORWARD_DB_PATH", "")).strip():
        raise RuntimeError("migration requires an explicit forwarding DB path")
    path = _db_path().resolve(strict=True)
    destination_path = _forward_db_path().resolve()
    if (path == destination_path or path.name == "trade_ledger.db"
            or destination_path.name == "trade_ledger.db"):
        raise RuntimeError("migration must not access trade ledger or reuse lead source DB")
    # mode=ro ensures this preflight never creates or changes intake records.
    source_uri = path.as_uri() + "?mode=ro"
    with sqlite3.connect(source_uri, uri=True, timeout=10.0) as source:
        source.row_factory = sqlite3.Row
        available = source.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='website_leads'"
        ).fetchone()
        if not available:
            raise RuntimeError("lead source database has no website_leads table")
        total = int(source.execute("SELECT COUNT(*) FROM website_leads").fetchone()[0])
        if total > max_rows:
            raise RuntimeError("source lead row count exceeds migration limit")
        rows = source.execute(
            """SELECT event_key, form_name, email, source_payload_json
               FROM website_leads ORDER BY received_at ASC"""
        ).fetchall()

    candidates: dict[str, str] = {}
    skipped = 0
    for row in rows:
        try:
            payload = json.loads(row["source_payload_json"])
            if not isinstance(payload, dict) or not _source_event_id(payload):
                continue
            canonical = normalize_lead_payload(payload)
            old_time = _parse_timestamp(_raw_submission_timestamp(payload))
            if not old_time or row["email"] != canonical["email"]:
                continue
            # Confirm this entry was written by the historical timestamp-based
            # algorithm, not by the new source-ID based implementation.
            old_record = "|".join(
                (str(row["form_name"]).casefold(), canonical["email"].casefold(), old_time)
            )
            old_record_key = hashlib.sha256(old_record.encode("utf-8")).hexdigest()
            if row["event_key"] != old_record_key:
                continue
            old_forward = f"submission|{canonical['email'].casefold()}|{old_time}"
            legacy_key = hashlib.sha256(old_forward.encode("utf-8")).hexdigest()
            source_key = _forward_key(payload, canonical, row["event_key"])
            if source_key in candidates and candidates[source_key] != legacy_key:
                raise RuntimeError("ambiguous legacy source ID mapping")
            candidates[source_key] = legacy_key
        except (ValueError, TypeError, KeyError, AttributeError):
            skipped += 1

    # Dry-run must not create tables or migrate columns on the production
    # forwarding store. Use SQLite read-only mode, not _forward_connect().
    if dry_run:
        destination = _forward_db_path().resolve(strict=True)
        forward = sqlite3.connect(destination.as_uri() + "?mode=ro", uri=True, timeout=10.0)
        forward.row_factory = sqlite3.Row
    else:
        forward = _forward_connect()

    aliased = 0
    try:
        with _DB_LOCK, forward:
            if not dry_run:
                forward.execute("BEGIN IMMEDIATE")
            try:
                table_exists = forward.execute(
                    "SELECT 1 FROM sqlite_master WHERE type='table' "
                    "AND name='website_lead_forward_aliases'"
                ).fetchone() is not None
                for source_key, legacy_key in candidates.items():
                    sent = forward.execute(
                        "SELECT 1 FROM website_lead_forwarding WHERE event_key=? AND state='sent'",
                        (legacy_key,),
                    ).fetchone()
                    if not sent:
                        continue
                    aliased += 1
                    prior = forward.execute(
                        "SELECT legacy_key FROM website_lead_forward_aliases WHERE source_key=?",
                        (source_key,),
                    ).fetchone() if table_exists else None
                    if prior and prior["legacy_key"] != legacy_key:
                        raise RuntimeError("conflicting durable legacy alias")
                    if not dry_run and not prior:
                        forward.execute(
                            """INSERT INTO website_lead_forward_aliases
                               (source_key, legacy_key, created_at) VALUES (?, ?, ?)""",
                            (source_key, legacy_key, _utcnow()),
                        )
                if not dry_run:
                    forward.commit()
            except Exception:
                if not dry_run:
                    forward.rollback()
                raise
    finally:
        forward.close()
    return {
        "source_rows": total,
        "candidates": len(candidates),
        "sent_aliases": aliased,
        "skipped_invalid": skipped,
        "dry_run": dry_run,
    }


def record_lead(
    payload: dict[str, Any], *, transaction: sqlite3.Connection | None = None,
) -> tuple[dict[str, str], str, bool]:
    """Record a lead, optionally inside an initialized caller-owned transaction."""
    canonical = normalize_lead_payload(payload)
    raw = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    # Canonical submitted_at is the current time if the source omits it,
    # so never use that dynamic fallback in the deduplication key.
    stable_timestamp = _parse_timestamp(_raw_submission_timestamp(payload))
    # Upstream IDs distinguish events that happen within one timestamp tick.
    source_id = _source_event_id(payload)
    source_reference = ("upstream:" + source_id) if source_id else (
        stable_timestamp or _stable_event_fallback(payload, raw)
    )
    identity = "|".join(
        (
            canonical["form_name"].casefold(),
            canonical["email"].casefold(),
            source_reference,
        )
    )
    event_key = hashlib.sha256(identity.encode("utf-8")).hexdigest()
    received_at = _utcnow()

    connection_context = _connect() if transaction is None else nullcontext(transaction)
    # A caller-owned write transaction already serializes on SQLite. Acquiring
    # the legacy process lock here could deadlock against another SQLite writer.
    lock = _DB_LOCK if transaction is None else nullcontext()
    with lock, connection_context as connection:
        if transaction is None:
            _ensure_schema(connection)
        cursor = connection.execute(
            """
            INSERT OR IGNORE INTO website_leads (
                event_key, form_name, name, email, submitted_at, received_at, source_payload_json
            ) VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (
                event_key,
                canonical["form_name"],
                canonical["name"],
                canonical["email"],
                canonical["submitted_at"],
                received_at,
                raw,
            ),
        )
        duplicate = cursor.rowcount == 0
        if duplicate and source_id:
            # A stable submission ID identifies one immutable customer intent.
            # Ignore a changed transport timestamp, but never silently accept
            # modified contact/consent data under an already stored identity.
            prior_row = connection.execute(
                "SELECT source_payload_json FROM website_leads WHERE event_key=?",
                (event_key,),
            ).fetchone()
            if prior_row is None:
                raise ValueError("Existing submission identity could not be verified")
            try:
                prior = normalize_lead_payload(json.loads(prior_row["source_payload_json"]))
            except (ValueError, TypeError, KeyError) as exc:
                raise ValueError("Existing submission requires identity review") from exc
            immutable_fields = (
                "email", "name", "phone", "communications_consent",
                "consent_marketing_email", "consent_sms",
                "consent_ai_voice", "program_consent",
            )
            if any(prior.get(field) != canonical.get(field) for field in immutable_fields):
                raise ValueError("Conflicting data for existing upstream submission ID")
        if transaction is None:
            connection.commit()
    return canonical, event_key, duplicate


def _forward_db_path() -> pathlib.Path:
    """Keep notification history on Render's mounted disk across bot redeploys.

    NIJA's live Render bot mounts persistent storage at /data, while /app/data
    may be replaced when a new container is deployed. A test/operator override
    permits an isolated location without affecting the trade ledger database.
    """
    override = str(os.getenv("NIJA_LEAD_FORWARD_DB_PATH") or "").strip()
    if override:
        return pathlib.Path(override)
    mount = pathlib.Path("/data")
    return mount / "nija_lead_forwarding.sqlite3" if mount.is_dir() else _db_path()


def _forward_connect() -> sqlite3.Connection:
    path = _forward_db_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path), timeout=10.0)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA busy_timeout=10000")
    conn.execute(
        """CREATE TABLE IF NOT EXISTS website_lead_forwarding (
            event_key TEXT PRIMARY KEY,
            state TEXT NOT NULL,
            lease_until REAL NOT NULL DEFAULT 0,
            lease_token TEXT NOT NULL DEFAULT ''
        )"""
    )
    conn.execute(
        """CREATE TABLE IF NOT EXISTS website_lead_forward_aliases (
            source_key TEXT PRIMARY KEY,
            legacy_key TEXT NOT NULL,
            created_at TEXT NOT NULL
        )"""
    )
    # Preserve existing durable records; upgrade a pre-fencing table in place.
    # BEGIN IMMEDIATE serializes the migration between service processes.
    with _DB_LOCK:
        conn.execute("BEGIN IMMEDIATE")
        try:
            columns = {row["name"] for row in conn.execute(
                "PRAGMA table_info(website_lead_forwarding)"
            )}
            if "lease_token" not in columns:
                conn.execute(
                    "ALTER TABLE website_lead_forwarding "
                    "ADD COLUMN lease_token TEXT NOT NULL DEFAULT ''"
                )
            conn.commit()
        except Exception:
            conn.rollback()
            conn.close()
            raise
    return conn


def _claim_forward(event_key: str, *, legacy_event_key: str | None = None) -> str | None:
    """Claim a uniquely fenced lease; stale senders cannot finish a newer claim.

    An expired sender may already have reached the provider. Hold its outcome
    for reconciliation rather than automatically sending again.
    """
    now = time.time()
    token = secrets.token_hex(16)
    with _DB_LOCK, _forward_connect() as connection:
        connection.execute("BEGIN IMMEDIATE")
        try:
            if legacy_event_key and legacy_event_key != event_key:
                legacy_sent = connection.execute(
                    "SELECT 1 FROM website_lead_forwarding WHERE event_key=? AND state='sent'",
                    (legacy_event_key,),
                ).fetchone()
                if legacy_sent:
                    migrated = connection.execute(
                        "UPDATE website_lead_forwarding "
                        "SET state='sent', lease_until=0, lease_token='' WHERE event_key=?",
                        (event_key,),
                    )
                    if migrated.rowcount == 0:
                        connection.execute(
                            "INSERT INTO website_lead_forwarding "
                            "(event_key, state, lease_until, lease_token) VALUES (?, 'sent', 0, '')",
                            (event_key,),
                        )
                    connection.commit()
                    return None

            connection.execute(
                "INSERT OR IGNORE INTO website_lead_forwarding (event_key, state, lease_until) "
                "VALUES (?, 'pending', 0)",
                (event_key,),
            )
            connection.execute(
                """UPDATE website_lead_forwarding SET state='uncertain'
                   WHERE event_key=? AND state='sending' AND lease_until <= ?""",
                (event_key, now),
            )
            claimed = connection.execute(
                """UPDATE website_lead_forwarding
                   SET state='sending', lease_until=?, lease_token=?
                   WHERE event_key=?
                     AND state='pending'
                     AND lease_until <= ?""",
                (now + _FORWARD_LOCK_LEASE_SECONDS, token, event_key, now),
            )
            connection.commit()
            return token if claimed.rowcount == 1 else None
        except Exception:
            connection.rollback()
            raise


def _finish_forward(event_key: str, *, claim_token: str, sent: bool, uncertain: bool = False) -> bool:
    """Only the current lease holder can record completion or retry state."""
    next_state = 'uncertain' if uncertain else ('sent' if sent else 'pending')
    retry_at = 0 if sent or uncertain else time.time() + _FORWARD_RETRY_BACKOFF_SECONDS
    with _DB_LOCK, _forward_connect() as connection:
        finished = connection.execute(
            """UPDATE website_lead_forwarding
               SET state=?, lease_until=?, lease_token=''
               WHERE event_key=? AND state='sending' AND lease_token=?""",
            (next_state, retry_at, event_key, claim_token),
        )
        connection.commit()
        return finished.rowcount == 1


def _lookup_user_by_email(email: str) -> dict[str, Any]:
    """Return the minimum account state required by trusted lifecycle automation."""
    path = _user_db_path()
    if not path.is_file():
        raise OSError("NIJA user database is unavailable")

    try:
        connection = sqlite3.connect(f"file:{path.resolve()}?mode=ro", uri=True, timeout=5.0)
        connection.row_factory = sqlite3.Row
        table = connection.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='users'"
        ).fetchone()
        if table is None:
            raise OSError("NIJA users table is unavailable")
        row = connection.execute(
            """
            SELECT user_id, enabled, email_verified
            FROM users
            WHERE lower(email) = ?
            LIMIT 1
            """,
            (email.lower(),),
        ).fetchone()
        connection.close()
    except (sqlite3.Error, OSError) as exc:
        raise OSError("NIJA user lookup is unavailable") from exc

    if row is None:
        return {"exists": False}
    return {
        "exists": True,
        "user_id": str(row["user_id"] or ""),
        "enabled": bool(row["enabled"]),
        "email_verified": bool(row["email_verified"]),
    }


def _configured_token() -> str:
    return str(
        os.getenv("NIJA_LEAD_WEBHOOK_TOKEN")
        or os.getenv("NIJA_OUTREACH_SERVICE_TOKEN")
        or ""
    ).strip()


def _authorized(handler: Any) -> tuple[bool, int, str]:
    expected = _configured_token()
    if not expected:
        return False, 503, "Lead intake authentication is not configured"
    provided = str(handler.headers.get("X-NIJA-Lead-Token", "") or "").strip()
    if not provided:
        authorization = str(handler.headers.get("Authorization", "") or "").strip()
        if authorization.lower().startswith("bearer "):
            provided = authorization[7:].strip()
    if not provided or not hmac.compare_digest(expected, provided):
        return False, 401, "Unauthorized"
    return True, 200, "ok"


def _read_json(handler: Any) -> dict[str, Any]:
    raw_length = str(handler.headers.get("Content-Length", "0") or "0")
    try:
        length = int(raw_length)
    except ValueError as exc:
        raise ValueError("Invalid Content-Length") from exc
    if length <= 0:
        raise ValueError("Lead payload is empty")
    if length > _MAX_BODY_BYTES:
        raise ValueError("Lead payload is too large")
    raw = handler.rfile.read(length)
    try:
        payload = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ValueError("Lead payload must be valid JSON") from exc
    if not isinstance(payload, dict):
        raise ValueError("Lead payload must be a JSON object")
    return payload


def _send_json(handler: Any, status_code: int, payload_obj: dict[str, Any]) -> None:
    body = json.dumps(payload_obj, separators=(",", ":")).encode("utf-8")
    try:
        handler.send_response(status_code)
        handler.send_header("Content-Type", "application/json")
        handler.send_header("Content-Length", str(len(body)))
        handler.send_header("Cache-Control", "no-store")
        handler.send_header("Connection", "close")
        handler.end_headers()
        handler.wfile.write(body)
    except (BrokenPipeError, ConnectionResetError):
        return


def _validated_forward_url(url: str) -> str:
    """Allow only NIJA's existing Zapier Catch Hook; never send customer PII elsewhere.

    This destination is an operator-configured server secret, not a browser URL.
    A malformed value fails closed before any provider request or lead replay.
    """
    try:
        parsed = urllib.parse.urlsplit(url)
        valid = (
            url == url.strip()
            and not any(ord(char) < 33 or ord(char) == 127 for char in url)
            and parsed.scheme == "https"
            and parsed.hostname == "hooks.zapier.com"
            and parsed.port is None
            and parsed.username is None
            and parsed.password is None
            and not parsed.query
            and not parsed.fragment
            and re.fullmatch(r"/hooks/catch/[0-9]+/[A-Za-z0-9_-]+/?", parsed.path) is not None
        )
    except ValueError:
        valid = False
    if not valid:
        raise OSError("Lead forward destination is not an approved Zapier Catch Hook")
    return url


class _NoLeadForwardRedirect(urllib.request.HTTPRedirectHandler):
    """A redirected POST can leak applicant data to an unapproved origin."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _forward(canonical: dict[str, str]) -> bool:
    raw_url = str(os.getenv("NIJA_LEAD_FORWARD_URL", "") or "")
    if not raw_url.strip():
        return False
    url = _validated_forward_url(raw_url)

    headers = {
        "Content-Type": "application/json",
        "Accept": "application/json",
        "User-Agent": "NIJA-Lead-Intake/1.0",
    }
    bearer = str(os.getenv("NIJA_LEAD_FORWARD_BEARER", "") or "").strip()
    if bearer:
        headers["Authorization"] = f"Bearer {bearer}"
    request = urllib.request.Request(
        url,
        data=json.dumps(canonical, separators=(",", ":")).encode("utf-8"),
        headers=headers,
        method="POST",
    )
    try:
        # urllib's default POST redirect handling can change methods and hosts.
        # Refuse every redirect: a provider must acknowledge the exact hook URL.
        opener = urllib.request.build_opener(_NoLeadForwardRedirect())
        with opener.open(request, timeout=10.0) as response:
            status = int(response.status)
            response.read(4096)
    except (urllib.error.HTTPError, urllib.error.URLError, TimeoutError, OSError) as exc:
        raise OSError("Unable to forward canonical lead payload") from exc
    if not 200 <= status < 300:
        raise OSError(f"Lead forwarder returned HTTP {status}")
    return True


def handle_lead_intake_post(handler: Any) -> bool:
    """Handle protected NIJA lead intake/account lookup POST routes."""
    path = urllib.parse.urlsplit(str(getattr(handler, "path", "") or "")).path
    if path not in {_LEAD_PATH, _ACCOUNT_CHECK_PATH}:
        return False

    authorized, status_code, detail = _authorized(handler)
    if not authorized:
        _send_json(handler, status_code, {"error": detail})
        return True

    try:
        payload = _read_json(handler)
    except ValueError as exc:
        _send_json(handler, 422, {"error": str(exc)})
        return True

    if path == _ACCOUNT_CHECK_PATH:
        email = normalize_email(payload.get("email"))
        if not email:
            _send_json(handler, 422, {"error": "A valid email is required"})
            return True
        try:
            account = _lookup_user_by_email(email)
        except OSError:
            # Account lookup is enrichment for lead routing, not a prerequisite
            # for acknowledging and emailing a valid lead. Report degraded state
            # without fabricating whether the account exists, and avoid provider
            # retry loops that can duplicate downstream customer messages.
            _send_json(
                handler,
                200,
                {
                    "lookup_available": False,
                    "exists": None,
                    "email_normalized": True,
                    "warning": "NIJA account lookup is temporarily unavailable",
                },
            )
            return True
        response: dict[str, Any] = {
            "lookup_available": True,
            "email_normalized": True,
            **account,
        }
        _send_json(handler, 200, response)
        return True

    try:
        canonical, event_key, duplicate = record_lead(payload)
    except ValueError as exc:
        _send_json(handler, 422, {"error": str(exc)})
        return True
    except (OSError, sqlite3.Error):
        # SQLite can fail on locks, corruption, or schema operations. Fail closed
        # without exposing driver details or attempting downstream delivery.
        _send_json(handler, 503, {"error": "Lead store unavailable"})
        return True

    # Keep a retryable Apollo CRM mirror separate from the existing Zapier
    # delivery path. Successful submission must not depend on Apollo uptime.
    crm_queued = False
    crm_error = False
    try:
        from render_lead_crm_sync import enqueue_lead
        crm_queued = enqueue_lead(canonical, event_key)
    except Exception as exc:
        crm_error = True
        print(f"NIJA_LEAD_CRM_QUEUE_FAILED reason={type(exc).__name__}", flush=True)

    forwarded = False
    forward_error = False
    forward_key = _forward_key(payload, canonical, event_key)
    legacy_key = event_key if forward_key != event_key else None
    if _source_event_id(payload):
        # Migrate timestamp-only sent history only when an old stored lead
        # proves it belonged to this exact upstream event. Otherwise a second
        # real submission with the same coarse timestamp could be suppressed.
        verified_legacy_key = _verified_legacy_forward_key(payload, canonical)
        if verified_legacy_key:
            legacy_key = verified_legacy_key
    try:
        # Duplicate/replayed webhooks must not resend completed notifications.
        claim_token = _claim_forward(forward_key, legacy_event_key=legacy_key)
    except (OSError, sqlite3.Error):
        claim_token = None
        forward_error = True
    if claim_token:
        uncertain = False
        try:
            forwarded = _forward({**canonical, "event_id": forward_key, "send_acknowledgment": False})
        except Exception as exc:
            # The canonical lead is already persisted; never expose webhook
            # URL, provider credentials, or payloads in error logs.
            forward_error = True
            uncertain = True
            print(f"NIJA_LEAD_FORWARD_FAILED reason={type(exc).__name__}", flush=True)
        finally:
            try:
                if not _finish_forward(forward_key, claim_token=claim_token, sent=forwarded, uncertain=uncertain):
                    forward_error = True
            except (OSError, sqlite3.Error):
                forward_error = True

    # Report durable state separately from HTTP/provider acceptance. Missing
    # visibility is never represented as pending or successful delivery.
    try:
        with _DB_LOCK, _forward_connect() as connection:
            row = connection.execute(
                "SELECT state FROM website_lead_forwarding WHERE event_key=?", (forward_key,)
            ).fetchone()
            forward_state = row['state'] if row else 'not_claimed'
    except (OSError, sqlite3.Error):
        forward_state = 'unavailable'
        forward_error = True
    if forward_state == 'uncertain':
        forward_error = True

    _send_json(
        handler,
        200 if duplicate else 201,
        {
            "accepted": True,
            "duplicate": duplicate,
            "lead_id": event_key[:16],
            "form_name": canonical["form_name"],
            "email_normalized": True,
            "forwarded": forwarded,
            "forward_error": forward_error,
            "forward_state": forward_state,
            "crm_queued": crm_queued,
            "crm_queue_error": crm_error,
        },
    )
    return True
