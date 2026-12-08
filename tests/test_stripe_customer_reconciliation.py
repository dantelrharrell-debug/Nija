"""Subscriptions and attempts are not revenue; incomplete or mixed-mode data fails closed."""
import json

import pytest

import stripe_customer_reconciliation as recon
from scripts import stripe_customer_reconciliation_readonly as cli

SALT = "s" * 32
ACCOUNT = "acct_FIXTURE1"


def price(product, amount, interval="month"):
    return {"product": product, "unit_amount": amount, "recurring": {"interval": interval, "interval_count": 1}}


def fixture(live=True):
    def obj(identity, **fields):
        return {"id": identity, "livemode": live, **fields}

    return {
        "customers": [obj("cus_A", email="a@example.com"), obj("cus_B", email="A@example.com "),
                      obj("cus_C", email="c@example.com"), obj("cus_D")],
        "subscriptions": [
            obj("sub_paid", status="active", customer="cus_A",
                items={"data": [{"price": price("prod_F100", 5000), "quantity": 1}]}),
            obj("sub_trial", status="trialing", customer="cus_B",
                items={"data": [{"price": price("prod_F100", 5000), "quantity": 1}]}),
            obj("sub_unpaid", status="active", customer="cus_C",
                items={"data": [{"price": price("prod_F100", 60000, "year"), "quantity": 1}]}),
            obj("sub_gone", status="canceled", customer="cus_D", items={"data": []}),
        ],
        "invoices": [
            obj("in_paid", status="paid", amount_paid=5000, currency="usd", subscription="sub_paid",
                charge="ch_sub", lines={"data": [{"amount": 5500, "price": {"product": "prod_F100"}},
                                                 {"amount": -500, "price": {"product": "prod_F100"}}]}),
            obj("in_open", status="open", amount_paid=0, currency="usd", subscription="sub_unpaid",
                charge=None, lines={"data": [{"amount": 60000, "price": {"product": "prod_F100"}}]}),
        ],
        "payment_intents": [obj("pi_sub", status="succeeded"), obj("pi_tiq", status="succeeded"),
                            obj("pi_fail", status="requires_payment_method"),
                            obj("pi_orphan", status="succeeded"), obj("pi_course", status="succeeded")],
        "charges": [
            obj("ch_sub", status="succeeded", paid=True, captured=True, amount=5000, amount_captured=5000,
                amount_refunded=0, currency="usd", customer="cus_A", payment_intent="pi_sub"),
            obj("ch_tiq", status="succeeded", paid=True, captured=True, amount=100, amount_captured=100,
                amount_refunded=0, currency="usd", customer="cus_C", payment_intent="pi_tiq"),
            obj("ch_course", status="succeeded", paid=True, captured=True, amount=9900, amount_captured=9900,
                amount_refunded=9900, currency="usd", customer="cus_D", payment_intent="pi_course"),
            obj("ch_fail", status="failed", paid=False, captured=False, amount=5000, amount_captured=0,
                amount_refunded=0, currency="usd", customer="cus_B", payment_intent="pi_fail"),
        ],
        "refunds": [{"id": "re_course", "charge": "ch_course", "amount": 9900}],
        "disputes": [obj("dp_open", status="needs_response", amount=100, charge="ch_tiq")],
    }


def pages(snapshot, page_size=2):
    def get(path, query):
        if path == "/v1/account":
            return {"id": ACCOUNT}
        name = next(n for n, (p, _) in recon.RESOURCES.items() if p == path)
        items = snapshot[name]
        start = 0
        if "starting_after" in query:
            start = [i["id"] for i in items].index(query["starting_after"]) + 1
        chunk = items[start:start + page_size]
        return {"object": "list", "data": chunk, "has_more": start + page_size < len(items)}
    return get


def test_collect_paginates_every_resource_completely():
    snapshot = recon.collect(pages(fixture()), expected_account_id=ACCOUNT, livemode=True)
    assert snapshot["pagination_complete"] is True
    assert [len(snapshot[n]) for n in recon.RESOURCES] == [4, 4, 2, 5, 4, 1, 1]


def test_subscriptions_trials_and_attempts_are_not_collected_revenue():
    snapshot = recon.collect(pages(fixture()), expected_account_id=ACCOUNT, livemode=True)
    report = recon.reconcile(snapshot, salt=SALT, product_names={"prod_F100": "founding_100"})
    collected = report["collected"]
    assert collected["successful_charges"] == 3
    assert collected["gross_minor_units"] == 15000
    assert collected["refunded_minor_units"] == 9900
    assert collected["net_collected_minor_units"] == 5100
    assert report["customers"]["distinct_paying_customers"] == 2
    assert report["customers"]["duplicate_email_groups"] == 1
    assert report["subscriptions_by_status"] == {"active": 2, "canceled": 1, "trialing": 1}
    assert report["contracted_mrr_minor_units"] == 10000
    assert report["invoice_revenue_by_product_minor_units"] == {"founding_100": 5000}
    assert report["non_invoice_collected_minor_units"] == 100
    assert report["disputes"] == {"total": 1, "open": 1}
    assert report["finding_counts"] == {
        "active_subscription_without_paid_invoice": 1,
        "succeeded_payment_intent_without_collected_charge": 1,
    }


def test_guest_checkout_payments_mark_customer_count_incomplete():
    data = fixture()
    data["charges"][1]["customer"] = None
    report = recon.reconcile(recon.collect(pages(data), expected_account_id=ACCOUNT, livemode=True), salt=SALT)
    assert report["customers"]["distinct_paying_customers"] == 1
    assert report["customers"]["guest_paying_charges"] == 1
    assert report["customers"]["distinct_paying_customers_complete"] is False
    assert report["collected"]["successful_charges"] == 3


