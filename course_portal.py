"""NIJA Foundations: authenticated, fail-closed course delivery.

Separate from subscription entitlements and all trading/broker permissions.
Assets are stored in private billing Postgres; never publish ZIP/PDF/MP3 URLs.
"""
from __future__ import annotations

import hashlib
import hmac
import html
import io
import json
import logging
import os
import re
import secrets
import time
import zipfile
from datetime import datetime, timedelta, timezone
from urllib.parse import quote

import requests
from flask import Blueprint, current_app, jsonify, make_response, redirect, request, send_file
from sqlalchemy import Boolean, Column, DateTime, Integer, LargeBinary, MetaData, String, Table, Text, func, insert, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.exc import IntegrityError, SQLAlchemyError

from course_fulfillment import (
    CourseLedger, expected_course_identity, expected_course_link,
    reconcile_session, sandbox_course_origin,
)
from course_private_video import configured_catalog, video_response

log = logging.getLogger("nija.billing.course_portal")
COOKIE = "nija_foundations_session"
_TEST_CLAIM_CSRF = "__Host-nija_foundations_claim_csrf"
_TEST_CLAIM_VALUE = re.compile(r"[A-Za-z0-9_-]{43}\Z")
BUNDLE = "foundations-customer-v1"
ALLOWED = {
    "04_NIJA_Video_and_Audiobook_Scripts.pdf": "d71de5c35dc3ce86ce3b3d079b4faafe9cd0e010600d94908a0084416fe8ccc1",
    "06_NIJA_Certificate_of_Completion.pdf": "3292378e9dac3ad45dcad4534ba2801da6033e4e3483015ec1e08375bfd48ade",
    "NIJA_12_Week_Trading_Practice_Journal.pdf": "726f7741b16634098435724ddfce3a8bd7822e199c93b36ca01c380bf2ea8e0d",
    "NIJA_AI_Trading_Foundations_Final_Audiobook_Under_50MB.mp3": "63df9831c4057bc966250ef487bca45f8ddaecd1e6a9debbef25326f6f811d96",
    "NIJA_Companion_Trading_Workbook.pdf": "bea77cfe213ce9abab738b0face6873af234815569c7e67bbca9c24c3aca63c5",
    "NIJA_Foundations_Start_Here.pdf": "e674016f8e14e0e11ca84262a9cd530c8190be209343a8efe43edfd3fc2dbc5d",
    "NIJA_Starter_Kit.pdf": "e617b689a300c3401f7609ff69d9eae8b08b584076c981721fa3b50cc45f938a",
    "NIJA_Trading_Foundations_eBook.pdf": "1fbec8ef0dfe46c0f15f9cc78a1db6ee656f6b346b6b80a20b8e8c97cdf24f38",
}
AUDIO = "NIJA_AI_Trading_Foundations_Final_Audiobook_Under_50MB.mp3"
MAX_ZIP = 58 * 1024 * 1024
# Limit individual database parameters on constrained isolated Postgres.
CHUNK_BYTES = 256 * 1024


def utcnow():
    return datetime.now(timezone.utc)


def _check_bundle_entries(archive):
    items = archive.infolist()
    names = {item.filename for item in items}
    if len(items) != len(ALLOWED) + 1 or names != set(ALLOWED) | {"file_manifest.json"}:
        raise ValueError("package_file_list_mismatch")
    if sum(item.file_size for item in items) > 52 * 1024 * 1024:
        raise ValueError("uncompressed_size_limit")


def _verified_member_bytes(archive, name):
    data = archive.read(name)
    if not hmac.compare_digest(hashlib.sha256(data).hexdigest(), ALLOWED[name]):
        raise ValueError("asset_digest_mismatch")
    if name.endswith(".pdf") and not data.startswith(b"%PDF-"):
        raise ValueError("invalid_pdf")
    if name.endswith(".mp3") and not (data.startswith(b"ID3") or data[:1] == b"\xff"):
        raise ValueError("invalid_audio")
    return data


def validate_bundle(payload):
    """Validate *both* the manifest and all original bytes before private storage."""
    if not payload or len(payload) > MAX_ZIP:
        raise ValueError("package_size_invalid")
    try:
        with zipfile.ZipFile(io.BytesIO(payload)) as archive:
            _check_bundle_entries(archive)
            manifest = json.loads(archive.read("file_manifest.json"))
            if not isinstance(manifest, list) or len(manifest) != len(ALLOWED):
                raise ValueError("manifest_mismatch")
            declared = {item["filename"]: item["sha256"] for item in manifest}
            if declared != ALLOWED:
                raise ValueError("manifest_mismatch")
            for name in ALLOWED:
                _verified_member_bytes(archive, name)
    except (zipfile.BadZipFile, KeyError, TypeError, json.JSONDecodeError) as exc:
        raise ValueError("invalid_package") from exc
    return hashlib.sha256(payload).hexdigest()


