"""Consent-based customer feedback storage and aggregate Product-Market Fit measures.

Collection only: nothing here sends surveys, emails or messages. Responses carry a
pseudonymous customer reference (never an email, name or phone), closed-choice
answers and an optional bounded comment from which contact details are refused.
Aggregates are suppressed below a minimum sample so individuals cannot be singled out.
"""
from __future__ import annotations

import json
import re
import sqlite3
import time
from contextlib import closing
from typing import Mapping, Optional

SURVEY_VERSION = "pmf-v1"
MIN_REPORTABLE_RESPONSES = 5
CHOICES = {
    "primary_goal": {"learn_basics", "build_confidence", "trade_consistently", "manage_risk", "other"},
    "trading_experience": {"none", "under_1_year", "1_to_3_years", "over_3_years"},
    "product": {"assessment", "starter_kit", "trading_iq", "trading_foundations", "paper_trading",
                "founding_100"},
    "satisfaction": {"1", "2", "3", "4", "5"},
    "educational_usefulness": {"1", "2", "3", "4", "5"},
    "purchase_reason": {"education", "price", "trust", "recommendation", "curiosity", "not_purchased"},
    "checkout_abandon_reason": {"price", "trust", "timing", "payment_problem", "unclear_value",
                                "not_applicable"},
    "cancel_reason": {"price", "not_using", "missing_features", "results", "support", "not_applicable"},
    "continued_use_likelihood": {"1", "2", "3", "4", "5"},
    "disappointment_if_unavailable": {"very", "somewhat", "not", "no_longer_use"},
}
REQUIRED = {"product", "disappointment_if_unavailable"}
CUSTOMER_REF = re.compile(r"(?:cus|lead|usr)_[A-Za-z0-9]{8,64}")
CONTACT_DATA = re.compile(r"[^\s@]+@[^\s@]+\.[^\s@]+|\+?\d[\d\s().-]{7,}\d|https?://", re.I)
MAX_COMMENT = 500


class FeedbackRejected(ValueError):
    """The response is not stored; the reason is a fixed, non-identifying code."""


def _connect(path: str) -> sqlite3.Connection:
    conn = sqlite3.connect(path, timeout=10, isolation_level=None)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


class FeedbackStore:
    """Durable responses keyed by (customer_ref, survey_version); one answer set per customer."""

    def __init__(self, path: str) -> None:
        self.path = path
        with closing(_connect(path)) as conn:
            conn.execute("""CREATE TABLE IF NOT EXISTS customer_feedback (
                customer_ref TEXT NOT NULL, survey_version TEXT NOT NULL,
                consent_recorded_at REAL NOT NULL, submitted_at REAL NOT NULL,
                is_actual_user INTEGER NOT NULL, answers_json TEXT NOT NULL, comment TEXT,
                PRIMARY KEY (customer_ref, survey_version))""")

    def submit(self, customer_ref: str, answers: Mapping[str, str], *, consent: bool,
               is_actual_user: bool, comment: Optional[str] = None,
               survey_version: str = SURVEY_VERSION) -> bool:
        """Store one consented response; return False for an identical resubmission."""
        if consent is not True:
            raise FeedbackRejected("consent_required")
        if not isinstance(customer_ref, str) or not CUSTOMER_REF.fullmatch(customer_ref):
            raise FeedbackRejected("invalid_customer_ref")
        if type(is_actual_user) is not bool or survey_version != SURVEY_VERSION:
            raise FeedbackRejected("invalid_survey")
        if not isinstance(answers, Mapping) or set(answers) - set(CHOICES) or REQUIRED - set(answers):
            raise FeedbackRejected("invalid_answers")
        if any(not isinstance(v, str) or v not in CHOICES[k] for k, v in answers.items()):
            raise FeedbackRejected("invalid_answers")
        if comment is not None:
            if not isinstance(comment, str) or len(comment) > MAX_COMMENT:
                raise FeedbackRejected("invalid_comment")
            comment = " ".join(comment.split()) or None
            if comment and CONTACT_DATA.search(comment):
                raise FeedbackRejected("comment_contains_contact_data")
        body = json.dumps(dict(sorted(answers.items())), separators=(",", ":"))
        now = time.time()
        with closing(_connect(self.path)) as conn:
            conn.execute("BEGIN IMMEDIATE")
            try:
                prior = conn.execute(
                    "SELECT answers_json, comment, is_actual_user FROM customer_feedback "
                    "WHERE customer_ref=? AND survey_version=?", (customer_ref, survey_version)).fetchone()
                if prior is not None:
                    if (prior["answers_json"], prior["comment"], bool(prior["is_actual_user"])) != (
                            body, comment, is_actual_user):
                        raise FeedbackRejected("response_already_recorded")
                    conn.execute("ROLLBACK")
                    return False
                conn.execute(
                    "INSERT INTO customer_feedback VALUES (?, ?, ?, ?, ?, ?, ?)",
                    (customer_ref, survey_version, now, now, int(is_actual_user), body, comment))
                conn.execute("COMMIT")
                return True
            except BaseException:
                if conn.in_transaction:
                    conn.execute("ROLLBACK")
                raise

    def withdraw(self, customer_ref: str) -> int:
        """Delete every response for a customer who withdraws consent."""
        with closing(_connect(self.path)) as conn:
            return conn.execute("DELETE FROM customer_feedback WHERE customer_ref=?", (customer_ref,)).rowcount

    def summary(self, survey_version: str = SURVEY_VERSION) -> dict:
        """Aggregate counts only. The very-disappointed share uses actual users only."""
        with closing(_connect(self.path)) as conn:
            rows = conn.execute("SELECT answers_json, is_actual_user FROM customer_feedback "
                                "WHERE survey_version=?", (survey_version,)).fetchall()
        responses = len(rows)
        actual = [json.loads(r["answers_json"]) for r in rows if r["is_actual_user"]]
        eligible = [a for a in actual if a["disappointment_if_unavailable"] != "no_longer_use"]
        reportable = len(eligible) >= MIN_REPORTABLE_RESPONSES
        very = sum(a["disappointment_if_unavailable"] == "very" for a in eligible)
        distributions = {}
        if responses >= MIN_REPORTABLE_RESPONSES:
            every = [json.loads(r["answers_json"]) for r in rows]
            for key in CHOICES:
                counts = {}
                for answer in every:
                    if key in answer:
                        counts[answer[key]] = counts.get(answer[key], 0) + 1
                distributions[key] = dict(sorted(counts.items()))
        return {
            "survey_version": survey_version,
            "responses": responses,
            "actual_user_responses": len(actual),
            "pmf_eligible_responses": len(eligible),
            "very_disappointed": very if reportable else None,
            "very_disappointed_share": round(very / len(eligible), 4) if reportable else None,
            "status": "reportable" if reportable else "insufficient_sample",
            "distributions": distributions or None,
        }