@pytest.mark.parametrize("resource,field", [("subscriptions", "items"), ("invoices", "lines")])
def test_truncated_embedded_lists_withhold_partial_totals(resource, field):
    data = fixture()
    data[resource][0][field]["has_more"] = True
    report = recon.reconcile(recon.collect(pages(data), expected_account_id=ACCOUNT, livemode=True), salt=SALT)
    assert report["status"] == "unverified_truncated_embedded_lists"
    assert report["contracted_mrr_minor_units"] is None
    assert report["invoice_revenue_by_product_minor_units"] is None


def test_lost_dispute_on_one_time_charge_reduces_one_time_collections():
    data = fixture()
    data["disputes"][0]["status"] = "lost"
    report = recon.reconcile(recon.collect(pages(data), expected_account_id=ACCOUNT, livemode=True), salt=SALT)
    assert report["collected"]["net_collected_minor_units"] == 5000
    assert report["non_invoice_collected_minor_units"] == 0


def test_invoice_line_discounts_reduce_product_revenue():
    data = fixture()
    data["invoices"][0]["lines"]["data"][0]["discount_amounts"] = [{"amount": 1000, "discount": "di_x"}]
    report = recon.reconcile(recon.collect(pages(data), expected_account_id=ACCOUNT, livemode=True),
                             salt=SALT, product_names={"prod_F100": "founding_100"})
    assert report["invoice_revenue_by_product_minor_units"] == {"founding_100": 4000}


def test_report_contains_no_raw_identifiers_or_emails():
    snapshot = recon.collect(pages(fixture()), expected_account_id=ACCOUNT, livemode=True)
    text = json.dumps(recon.reconcile(snapshot, salt=SALT))
    for leaked in ("cus_", "sub_unpaid", "pi_orphan", "example.com", "ch_"):
        assert leaked not in text


@pytest.mark.parametrize("mutate,error", [
    (lambda s: s["charges"][0].update(livemode=False), "charges_mode_mismatch"),
    (lambda s: s["charges"].append(dict(s["charges"][0])), "invalid_or_repeated_charges_object"),
    (lambda s: s["customers"][0].update(id="sub_wrong"), "invalid_or_repeated_customers_object"),
    (lambda s: s["refunds"][0].update(livemode=False), "refunds_mode_mismatch"),
])
def test_mixed_mode_duplicate_or_foreign_objects_fail_closed(mutate, error):
    data = fixture()
    mutate(data)
    with pytest.raises(ValueError, match=error):
        recon.collect(pages(data), expected_account_id=ACCOUNT, livemode=True)


def test_wrong_account_truncated_pages_and_incomplete_snapshot_fail_closed():
    get = pages(fixture())
    with pytest.raises(ValueError, match="account_identity_mismatch"):
        recon.collect(get, expected_account_id="acct_OTHER", livemode=True)
    with pytest.raises(ValueError, match="incomplete_customers_page"):
        recon.collect(lambda p, q: {"id": ACCOUNT} if p == "/v1/account" else
                      {"object": "list", "data": [], "has_more": True},
                      expected_account_id=ACCOUNT, livemode=True)
    with pytest.raises(ValueError, match="snapshot_incomplete"):
        recon.reconcile({**fixture(), "account_id": ACCOUNT, "livemode": True}, salt=SALT)


def test_multiple_currencies_withhold_totals():
    data = fixture()
    data["charges"][1]["currency"] = "eur"
    snapshot = recon.collect(pages(data), expected_account_id=ACCOUNT, livemode=True)
    report = recon.reconcile(snapshot, salt=SALT)
    assert report["status"] == "unverified_multiple_currencies"
    assert report["collected"]["net_collected_minor_units"] is None
    assert report["contracted_mrr_minor_units"] is None
    assert report["invoice_revenue_by_product_minor_units"] is None


@pytest.mark.parametrize("resource", ["subscriptions", "disputes"])
def test_foreign_currency_subscriptions_or_disputes_withhold_totals(resource):
    data = fixture()
    data[resource][0]["currency"] = "eur"
    snapshot = recon.collect(pages(data), expected_account_id=ACCOUNT, livemode=True)
    report = recon.reconcile(snapshot, salt=SALT)
    assert report["status"] == "unverified_multiple_currencies"
    assert report["contracted_mrr_minor_units"] is None
    assert report["collected"]["lost_dispute_minor_units"] is None


def test_cli_requires_restricted_key_for_mode_and_reads_only_allowlisted_paths(monkeypatch, capsys):
    monkeypatch.setenv("NIJA_STRIPE_RECON_SALT", SALT)
    monkeypatch.setenv("NIJA_STRIPE_RECON_READ_KEY", "sk_live_" + "x" * 24)
    assert cli.main(["--account-id", ACCOUNT]) == 2
    monkeypatch.setenv("NIJA_STRIPE_RECON_READ_KEY", "rk_test_" + "x" * 24)
    assert cli.main(["--account-id", ACCOUNT]) == 2
    calls = []

    def fake_request(url, token, body=None, *, provider_headers=None):
        assert provider_headers == {"Stripe-Version": cli.STRIPE_API_VERSION}
        calls.append((url, body))
        path = url.removeprefix("https://api.stripe.com").split("?")[0]
        return pages(fixture(live=False))(path, dict(__import__("urllib.parse").parse.parse_qsl(
            url.split("?")[1])) if "?" in url else {})
    monkeypatch.setattr(cli, "_request", fake_request)
    assert cli.main(["--account-id", ACCOUNT, "--test-mode"]) == 0
    assert all(body is None for _, body in calls)
    assert {u.split("?")[0].removeprefix("https://api.stripe.com") for u, _ in calls} <= cli.ALLOWED_PATHS
    assert json.loads(capsys.readouterr().out)["livemode"] is False