class PortalStore:
    def __init__(self, engine, *, initialize=True):
        self.engine = engine
        m = MetaData()
        self.assets = Table(
            "billing_course_private_assets", m,
            Column("bundle_id", String(80), primary_key=True),
            Column("data", LargeBinary, nullable=False),
            Column("sha256", String(64), nullable=False),
            Column("updated_at", DateTime(timezone=True), nullable=False),
        )
        # Staged chunks are invisible to customers until the manifest is committed.
        # Each chunk is independently hashed; no database write contains the full ZIP.
        self.asset_chunks = Table(
            "billing_course_private_asset_chunks", m,
            Column("bundle_sha256", String(64), primary_key=True),
            Column("part_index", Integer, primary_key=True),
            Column("data", LargeBinary, nullable=False),
            Column("part_sha256", String(64), nullable=False),
        )
        self.asset_manifests = Table(
            "billing_course_private_asset_manifests", m,
            Column("bundle_id", String(80), primary_key=True),
            Column("bundle_sha256", String(64), nullable=False),
            Column("part_count", Integer, nullable=False),
            Column("byte_length", Integer, nullable=False),
            Column("updated_at", DateTime(timezone=True), nullable=False),
        )
        self.outbox = Table(
            "billing_course_mail_outbox", m,
            Column("session_id", String(128), primary_key=True),
            Column("email", String(320), nullable=False),
            Column("status", String(24), nullable=False),
            Column("attempts", Integer, nullable=False, default=0),
            Column("provider_id", String(128)),
            Column("last_error", Text),
            Column("updated_at", DateTime(timezone=True), nullable=False),
        )
        self.tokens = Table(
            "billing_course_magic_tokens", m,
            Column("token_hash", String(64), primary_key=True),
            Column("session_id", String(128), nullable=False),
            Column("expires_at", DateTime(timezone=True), nullable=False),
            Column("consumed_at", DateTime(timezone=True)),
        )
        self.ratelimits = Table(
            "billing_course_access_ratelimit", m,
            Column("key", String(64), primary_key=True),
            Column("attempts", Integer, nullable=False),
            Column("updated_at", DateTime(timezone=True), nullable=False),
        )
        if initialize:
            m.create_all(engine)

    @staticmethod
    def _chunked_mode():
        # Never silently switch production storage or customer delivery.
        return (os.getenv("NIJA_COURSE_SANDBOX_MODE", "").strip().lower() == "true"
                and os.getenv("NIJA_COURSE_ASSET_CHUNKS", "").strip().lower() == "true")

    def _chunk_manifest(self, conn):
        row = conn.execute(select(self.asset_manifests).where(
            self.asset_manifests.c.bundle_id == BUNDLE)).first()
        return dict(row._mapping) if row else None

    def has_bundle(self):
        with self.engine.connect() as conn:
            if self._chunked_mode():
                info = self._chunk_manifest(conn)
                if info is not None:
                    count = conn.execute(select(func.count()).select_from(self.asset_chunks).where(
                        self.asset_chunks.c.bundle_sha256 == info["bundle_sha256"])).scalar_one()
                    return count == info["part_count"] and info["part_count"] > 0
            # Existing private bundles remain readable without data migration.
            return conn.execute(select(self.assets.c.bundle_id).where(
                self.assets.c.bundle_id == BUNDLE)).first() is not None

    def _import_chunked(self, payload, digest):
        if not payload or len(payload) > MAX_ZIP or hashlib.sha256(payload).hexdigest() != digest:
            raise ValueError("asset_digest_mismatch")
        count = (len(payload) + CHUNK_BYTES - 1) // CHUNK_BYTES
        # Each small, independently committed write bounds Postgres worker RAM.
        # A process crash may leave uncommitted-by-manifest pieces, never visible.
        for index in range(count):
            part = payload[index * CHUNK_BYTES:(index + 1) * CHUNK_BYTES]
            part_hash = hashlib.sha256(part).hexdigest()
            condition = ((self.asset_chunks.c.bundle_sha256 == digest)
                         & (self.asset_chunks.c.part_index == index))
            with self.engine.begin() as conn:
                # The stored digest alone cannot detect corrupted data on a retry.
                # Compare on the database side; never pull an unbounded corrupt blob.
                previous = conn.execute(select(
                    self.asset_chunks.c.part_sha256,
                    (self.asset_chunks.c.data == part).label("bytes_match"),
                ).where(condition)).one_or_none()
                if previous is not None and previous.part_sha256 == part_hash and previous.bytes_match:
                    continue
                values = {"data": part, "part_sha256": part_hash}
                if previous is None:
                    conn.execute(insert(self.asset_chunks).values(
                        bundle_sha256=digest, part_index=index, **values))
                else:
                    conn.execute(update(self.asset_chunks).where(condition).values(**values))

        # Independently reconstruct and hash the stored data before publication.
        restored = self._read_chunks_for_digest(digest, count, len(payload))
        if restored is None:
            raise RuntimeError("chunk_storage_verification_failed")
        with self.engine.begin() as conn:
            values = {"bundle_sha256": digest, "part_count": count,
                      "byte_length": len(payload), "updated_at": utcnow()}
            if self._chunk_manifest(conn) is None:
                conn.execute(insert(self.asset_manifests).values(bundle_id=BUNDLE, **values))
            else:
                conn.execute(update(self.asset_manifests).where(
                    self.asset_manifests.c.bundle_id == BUNDLE).values(**values))

    def _read_chunks_for_digest(self, digest, expected_count, expected_length):
        total = 0
        sequence = 0
        h = hashlib.sha256()
        parts = []
        with self.engine.connect() as conn:
            rows = conn.execute(select(
                self.asset_chunks.c.part_index, self.asset_chunks.c.data,
                self.asset_chunks.c.part_sha256).where(
                self.asset_chunks.c.bundle_sha256 == digest).order_by(
                self.asset_chunks.c.part_index))
            for index, value, part_sha in rows:
                part = bytes(value)
                if (index != sequence or not part or len(part) > CHUNK_BYTES
                        or hashlib.sha256(part).hexdigest() != part_sha):
                    return None
                sequence += 1
                total += len(part)
                h.update(part)
                parts.append(part)
        if sequence != expected_count or total != expected_length or h.hexdigest() != digest:
            return None
        return b"".join(parts)

    def import_bundle(self, payload, digest):
        if self._chunked_mode():
            return self._import_chunked(payload, digest)
        # Legacy format unchanged when explicit isolated chunk mode is disabled.
        with self.engine.begin() as conn:
            values = {"data": payload, "sha256": digest, "updated_at": utcnow()}
            if conn.execute(select(self.assets.c.bundle_id).where(
                    self.assets.c.bundle_id == BUNDLE)).first():
                conn.execute(update(self.assets).where(
                    self.assets.c.bundle_id == BUNDLE).values(**values))
            else:
                conn.execute(insert(self.assets).values(bundle_id=BUNDLE, **values))

    def _verified_archive(self):
        """Read the active format and verify stored checksums before returning bytes."""
        with self.engine.connect() as conn:
            info = self._chunk_manifest(conn) if self._chunked_mode() else None
            if info is None:
                row = conn.execute(select(self.assets.c.data, self.assets.c.sha256).where(
                    self.assets.c.bundle_id == BUNDLE)).first()
                if row is None:
                    return None
                payload, digest = row
                if (not payload or len(payload) > MAX_ZIP
                        or not hmac.compare_digest(hashlib.sha256(payload).hexdigest(), digest)):
                    return None
                return payload
        return self._read_chunks_for_digest(info["bundle_sha256"], info["part_count"], info["byte_length"])

    def verify_bundle_inventory(self):
        """Check all canonical package assets; print or export no course bytes."""
        payload = self._verified_archive()
        if payload is None:
            raise ValueError("course_bundle_missing_or_corrupt")
        return {"bundle_sha256": validate_bundle(payload), "package_assets_verified": len(ALLOWED)}

    def asset_bytes(self, name):
        from zlib import error as CompressionError
        if name not in ALLOWED and name != "NIJA_Foundations_Customer_Package.zip":
            return None
        payload = self._verified_archive()
        if payload is None:
            return None
        try:
            if name == "NIJA_Foundations_Customer_Package.zip":
                validate_bundle(payload)
                return payload
            with zipfile.ZipFile(io.BytesIO(payload)) as archive:
                _check_bundle_entries(archive)
                return _verified_member_bytes(archive, name)
        except (zipfile.BadZipFile, KeyError, ValueError, RuntimeError, OSError, CompressionError):
            # Treat corrupt or unreviewed private storage as unavailable to the buyer.
            return None

    def enqueue(self, sid, email):
        try:
            with self.engine.begin() as conn:
                conn.execute(insert(self.outbox).values(session_id=sid, email=email,
                    status="queued", attempts=0, updated_at=utcnow()))
        except IntegrityError:
            pass

    def pending(self, limit=10):
        stale = utcnow() - timedelta(minutes=15)
        with self.engine.connect() as conn:
            rows = conn.execute(select(self.outbox).where(
                ((self.outbox.c.status.in_(("queued", "error"))) |
                 ((self.outbox.c.status == "sending") &
                  (self.outbox.c.updated_at < stale))) &
                (self.outbox.c.attempts < 5)
            ).order_by(self.outbox.c.updated_at).limit(limit)).all()
            return [dict(r._mapping) for r in rows]

    def mark_sending(self, sid):
        stale = utcnow() - timedelta(minutes=15)
        with self.engine.begin() as conn:
            result = conn.execute(update(self.outbox).where(
                (self.outbox.c.session_id == sid) &
                ((self.outbox.c.status.in_(("queued", "error"))) |
                 ((self.outbox.c.status == "sending") &
                  (self.outbox.c.updated_at < stale))) &
                (self.outbox.c.attempts < 5)
            ).values(status="sending", attempts=self.outbox.c.attempts + 1, updated_at=utcnow()))
            return result.rowcount == 1

    def mint_initial(self, sid):
        # Stable across retries; Resend receives the same idempotency key + link.
        secret = os.environ["NIJA_COURSE_SESSION_SECRET"]
        digest = hmac.new(secret.encode(), ("delivery-v1:" + sid).encode(), hashlib.sha256).digest()
        import base64
        token = base64.urlsafe_b64encode(digest).decode().rstrip("=")
        token_hash = hashlib.sha256(token.encode()).hexdigest()
        try:
            with self.engine.begin() as conn:
                conn.execute(insert(self.tokens).values(
                    token_hash=token_hash, session_id=sid,
                    expires_at=utcnow() + timedelta(days=7)))
        except IntegrityError:
            pass
        return token

    def mark_mail(self, sid, status, provider_id=None, error=None):
        with self.engine.begin() as conn:
            conn.execute(update(self.outbox).where(self.outbox.c.session_id == sid).values(
                status=status, provider_id=provider_id, last_error=(error or "")[:240],
                updated_at=utcnow()))

    def mint(self, sid, expiry_hours=48):
        token = secrets.token_urlsafe(32)
        token_hash = hashlib.sha256(token.encode()).hexdigest()
        with self.engine.begin() as conn:
            conn.execute(insert(self.tokens).values(token_hash=token_hash,
                session_id=sid, expires_at=utcnow() + timedelta(hours=expiry_hours)))
        return token

    def inspect_unconsumed(self, token):
        """Check a recovery link without burning it during payment or service outages."""
        token_hash = hashlib.sha256(token.encode()).hexdigest()
        with self.engine.connect() as conn:
            row = conn.execute(select(self.tokens).where(
                self.tokens.c.token_hash == token_hash
            )).first()
        if row is None:
            return None
        data = dict(row._mapping)
        expires = data["expires_at"]
        if expires.tzinfo is None:
            expires = expires.replace(tzinfo=timezone.utc)
        if data["consumed_at"] is not None or expires <= utcnow():
            return None
        return data["session_id"]

    def consume(self, token):
        token_hash = hashlib.sha256(token.encode()).hexdigest()
        with self.engine.begin() as conn:
            now = utcnow()
            claimed = conn.execute(update(self.tokens).where(
                self.tokens.c.token_hash == token_hash,
                self.tokens.c.consumed_at.is_(None),
                self.tokens.c.expires_at > now,
            ).values(consumed_at=now).returning(self.tokens.c.session_id))
            return claimed.scalar_one_or_none()

    def allow_recovery(self, email, ip):
        window = int(time.time() // 3600)
        key = hashlib.sha256((email + "|" + ip + "|" + str(window)).encode()).hexdigest()
        with self.engine.begin() as conn:
            # Both supported billing databases serialize competing inserts on the key.
            upsert = {"postgresql": pg_insert, "sqlite": sqlite_insert}[conn.dialect.name]
            now = utcnow()
            statement = upsert(self.ratelimits).values(key=key, attempts=1, updated_at=now)
            result = conn.execute(statement.on_conflict_do_update(
                index_elements=[self.ratelimits.c.key],
                set_={"attempts": self.ratelimits.c.attempts + 1, "updated_at": now},
                where=self.ratelimits.c.attempts < 3,
            ).returning(self.ratelimits.c.key))
            return result.scalar_one_or_none() is not None


def _enabled(app):
    # Content access remains available if the email provider is temporarily down.
    return os.getenv("NIJA_COURSE_DELIVERY_ENABLED", "false").lower() == "true" and \
        _signer() is not None and app.config["COURSE_PORTAL_STORE"].has_bundle()


def _email_ready(app):
    return (not _sandbox_courses() or sandbox_course_origin() is not None) and \
        _enabled(app) and bool(os.getenv("RESEND_API_KEY"))


def _sandbox_courses():
    return os.getenv("NIJA_COURSE_SANDBOX_MODE", "").strip().lower() == "true"


def _test_recovery_role():
    # Bind the already identified TEST service even if its mode flag is omitted.
    return _sandbox_courses() or (
        os.getenv("RENDER_SERVICE_ID", "").strip() == "srv-dbc4oe5g1s2s73925fb0"
    )


def _stripe():
    # Existing billing-owned Stripe key; never use browser supplied Stripe keys.
    import stripe
    stripe.api_key = os.environ["STRIPE_SECRET_KEY"]
    return stripe


def _valid_paid(sid):
    ledger = current_app.config["COURSE_LEDGER"]
    record = ledger.get(sid)
    if not record or not record["granted"] or record["status"] != "paid":
        return None
    try:
        outcome = reconcile_session(_stripe(), ledger, sid)
    except Exception:
        log.exception("Course payment revalidation unavailable")
        return None
    if not outcome or not outcome["paid"]:
        return None
    return ledger.get(sid)


def _matches_verified_recipient(verified, requested):
    # A durable queue or recovery lookup can predate an authoritative update.
    # A claim grants access, so do not send it to a stale or unverified address.
    recipient = verified.get("customer_email") if verified else None
    return isinstance(recipient, str) and bool(recipient) and recipient == requested


def _signer():
    from itsdangerous import URLSafeTimedSerializer
    secret = os.getenv("NIJA_COURSE_SESSION_SECRET", "")
    if len(secret) < 32:
        return None
    return URLSafeTimedSerializer(secret, salt="nija-foundations-portal-v1")


def _session_record():
    signer = _signer()
    if not signer:
        return None
    token = request.cookies.get(COOKIE)
    if not token:
        return None
    from itsdangerous import BadSignature, SignatureExpired
    try:
        info = signer.loads(token, max_age=30*24*3600)
    except (BadSignature, SignatureExpired):
        return None
    rec = _valid_paid(info.get("sid", ""))
    if not rec or not hmac.compare_digest(rec["customer_email"], info.get("email", "")):
        return None
    return rec


def _layout(title, body):
    return ('<!doctype html><html lang="en"><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width, initial-scale=1">'
        '<title>' + html.escape(title) + ' — NIJA Trading Foundations</title>'
        '<style>body{background:#0d1018;color:#fff;font:16px system-ui,sans-serif;'
        'max-width:850px;margin:50px auto;padding:22px;line-height:1.6}a{color:#f3ca6c}'
        '.card{border:1px solid #6b572a;border-radius:16px;padding:24px;margin:18px 0}'
        'button{padding:12px 22px;background:#d7ae47;color:#141414;border:0;border-radius:6px}'
        'input{padding:12px;min-width:240px}h1{color:#f2cb70}</style></head>'
        '<body><p><strong>NIJA AI TRADING</strong> · Education</p><h1>'
        + html.escape(title) + '</h1>' + body + '<p>Support: '
        '<a href="mailto:support@nijaaitrading.com">support@nijaaitrading.com</a></p>'
        '<small>Educational material only. No trading profits are guaranteed.</small></body></html>')


def _harden_test_claim_response(response):
    response.headers["Cache-Control"] = "no-store, max-age=0"
    response.headers["Referrer-Policy"] = "same-origin"
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["Content-Security-Policy"] = (
        "default-src 'none'; style-src 'unsafe-inline'; form-action 'self'; "
        "base-uri 'none'; frame-ancestors 'none'")
    return response


def _test_claim_response(body="", status=200):
    return _harden_test_claim_response(make_response(body, status))


def _test_claim_origin():
    origin = sandbox_course_origin() if _sandbox_courses() else None
    return origin if origin and request.host_url.rstrip("/") == origin else None


def _email_access(email, sid, token, *, delivery=False):
    # This test-only service can NEVER deliver to an actual customer, even if
    # an old paid test record is retried or a test webhook is replayed.
    test_claim = _test_recovery_role()
    if test_claim:
        if not _sandbox_courses() or email.strip().lower() != "delivered@resend.dev":
            raise RuntimeError("sandbox_simulator_recipient_required")
        origin = sandbox_course_origin()
        if origin is None:
            raise RuntimeError("sandbox_course_origin_required")
    else:
        origin = os.getenv("NIJA_COURSE_PUBLIC_URL", "https://nija-billing-api.onrender.com").rstrip("/")
    key = os.getenv("RESEND_API_KEY", "")
    # Rev 137: the claim secret travels in the URL FRAGMENT, which browsers never
    # send to any server, proxy, CDN or platform request log.
    # TEST role: clean link plus a separate one-time code typed into a CSRF-bound form.
    # Every other role: the secret travels only in the fragment.
    if test_claim:
        if not _TEST_CLAIM_VALUE.fullmatch(token):
            raise RuntimeError("invalid_test_claim_code")
        link = origin + "/course-portal/claim"
        claim_instruction = (" Open the course page and enter this one-time code:</p><p><code>"
                             + html.escape(token) + "</code></p>")
        claim_expiration = "This access code expires in "
    else:
        link = origin + "/course-portal/claim#t=" + quote(token)
        claim_instruction = " Use this one-time secure link to open your purchased materials:</p>"
        claim_expiration = "This secure link expires in "
    if not key:
        raise RuntimeError("resend_not_configured")
    message = {
        "from": os.getenv("NIJA_COURSE_SENDER", "NIJA AI Trading <support@nijaaitrading.com>"),
        "to": [email], "subject": "Your NIJA Trading Foundations access is ready",
        "html": "<h2>NIJA Trading Foundations</h2><p>Your payment has been verified."
                + claim_instruction + '<p><a href="' + html.escape(link, quote=True)
                + '">Open My Course</a></p><p>' + claim_expiration + ("7 days" if delivery else "48 hours") +
                ". You can restore access later from the course portal.</p>"
                "<p>Includes your eBook, audiobook, workbook, fillable practice journal, "
                "scripts, certificate template, Start Here guide and bonus Starter Kit.</p>"
                "<p>This is educational material, not financial advice or a profit guarantee.</p>"
                "<p>Support: support@nijaaitrading.com</p>"
    }
    response = requests.post("https://api.resend.com/emails", json=message, headers={
        "Authorization": "Bearer " + key,
        "Content-Type": "application/json",
        "Idempotency-Key": ("nija-foundations-delivery-v1-" + sid if delivery else
                            "nija-foundations-recovery-v1-" + hashlib.sha256(token.encode()).hexdigest()),
    }, timeout=5)
    if response.status_code not in (200, 201):
        raise RuntimeError("provider_rejected_" + str(response.status_code))
    return response.json().get("id")


def _dispatch_one(sid, email):
    store = current_app.config["COURSE_PORTAL_STORE"]
    if not _email_ready(current_app) or not store.mark_sending(sid):
        return
    verified = _valid_paid(sid)
    if not verified:
        store.mark_mail(sid, "error", error="payment_not_verified")
        return
    if not _matches_verified_recipient(verified, email):
        store.mark_mail(sid, "error", error="recipient_not_verified")
        return
    try:
        token = store.mint_initial(sid)
        provider_id = _email_access(verified["customer_email"], sid, token, delivery=True)
        if not provider_id:
            raise RuntimeError("provider_message_id_missing")
        store.mark_mail(sid, "sent", provider_id=provider_id)
    except Exception as exc:
        log.error("NIJA course delivery email unavailable: %s", type(exc).__name__)
        store.mark_mail(sid, "error", error=type(exc).__name__)


def on_course_payment(app, session_id):
    """Called after a signed Stripe event has been reconciled into the course ledger."""
    if not session_id:
        return
    with app.app_context():
        ledger = app.config["COURSE_LEDGER"].get(session_id)
        if not ledger or not ledger["granted"] or ledger["status"] != "paid":
            return
        store = app.config["COURSE_PORTAL_STORE"]
        store.enqueue(session_id, ledger["customer_email"])
        _dispatch_one(session_id, ledger["customer_email"])


def register_course_portal(app, billing_store):
    portal = Blueprint("nija_course_portal", __name__, url_prefix="/course-portal")
    store = PortalStore(billing_store.engine)
    app.config["COURSE_PORTAL_STORE"] = store

    @portal.get("/")
    def course_home():
        return _layout("Course Access", '<div class="card"><p>Already purchased? '
            'Enter the email used at checkout to receive a secure access link.</p>'
            '<form method="post" action="/course-portal/recover">'
            '<label for="recovery-email">Checkout email</label> '
            '<input id="recovery-email" type="email" name="email" autocomplete="email" required maxlength="320">'
            '<button type="submit">Email My Access Link</button></form></div>')

    @portal.post("/recover")
    def recover():
        email = (request.form.get("email") or "").strip().lower()[:320]
        ip = request.remote_addr or "unknown"
        if "@" in email and store.allow_recovery(email, ip) and _email_ready(current_app):
            ledger = current_app.config["COURSE_LEDGER"]
            with store.engine.connect() as conn:
                found = conn.execute(select(ledger.table.c.session_id).where(
                    (ledger.table.c.customer_email == email) &
                    (ledger.table.c.granted.is_(True))
                ).limit(5)).all()
            for r in found:
                sid = r[0]
                verified = _valid_paid(sid)
                if _matches_verified_recipient(verified, email):
                    try:
                        token = store.mint(sid)
                        _email_access(verified["customer_email"], sid, token)
                    except Exception:
                        log.exception("Course recovery email failed")
                    break
        return _layout("Check Your Email", "<p>If this email has a verified course purchase, "
            "you'll receive a secure access link. Please check your inbox and spam folder.</p>"), 202

    def _claim_invalid():
        return _layout("Access Link Invalid", "<p>This link is expired, already used or unavailable. "
            '<a href="/course-portal/">Recover access</a>.</p>'), 403

    @portal.get("/claim")
    def claim_page():
        if _test_recovery_role():
            # TEST role: clean inert form; nothing is read, minted, consumed or echoed.
            if not _test_claim_origin():
                return _test_claim_response("Claim unavailable", 404)
            if request.query_string:
                return _test_claim_response("Legacy claim unavailable", 410)
            if request.method == "HEAD":
                return _test_claim_response(status=204)
            csrf = secrets.token_urlsafe(32)
            page = _layout("Enter Your Course Access Code",
                '<form method="post" action="/course-portal/claim" autocomplete="off">'
                '<label for="claim-code">Code from your TEST email</label>'
                '<input id="claim-code" name="token" type="password" required maxlength="43" '
                'autocomplete="off" autocapitalize="off" spellcheck="false">'
                '<input type="hidden" name="csrf" value="' + html.escape(csrf, quote=True) + '">'
                '<button type="submit">Open My Course</button></form>')
            response = _test_claim_response(page)
            response.set_cookie(_TEST_CLAIM_CSRF, csrf, max_age=600,
                                secure=True, httponly=True, samesite="Strict", path="/")
            return response
        # Mail clients can inspect link metadata before the purchaser opens it.
        if request.method == "HEAD":
            return "", 204
        legacy = request.args.get("token", "")
        if legacy:
            # Rev 137: a token that arrived in a query string has been exposed to
            # request logs.  Retire it without granting access and never echo it.
            if len(legacy) <= 128:
                try:
                    store.consume(legacy)
                except Exception:
                    log.error("Legacy claim retirement unavailable")
            resp = make_response(_layout("Access Link Retired",
                "<p>This older link format is no longer accepted for security reasons. "
                '<a href="/course-portal/">Request a new access link</a>.</p>'), 403)
            resp.headers["Cache-Control"] = "no-store"
            return resp
        # No secret reaches the server on GET: a script moves the fragment into
        # a POST body and clears it from the address bar and history.
        body = ('<form id="c" method="post" action="/course-portal/claim">'
                '<input type="hidden" name="token" id="t"><noscript><p>JavaScript is required to open '
                'this secure link.</p></noscript><button type="submit">Open my course</button></form>'
                '<script>(function(){var h=location.hash||"";var m=/^#t=([A-Za-z0-9_-]{1,128})$/.exec(h);'
                'if(!m){return;}document.getElementById("t").value=m[1];'
                'history.replaceState(null,"",location.pathname);document.getElementById("c").submit();})();</script>')
        resp = make_response(_layout("Open Your Course", body))
        resp.headers["Cache-Control"] = "no-store"
        return resp

    @portal.post("/claim")
    def claim():
        if _test_recovery_role():
            origin = _test_claim_origin()
            if not origin:
                return _test_claim_response("Claim unavailable", 404)
            if request.query_string or request.headers.get("Origin") != origin:
                return _test_claim_response("Invalid claim request", 403)
            if (request.mimetype != "application/x-www-form-urlencoded" or
                    request.content_length is None or not 0 < request.content_length <= 1024):
                return _test_claim_response("Invalid claim request", 400)
            form = request.form
            tokens, csrf_values = form.getlist("token"), form.getlist("csrf")
            cookie = request.cookies.get(_TEST_CLAIM_CSRF, "")
            if (set(form) != {"csrf", "token"} or len(tokens) != 1 or len(csrf_values) != 1
                    or not _TEST_CLAIM_VALUE.fullmatch(tokens[0])
                    or not _TEST_CLAIM_VALUE.fullmatch(csrf_values[0])
                    or not _TEST_CLAIM_VALUE.fullmatch(cookie)
                    or not hmac.compare_digest(csrf_values[0], cookie)):
                return _test_claim_response("Invalid claim request", 403)
            result = _redeem_claim_token(tokens[0])
            if isinstance(result, tuple):
                return _test_claim_response(*result)
            _harden_test_claim_response(result)
            result.delete_cookie(_TEST_CLAIM_CSRF, secure=True, httponly=True,
                                 samesite="Strict", path="/")
            return result
        return _redeem_claim_token(request.form.get("token", ""))

    def _redeem_claim_token(token):
        if not token or len(token) > 128:
            return _layout("Access Link Invalid", "<p>Request a new access link from the course portal.</p>"), 403
        signer = _signer()
        if not _enabled(current_app) or not signer:
            return _claim_invalid()
        # Verify entitlement first. A transient Stripe failure or disabled
        # delivery must not permanently consume an otherwise valid access link.
        sid = store.inspect_unconsumed(token)
        rec = _valid_paid(sid) if sid else None
        if not rec or store.consume(token) != sid:
            return _claim_invalid()
        cookie = signer.dumps({"sid": sid, "email": rec["customer_email"]})
        resp = make_response(redirect("/course-portal/library", code=303))
        resp.set_cookie(COOKIE, cookie, max_age=30*24*3600, secure=True,
                        httponly=True, samesite="Lax", path="/course-portal")
        resp.headers["Cache-Control"] = "no-store"
        return resp

    @portal.get("/thank-you")
    def thank_you():
        sid = (request.args.get("session_id") or "").strip()
        if not sid.startswith("cs_") or len(sid) > 128:
            return _layout("Verify Your Purchase", '<p>Course access is granted only after '
                'secure payment verification. <a href="/course-portal/">Restore an existing purchase</a>.</p>')
        if _enabled(current_app):
            rec = _valid_paid(sid)
            if rec:
                store.enqueue(sid, rec["customer_email"])
                _dispatch_one(sid, rec["customer_email"])
                return _layout("Payment Verified", "<p>Your payment was verified. "
                    "Check the email used at checkout for your secure course access link.</p>")
        return _layout("Payment Verification Pending", "<p>We have not confirmed this payment. "
            "Please check back or contact support; course access is not granted until verified.</p>")

    @portal.get("/library")
    def library():
        rec = _session_record() if _enabled(current_app) else None
        if not rec:
            return redirect("/course-portal/", code=303)
        entries = []
        for name in ALLOWED:
            label = ("Audiobook — listen or download" if name == AUDIO else
                     name.replace("NIJA_", "").replace("_", " ").replace(".pdf", ""))
            entries.append('<li><a href="/course-portal/file/' + quote(name) + '">' +
                           html.escape(label) + '</a></li>')
        player = '<audio controls preload="none" style="width:100%" src="/course-portal/file/' + quote(AUDIO) + '"></audio>'
        body = '<p>Welcome to your purchased education materials. Start with the Start Here guide.</p>'
        body += '<div class="card"><ul>' + "".join(entries) + '</ul>' + player + '</div>'
        body += '<p><a href="/course-portal/file/NIJA_Foundations_Customer_Package.zip">Download complete package</a></p>'
        body += '<p>Scripts are not finished lesson videos. The certificate is a template.</p>'
        _, videos = configured_catalog()
        if videos:
            body += '<section><h2>Lesson videos</h2>'
            for key, item in videos.items():
                body += ('<h3>' + html.escape(item["title"]) + '</h3>'
                         '<video controls playsinline preload="none" style="width:100%" '
                         'src="/course-portal/video/' + key + '"></video>')
            body += '</section>'
        return _layout("Your Course Library", body)

    @portal.get("/video/<lesson_id>")
    def lesson_video(lesson_id):
        # Revalidate the existing paid entitlement on every request, including seeks.
        rec = _session_record() if _enabled(current_app) else None
        if not rec:
            return jsonify({"error": "verified_course_access_required"}), 403
        root, videos = configured_catalog()
        entry = videos.get(lesson_id)
        if not entry or root is None:
            return jsonify({"error": "asset_not_available"}), 404
        try:
            return video_response(root, entry)
        except (OSError, ValueError):
            return jsonify({"error": "asset_not_available"}), 404

    @portal.get("/file/<filename>")
    def file_download(filename):
        rec = _session_record() if _enabled(current_app) else None
        if not rec:
            return jsonify({"error": "verified_course_access_required"}), 403
        data = store.asset_bytes(filename)
        if data is None:
            return jsonify({"error": "asset_not_available"}), 404
        mime = ("audio/mpeg" if filename.endswith(".mp3") else
                "application/pdf" if filename.endswith(".pdf") else "application/zip")
        resp = send_file(io.BytesIO(data), mimetype=mime, download_name=filename,
                         as_attachment=not filename.endswith(".mp3"), conditional=True)
        resp.headers["Cache-Control"] = "private, no-store"
        resp.headers["X-Content-Type-Options"] = "nosniff"
        return resp

    def _admin_allowed():
        secret = os.getenv("NIJA_COURSE_UPLOAD_SECRET", "")
        got = request.headers.get("Authorization", "").removeprefix("Bearer ").strip()
        return len(secret) >= 32 and hmac.compare_digest(secret, got)

    @portal.get("/admin/")
    def admin_home():
        # Credential is entered only in this browser and never stored in cookies or URLs.
        return _layout("Private Course Package Upload", '''
        <div class="card"><p>Operator only. Select the original validated NIJA
        Foundations customer ZIP, then enter the private upload token
        configured on Render. Neither token nor archive is made public.</p>
        <p><input id="archive" type="file" accept=".zip"></p>
        <p><input id="operator-token" type="password" autocomplete="off"
        placeholder="Private upload token"></p>
        <button type="button" id="import-button">Upload Protected Package</button>
        <button type="button" id="preview-button">Review Paid Test Orders (Read Only)</button>
        <button type="button" id="simulated-email-button">Verify Sandbox Email Sender (Simulator Only)</button>
        <button type="button" id="reconcile-test-button" disabled>Reconcile Two Missing TEST Grants (No Emails)</button>
        <pre id="import-result" role="status"></pre></div>
        <script>
        let missingTestSessions=[];
        document.getElementById("simulated-email-button").addEventListener("click",async()=>{
          const input=document.getElementById("operator-token");
          const output=document.getElementById("import-result");
          const button=document.getElementById("simulated-email-button");
          if(!input.value){output.textContent="Enter the private upload token.";return;}
          button.disabled=true;output.textContent="Contacting the Resend simulator; no customer is contacted…";
          try {
            const res=await fetch("/course-portal/admin/test-simulator-email",{
              method:"POST",headers:{"Authorization":"Bearer "+input.value,
                "Content-Type":"application/json"},
              credentials:"same-origin",cache:"no-store",
              body:JSON.stringify({confirmation:"SIMULATOR_ONLY"})
            });
            const result=await res.json();
            output.textContent=res.ok && result.simulated === true && result.provider_accepted === true
              ? "Resend accepted a SIMULATED delivery to delivered@resend.dev. No purchase or course link was created."
              : "Sandbox email test unavailable: "+(result.error||res.status);
          } catch(e) {output.textContent="Sender test unavailable; no customer email sent.";}
          finally {input.value="";button.disabled=false;}
        });
        document.getElementById("preview-button").addEventListener("click",async()=>{
          const input=document.getElementById("operator-token");
          const output=document.getElementById("import-result");
          if(!input.value){output.textContent="Enter the private upload token.";return;}
          const button=document.getElementById("preview-button");
          button.disabled=true;output.textContent="Checking test order evidence…";
          try {
            const res=await fetch("/course-portal/admin/preview",{
              method:"GET",headers:{"Authorization":"Bearer "+input.value},
              credentials:"same-origin",cache:"no-store"
            });
            const result=await res.json();
            if(!res.ok||!result.dry_run){output.textContent="Review unavailable: "+(result.error||res.status);return;}
            const ids=Array.isArray(result.missing_test_session_ids) ? result.missing_test_session_ids : [];
            missingTestSessions=(ids.length===2 && ids.every(s=>typeof s==="string" && s.startsWith("cs_test_"))) ? ids : [];
            document.getElementById("reconcile-test-button").disabled=missingTestSessions.length!==2;
            const counts=result.counts||{};
            const keys=["paid","pending_or_unpaid","already_reconciled","paid_without_entitlement"];
            output.textContent="DRY RUN — NO ORDERS CHANGED\\n"+
              keys.map(key=>key+": "+Number(counts[key]||0)).join("\\n")+
              (result.has_more?"\\nAdditional Stripe pages exist; totals incomplete.":"");
          } catch(e) {output.textContent="Order preview unavailable; no orders changed.";}
          finally {input.value="";button.disabled=false;}
        });
        document.getElementById("reconcile-test-button").addEventListener("click",async()=>{
          const input=document.getElementById("operator-token");
          const output=document.getElementById("import-result");
          if(missingTestSessions.length!==2){output.textContent="Review missing test orders again first.";return;}
          if(!input.value){output.textContent="Enter the private upload token again.";return;}
          const button=document.getElementById("reconcile-test-button");
          button.disabled=true;output.textContent="Verifying two Stripe TEST payments; no emails sent…";
          try {
            const res=await fetch("/course-portal/admin/reconcile-test-missing",{
              method:"POST",
              headers:{"Authorization":"Bearer "+input.value,"Content-Type":"application/json"},
              credentials:"same-origin",cache:"no-store",
              body:JSON.stringify({expected_session_ids:missingTestSessions})
            });
            const result=await res.json();
            output.textContent=res.ok
              ? "Verified TEST entitlements reconciled: "+Number(result.reconciled||0)+
                ". Email delivery stayed OFF. Review orders again."
              : "Reconciliation blocked: "+(result.error||res.status);
          } catch(e) {output.textContent="Reconciliation unavailable; recheck before retrying.";}
          finally {input.value="";missingTestSessions=[];button.disabled=true;}
        });
        document.getElementById("import-button").addEventListener("click",async()=>{
          const f=document.getElementById("archive").files[0];
          const input=document.getElementById("operator-token");
          const output=document.getElementById("import-result");
          if(!f||!input.value){output.textContent="Select a ZIP and enter your token.";return;}
          const form=new FormData();form.append("package",f);
          const button=document.getElementById("import-button");button.disabled=true;
          output.textContent="Uploading and verifying private files…";
          try {
            const res=await fetch("/course-portal/admin/import",{method:"POST",
              headers:{"Authorization":"Bearer "+input.value},
              credentials:"same-origin",body:form});
            const result=await res.json();
            output.textContent=res.ok
              ? "Verified: "+result.files+" files. SHA-256: "+result.bundle_sha256
              : "Upload rejected: "+(result.error||res.status);
          } catch(e) {output.textContent="Upload failed. Retry safely.";}
          input.value="";button.disabled=false;
        });
        </script>
        ''')

    @portal.post("/admin/test-simulator-email")
    def test_simulator_email():
        """One strictly simulated sending diagnostic; no Stripe, access or customer data.

        This cannot run in production or while any course email fulfillment is on.
        Resend's delivered@resend.dev simulator never delivers to a real inbox.
        """
        if not _admin_allowed():
            return jsonify({"error": "unauthorized"}), 403
        body = request.get_json(silent=True)
        if not isinstance(body, dict) or body.get("confirmation") != "SIMULATOR_ONLY":
            return jsonify({"error": "simulator_confirmation_required"}), 400
        identity = expected_course_identity()
        if (os.getenv("NIJA_COURSE_SANDBOX_MODE", "").lower() != "true"
                or not identity or identity[3] is not False
                or os.getenv("NIJA_COURSE_DELIVERY_ENABLED", "false").lower() != "false"
                or not os.getenv("RESEND_API_KEY")
                or not store.has_bundle()):
            return jsonify({"error": "isolated_simulator_unavailable"}), 503
        # Daily idempotency prevents an admin page double-click sending twice.
        today = utcnow().strftime("%Y-%m-%d")
        message = {
            "from": os.getenv("NIJA_COURSE_SENDER",
                              "NIJA AI Trading <support@nijaaitrading.com>"),
            "to": ["delivered@resend.dev"],
            "subject": "NIJA isolated course sender check (SIMULATED)",
            "text": ("NIJA sandbox-only email transport check. No payment, customer, "
                     "purchase entitlement or course access link was created.")
        }
        try:
            response = requests.post("https://api.resend.com/emails",
                json=message, headers={
                    "Authorization": "Bearer " + os.environ["RESEND_API_KEY"],
                    "Content-Type": "application/json",
                    "Idempotency-Key": "nija-course-simulator-v1-" + today
                }, timeout=8)
            if response.status_code not in (200, 201) or not response.json().get("id"):
                return jsonify({"error": "simulated_provider_not_accepted"}), 503
        except (requests.RequestException, ValueError):
            log.warning("Simulated course sender check failed without customer data")
            return jsonify({"error": "simulated_sender_unavailable"}), 503
        return jsonify({"provider_accepted": True, "simulated": True,
                        "email_sent_to_real_customer": False,
                        "course_access_granted": False, "test_mode": True})

    @portal.post("/admin/import")
    def admin_import():
        if not _admin_allowed():
            return jsonify({"error": "unauthorized"}), 403
        if request.content_length is None or request.content_length > MAX_ZIP + 1024 * 1024:
            return jsonify({"error": "invalid_size"}), 413
        package = request.files.get("package")
        if not package:
            return jsonify({"error": "package_required"}), 400
        payload = package.stream.read(MAX_ZIP + 1)
        try:
            digest = validate_bundle(payload)
        except ValueError as exc:
            return jsonify({"error": str(exc)}), 422
        try:
            store.import_bundle(payload, digest)
        except (SQLAlchemyError, RuntimeError, ValueError) as exc:
            # Never echo database connection strings, ZIP content or auth tokens.
            log.error("Protected package storage unavailable: %s", type(exc).__name__)
            return jsonify({"error": "course_storage_unavailable"}), 503
        # Flush pre-existing paid orders after the private package is available.
        # Failed emails remain durable for subsequent admin retry or buyer recovery.
        attempted = 0
        if _email_ready(current_app):
            for item in store.pending(10):
                _dispatch_one(item["session_id"], item["email"])
                attempted += 1
        return jsonify({"uploaded": True, "files": len(ALLOWED),
                        "bundle_sha256": digest, "queued_attempted": attempted})

    @portal.post("/admin/retry")
    def admin_retry():
        if not _admin_allowed():
            return jsonify({"error": "unauthorized"}), 403
        count = 0
        for job in store.pending(10):
            _dispatch_one(job["session_id"], job["email"])
            count += 1
        return jsonify({"attempted": count})

    @portal.get("/admin/preview")
    def admin_preview():
        if not _admin_allowed():
            return jsonify({"error": "unauthorized"}), 403
        # A reconciliation preview never changes entitlements or sends email.
        link = expected_course_link()
        if not link:
            return jsonify({"error": "course_identity_not_ready"}), 503
        try:
            sessions = _stripe().checkout.Session.list(payment_link=link, limit=100)
            data = sessions.get("data", [])
        except Exception:
            return jsonify({"error": "stripe_history_unavailable"}), 503
        history = {"paid": 0, "pending_or_unpaid": 0, "already_reconciled": 0,
                   "paid_without_entitlement": 0}
        missing_ids = []
        ledger = current_app.config["COURSE_LEDGER"]
        for session in data:
            sid = session.get("id")
            paid = session.get("payment_status") == "paid" and session.get("status") == "complete"
            if paid:
                history["paid"] += 1
                recorded = ledger.get(sid)
                if recorded and recorded["granted"]:
                    history["already_reconciled"] += 1
                else:
                    history["paid_without_entitlement"] += 1
                    if (os.getenv("NIJA_COURSE_SANDBOX_MODE", "").lower() == "true"
                            and os.getenv("NIJA_COURSE_DELIVERY_ENABLED", "false").lower() != "true"
                            and session.get("livemode") is False
                            and session.get("payment_link") == link
                            and isinstance(sid, str) and sid.startswith("cs_test_")):
                        missing_ids.append(sid)
            else:
                history["pending_or_unpaid"] += 1
        return jsonify({"counts": history, "has_more": bool(sessions.get("has_more")),
                        "missing_test_session_ids": missing_ids
                        if not bool(sessions.get("has_more")) else [],
                        "dry_run": True})

    @portal.post("/admin/reconcile-test-missing")
    def reconcile_test_missing():
        """Only the two browser-previewed, independently paid TEST sessions may be repaired.

        This route cannot send email, enqueue access links, or operate in production.
        Existing Stripe server reconciliation validates checkout price/product, paid
        amount, charge status, refunds, disputes, and sandbox identity.
        """
        if not _admin_allowed():
            return jsonify({"error": "unauthorized"}), 403
        identity = expected_course_identity()
        if (os.getenv("NIJA_COURSE_SANDBOX_MODE", "").lower() != "true"
                or not identity or identity[3] is not False
                or os.getenv("NIJA_COURSE_DELIVERY_ENABLED", "false").lower() != "false"
                or not store.has_bundle()):
            return jsonify({"error": "isolated_test_reconciliation_not_ready"}), 503

        body = request.get_json(silent=True)
        wanted = body.get("expected_session_ids") if isinstance(body, dict) else None
        if (not isinstance(wanted, list) or len(wanted) != 2
                or len(set(x for x in wanted if isinstance(x, str))) != 2
                or any(not isinstance(x, str) or not x.startswith("cs_test_")
                       or len(x) > 128 for x in wanted)):
            return jsonify({"error": "exactly_two_test_sessions_required"}), 400
        try:
            stripe = _stripe()
            listing = stripe.checkout.Session.list(payment_link=identity[0], limit=100)
            if listing.get("has_more"):
                return jsonify({"error": "test_history_incomplete"}), 409
            ledger = current_app.config["COURSE_LEDGER"]
            missing = []
            for session in listing.get("data", []):
                sid = session.get("id")
                if (session.get("payment_link") != identity[0]
                        or session.get("livemode") is not False
                        or not isinstance(sid, str) or not sid.startswith("cs_test_")
                        or session.get("status") != "complete"
                        or session.get("payment_status") != "paid"):
                    continue
                row = ledger.get(sid)
                if not row or not row["granted"] or row["status"] != "paid":
                    missing.append(sid)
            if len(missing) != 2 or set(missing) != set(wanted):
                return jsonify({"error": "test_order_preview_changed"}), 409
            repaired = 0
            for sid in sorted(missing):
                outcome = reconcile_session(stripe, ledger, sid)
                if not outcome or outcome.get("paid") is not True:
                    return jsonify({"error": "stripe_payment_not_verified",
                                    "reconciled": repaired}), 409
                row = ledger.get(sid)
                if not row or row["status"] != "paid" or not row["granted"]:
                    return jsonify({"error": "test_entitlement_not_persisted",
                                    "reconciled": repaired}), 503
                repaired += 1
            # No call to on_course_payment: no outbox queue, email, or access links.
            return jsonify({"reconciled": repaired, "email_sent": False,
                            "delivery_enabled": False, "test_mode": True})
        except Exception as exc:
            # Keep credentials, buyer addresses and provider failure detail private.
            log.error("Test reconciliation unavailable: %s", type(exc).__name__)
            return jsonify({"error": "test_reconciliation_unavailable"}), 503

    @portal.post("/admin/reconcile")
    def admin_reconcile():
        if not _admin_allowed():
            return jsonify({"error": "unauthorized"}), 403
        sid = (request.get_json(silent=True) or {}).get("session_id", "")
        if not isinstance(sid, str) or not sid.startswith("cs_") or len(sid) > 128:
            return jsonify({"error": "valid_session_id_required"}), 400
        try:
            result = reconcile_session(_stripe(), current_app.config["COURSE_LEDGER"], sid)
        except Exception:
            log.exception("Course order reconciliation failed")
            return jsonify({"error": "provider_reconciliation_failed"}), 503
        if not result or not result["paid"]:
            return jsonify({"verified": False, "access_granted": False}), 409
        on_course_payment(current_app, sid)
        return jsonify({"verified": True, "access_granted": True,
                        "email_delivery_queued": True})

    @portal.after_request
    def secure_headers(resp):
        resp.headers.setdefault("Cache-Control", "private, no-store")
        if (request.endpoint not in {"nija_course_portal.claim_page", "nija_course_portal.claim"}
                or resp.headers.get("Referrer-Policy") != "same-origin"):
            resp.headers["Referrer-Policy"] = "no-referrer"
        resp.headers["X-Content-Type-Options"] = "nosniff"
        resp.headers["X-Frame-Options"] = "DENY"
        return resp

    @portal.get("/readyz")
    def readyz():
        # Catalog configuration is distinct from entitlement and playback.
        # This parses only the bounded pinned manifest; no video bytes or origin requests.
        _, video_catalog = configured_catalog()
        return jsonify({"service": "nija-course", "ready": bool(_email_ready(current_app)),
            "access_ready": bool(_enabled(current_app)),
            "video_catalog_entries": len(video_catalog),
            "assets_present": store.has_bundle(), "email_configured": bool(os.getenv("RESEND_API_KEY")),
            "access_key_configured": bool(_signer()), "checkout_access_enabled": False,
            "simulator_recipient_only":
                os.getenv("NIJA_COURSE_SANDBOX_MODE", "").strip().lower() == "true"}), 200

    app.register_blueprint(portal)
    return store
