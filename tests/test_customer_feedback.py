"""Consent, minimization, idempotency and aggregate suppression for customer feedback."""
from concurrent.futures import ThreadPoolExecutor

import pytest

from analytics.customer_feedback import FeedbackRejected, FeedbackStore, MIN_REPORTABLE_RESPONSES

ANSWERS = {"product": "trading_iq", "disappointment_if_unavailable": "very", "satisfaction": "5"}


@pytest.fixture
def store(tmp_path):
    return FeedbackStore(str(tmp_path / "feedback.sqlite3"))


def test_consent_is_required_and_nothing_is_stored_without_it(store):
    with pytest.raises(FeedbackRejected, match="consent_required"):
        store.submit("cus_ABCDEFGH1", ANSWERS, consent=False, is_actual_user=True)
    assert store.summary()["responses"] == 0


@pytest.mark.parametrize("ref", ["qa@example.com", "cus_short", "Jane Doe", "", None])
def test_only_pseudonymous_references_are_accepted(store, ref):
    with pytest.raises(FeedbackRejected, match="invalid_customer_ref"):
        store.submit(ref, ANSWERS, consent=True, is_actual_user=True)


@pytest.mark.parametrize("answers", [
    {"product": "trading_iq"}, {**ANSWERS, "satisfaction": "10"}, {**ANSWERS, "email": "x"},
    {**ANSWERS, "product": 3},
])
def test_answers_are_closed_choice(store, answers):
    with pytest.raises(FeedbackRejected, match="invalid_answers"):
        store.submit("cus_ABCDEFGH1", answers, consent=True, is_actual_user=True)


@pytest.mark.parametrize("comment", ["mail me at qa@example.com", "call +1 (555) 010-0199",
                                     "see https://example.com"])
def test_comments_with_contact_data_are_refused(store, comment):
    with pytest.raises(FeedbackRejected, match="comment_contains_contact_data"):
        store.submit("cus_ABCDEFGH1", ANSWERS, consent=True, is_actual_user=True, comment=comment)


def test_duplicate_submissions_are_idempotent_and_changes_are_refused(store):
    with ThreadPoolExecutor(8) as pool:
        results = list(pool.map(lambda _: store.submit("cus_ABCDEFGH1", ANSWERS, consent=True,
                                                       is_actual_user=True), range(16)))
    assert results.count(True) == 1 and results.count(False) == 15
    with pytest.raises(FeedbackRejected, match="response_already_recorded"):
        store.submit("cus_ABCDEFGH1", {**ANSWERS, "disappointment_if_unavailable": "not"},
                     consent=True, is_actual_user=True)
    assert store.summary()["responses"] == 1


def test_small_samples_are_suppressed_and_withdrawal_deletes(store):
    for i in range(MIN_REPORTABLE_RESPONSES - 1):
        store.submit(f"cus_CUSTOMER{i:03d}", ANSWERS, consent=True, is_actual_user=True)
    summary = store.summary()
    assert summary["status"] == "insufficient_sample"
    assert summary["very_disappointed_share"] is None and summary["distributions"] is None
    assert store.withdraw("cus_CUSTOMER000") == 1
    assert store.summary()["responses"] == MIN_REPORTABLE_RESPONSES - 2


def test_very_disappointed_share_counts_actual_current_users_only(store):
    answers = ["very", "very", "somewhat", "not", "very", "very", "no_longer_use"]
    for i, value in enumerate(answers):
        store.submit(f"lead_{i:08d}", {**ANSWERS, "disappointment_if_unavailable": value},
                     consent=True, is_actual_user=True)
    store.submit("lead_PROSPECT1", ANSWERS, consent=True, is_actual_user=False)
    summary = store.summary()
    assert summary["actual_user_responses"] == 7
    assert summary["pmf_eligible_responses"] == 6
    assert summary["very_disappointed"] == 4
    assert summary["very_disappointed_share"] == round(4 / 6, 4)
    assert summary["distributions"]["product"] == {"trading_iq": 8}
