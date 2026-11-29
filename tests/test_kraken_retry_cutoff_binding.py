import hashlib
import json
from types import SimpleNamespace

import pytest

from bot.kraken_retry_cutoff_binding import CutoffBindingDenied, bind_reviewed_cutoff
from test_kraken_retry_cutoff import BOUNDARY

TRUST = SimpleNamespace(service_id="srv-d98dsr5aeets73fpbaqg", release_id="1"*40,
                        image_sha256="2"*64, account_iiban_sha256="3"*64, api_key_sha256="4"*64)


def doc(**changes):
    return dict(vars(TRUST), version=1, scope=BOUNDARY.scope, epoch=BOUNDARY.epoch,
                cutoff_ns=BOUNDARY.cutoff_ns, evidence_sha256=BOUNDARY.evidence_sha256,
                source_policy_sha256=BOUNDARY.source_policy_sha256) | changes


def bind(data, *, pin=None):
    raw = data if isinstance(data, bytes) else json.dumps(data).encode()
    return bind_reviewed_cutoff(raw, approved_sha256=pin if pin is not None else hashlib.sha256(raw).hexdigest(),
                                trust=TRUST, now_ns=200)


def test_pinned_document_loads_without_installing_or_authorizing():
    assert bind(doc()) == BOUNDARY


def test_document_change_denied_by_independent_pin():
    raw = json.dumps(doc()).encode()
    with pytest.raises(CutoffBindingDenied, match="digest_mismatch"):
        bind(doc(epoch="changed"), pin=hashlib.sha256(raw).hexdigest())


@pytest.mark.parametrize("changes", [
    {"release_id": "5"*40}, {"image_sha256": "5"*64}, {"account_iiban_sha256": "5"*64},
    {"api_key_sha256": "5"*64}, {"scope": "user:test:kraken"}, {"service_id": "srv-other"},
    {"cutoff_ns": 201}, {"cutoff_ns": True}, {"source_policy_sha256": "invalid"},
    {"epoch": "bad epoch"}, {"version": True}, {"allow_new_orders": True},
])
def test_shape_and_wrong_runtime_binding_fail_even_with_matching_byte_pin(changes):
    with pytest.raises(CutoffBindingDenied):
        bind(doc(**changes))


def test_duplicate_keys_do_not_bypass_binding():
    raw = json.dumps(doc()).encode().replace(b'"version": 1', b'"version": 1, "version": 1')
    with pytest.raises(CutoffBindingDenied, match="document_invalid"):
        bind(raw)


def test_pinned_startup_cutoff_applies_to_atomic_reservation_after_reopen(tmp_path):
    import sqlite3
    from contextlib import closing
    from bot.kraken_submission_journal import KrakenSubmissionJournal, SubmissionDenied, initialize_journal

    bound = bind(doc())
    target = tmp_path / "review.db"
    initialize_journal(target, bound.scope)
    with closing(sqlite3.connect(target)) as db, db:
        db.executescript(
            "CREATE TABLE boundary(scope,epoch,evidence_sha256,cutoff_ns);"
            "CREATE TABLE source(source_id,scope,epoch,coverage_floor);"
            "CREATE TABLE intake(intent_id,source_id,scope,epoch,origin_ns,source_seq);"
        )
        db.execute("INSERT INTO boundary VALUES(?,?,?,?)",
                   (bound.scope, bound.epoch, bound.evidence_sha256, bound.cutoff_ns))
        db.execute("INSERT INTO source VALUES(?,?,?,?)", ("intake-a", bound.scope, bound.epoch, 20))
        db.executemany("INSERT INTO intake VALUES(?,?,?,?,?,?)", [
            ("old-retry", "intake-a", bound.scope, bound.epoch, 99, 21),
            ("fresh", "intake-a", bound.scope, bound.epoch, 101, 22),
        ])
    with pytest.raises(SubmissionDenied, match="at_or_before_cutoff"):
        KrakenSubmissionJournal(target, bound.scope, recovery_boundary=bound).reserve("old-retry")
    assert KrakenSubmissionJournal(target, bound.scope, recovery_boundary=bound).reserve("fresh")
    with pytest.raises(SubmissionDenied, match="already reserved"):
        KrakenSubmissionJournal(target, bound.scope, recovery_boundary=bound).reserve("fresh")
