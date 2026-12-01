"""Offline review prototype: check retry provenance, never authorize orders."""
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path
import hashlib
import json
import re
import sqlite3

MAX_SEQ = (1 << 63) - 1
MAX_PRODUCERS = 128


@dataclass(frozen=True)
class Boundary:
    scope: str
    epoch: str
    evidence_sha256: str
    cutoff_ns: int
    source_policy_sha256: str


@dataclass(frozen=True)
class Review:
    eligible_for_further_review: bool
    reason: str
    authorizes_orders: bool = False


def _token(value: object) -> bool:
    return isinstance(value, str) and bool(re.fullmatch(r"[A-Za-z0-9:_-]{1,128}", value))


def _sequence(value: object) -> bool:
    return type(value) is int and 0 < value <= MAX_SEQ


def producer_policy_sha256(rows: list[tuple]) -> str:
    """Digest the full approved producer identities and watermarks, order-independent."""
    if not 1 <= len(rows) <= MAX_PRODUCERS:
        raise ValueError("source policy size")
    producer_ids = set()
    for producer, scope, epoch, floor in rows:
        if not all(_token(x) for x in (producer, scope, epoch)) or not _sequence(floor):
            raise ValueError("invalid source policy")
        if producer in producer_ids:
            raise ValueError("duplicate producer")
        producer_ids.add(producer)
    canonical = json.dumps(sorted(rows), separators=(",", ":"), ensure_ascii=True).encode("ascii")
    return hashlib.sha256(b"nija:kraken:cutoff:producer-policy:v1\x00" + canonical).hexdigest()


def check_retry(path: Path, expected: Boundary, intent_id: str) -> Review:
    """Compare against trusted intake records; no input for caller-supplied age or generation.

    The caller must independently authenticate the expected boundary and the
    private database. This is not a replacement for the order journal, signing,
    broker reconciliation, atomic dispatch checks, or any other production gate.
    """
    try:
        if path.is_symlink() or not path.is_file():
            return Review(False, "store_unavailable")
        with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=1)) as db:
            db.execute("PRAGMA trusted_schema=OFF")
            db.execute("PRAGMA query_only=ON")
            db.execute("BEGIN")
            return check_in_transaction(db, expected, intent_id)
    except (OSError, sqlite3.Error, RuntimeError, ValueError):
        return Review(False, "store_unavailable")


def check_in_transaction(db: sqlite3.Connection, expected: Boundary, intent_id: str) -> Review:
    """Read the persisted cutoff within the caller-owned SQLite transaction."""
    if not db.in_transaction:
        return Review(False, "transaction_required")
    if (
        expected.scope != "platform:kraken"
        or not _token(expected.epoch)
        or not _sequence(expected.cutoff_ns)
        or not isinstance(expected.evidence_sha256, str)
        or not re.fullmatch(r"[a-f0-9]{64}", expected.evidence_sha256)
        or not isinstance(expected.source_policy_sha256, str)
        or not re.fullmatch(r"[a-f0-9]{64}", expected.source_policy_sha256)
        or not _token(intent_id)
    ):
        return Review(False, "invalid_input")
    rows = db.execute(
        "SELECT scope, epoch, evidence_sha256, cutoff_ns FROM boundary LIMIT 2"
    ).fetchall()
    if rows != [(expected.scope, expected.epoch, expected.evidence_sha256, expected.cutoff_ns)]:
        return Review(False, "boundary_mismatch")
    policy = db.execute(
        "SELECT source_id, scope, epoch, coverage_floor FROM source LIMIT ?",
        (MAX_PRODUCERS + 1,),
    ).fetchall()
    if any(scope != expected.scope or epoch != expected.epoch for _, scope, epoch, _ in policy):
        return Review(False, "source_policy_mismatch")
    try:
        actual = producer_policy_sha256(policy)
    except ValueError:
        return Review(False, "source_policy_invalid")
    if actual != expected.source_policy_sha256:
        return Review(False, "source_policy_mismatch")
    records = db.execute(
        """SELECT i.scope, i.epoch, i.origin_ns, i.source_seq, s.coverage_floor,
                  s.scope, s.epoch
           FROM intake AS i JOIN source AS s ON s.source_id = i.source_id
           WHERE i.intent_id = ? LIMIT 2""",
        (intent_id,),
    ).fetchall()
    if len(records) != 1:
        return Review(False, "intake_missing_or_ambiguous")
    scope, epoch, origin_ns, source_seq, floor, source_scope, source_epoch = records[0]
    if (scope, epoch, source_scope, source_epoch) != (
        expected.scope, expected.epoch, expected.scope, expected.epoch
    ):
        return Review(False, "intake_scope_or_epoch_mismatch")
    if not all(_sequence(value) for value in (origin_ns, source_seq, floor)):
        return Review(False, "intake_invalid")
    if origin_ns <= expected.cutoff_ns or source_seq <= floor:
        return Review(False, "at_or_before_cutoff")
    return Review(True, "requires_existing_dispatch_gates")
