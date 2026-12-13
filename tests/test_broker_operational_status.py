"""Fail-closed tests for the read-only brokerage dashboard states."""
import dataclasses
import json
import unittest

from bot.broker_operational_status import (
    BROKERS, REQUIREMENTS, BrokerEvidence, EvidenceClass, GlobalControls, OperationalState as S,
    OwnerAuthorization, classify, dashboard_snapshot,
)

RELEASE = "a" * 40
PROD = {r: EvidenceClass.AUTHENTIC_PRODUCTION for r in REQUIREMENTS}


def auth(broker="kraken", release=RELEASE, **kw):
    base = dict(broker=broker, release_commit=release, approved_by="dante", approved_at="2026-12-13T00:00:00Z",
                risk_configuration_sha256="b" * 64)
    base.update(kw)
    return OwnerAuthorization(**base)


def live(broker="kraken", **kw):
    base = dict(broker=broker, enabled=True, connected=True, mode="live", verified=PROD,
                authorization=auth(broker), live_orders_observed=True)
    base.update(kw)
    return BrokerEvidence(**base)


OPEN = GlobalControls(release_commit=RELEASE, risk_configuration_sha256="b" * 64, allow_new_orders=True,
                      recovery_mode=None)


class BrokerOperationalStatusTests(unittest.TestCase):
    def test_all_nine_states_reachable(self):
        seen = {
            classify(BrokerEvidence("interactive_brokers", enabled=True), OPEN).state,
            classify(live(connected=False), OPEN).state,
            classify(live(recovery_active=True), OPEN).state,
            classify(live(mode="isolated_test"), OPEN).state,
            classify(live(mode="paper"), OPEN).state,
            classify(live(verified={}), OPEN).state,
            classify(live(authorization=None), OPEN).state,
            classify(live(), OPEN).state,
            classify(live(emergency_stop=True), OPEN).state,
        }
        self.assertEqual(seen, set(S))

    def test_only_full_chain_reports_live_and_never_grants_authority(self):
        status = classify(live(), OPEN)
        self.assertIs(status.state, S.LIVE_TRADING_ACTIVE)
        self.assertFalse(status.grants_authority)

    def test_current_production_controls_never_show_live(self):
        current = GlobalControls(release_commit=RELEASE)
        for name in BROKERS:
            self.assertNotEqual(classify(live(name, authorization=auth(name)), current).state, S.LIVE_TRADING_ACTIVE)
        self.assertIs(classify(live(), current).state, S.READ_ONLY_RECOVERY)

    def test_allow_new_orders_false_blocks_live(self):
        controls = dataclasses.replace(OPEN, allow_new_orders=False)
        status = classify(live(), controls)
        self.assertIs(status.state, S.READY_FOR_OWNER_APPROVAL)
        self.assertIn("allow_new_orders_false", status.reasons)

    def test_truthy_non_bool_values_fail_closed(self):
        self.assertIs(classify(live(), dataclasses.replace(OPEN, allow_new_orders="true")).state,
                      S.READY_FOR_OWNER_APPROVAL)
        self.assertIs(classify(live(enabled=1), OPEN).state, S.DISABLED)
        self.assertIs(classify(live(connected="yes"), OPEN).state, S.DISCONNECTED)
        self.assertIs(classify(live(emergency_stop=None), OPEN).state, S.EMERGENCY_STOP)
        self.assertIs(classify(live(live_orders_observed=1), OPEN).state, S.READY_FOR_OWNER_APPROVAL)

    def test_emergency_stop_overrides_everything_but_disabled(self):
        stopped = dataclasses.replace(OPEN, global_emergency_stop=True)
        for name in BROKERS:
            expected = S.DISABLED if name == "interactive_brokers" else S.EMERGENCY_STOP
            self.assertIs(classify(live(name, authorization=auth(name)), stopped).state, expected)

    def test_interactive_brokers_always_disabled(self):
        self.assertIs(classify(live("interactive_brokers", authorization=auth("interactive_brokers")), OPEN).state,
                      S.DISABLED)

    def test_non_production_evidence_does_not_qualify(self):
        for cls in (EvidenceClass.SIMULATED, EvidenceClass.ISOLATED, EvidenceClass.AUTHENTIC_BROKERAGE):
            verified = dict(PROD, emergency_stop=cls)
            status = classify(live(verified=verified), OPEN)
            self.assertIs(status.state, S.QUALIFICATION_PENDING)
            self.assertEqual(status.pending_requirements, ("emergency_stop",))

    def test_string_evidence_class_does_not_qualify(self):
        status = classify(live(verified={r: "authentic_production" for r in REQUIREMENTS}), OPEN)
        self.assertIs(status.state, S.QUALIFICATION_PENDING)

    def test_authorization_bound_to_exact_release_and_broker(self):
        for bad in (auth(release="c" * 40), auth(broker="coinbase"), auth(approved_by=" "), auth(approved_at=""),
                    auth(risk_configuration_sha256="short")):
            self.assertIs(classify(live(authorization=bad), OPEN).state, S.READY_FOR_OWNER_APPROVAL)
        self.assertIs(classify(live(), dataclasses.replace(OPEN, release_commit="")).state,
                      S.READY_FOR_OWNER_APPROVAL)

    def test_authorization_bound_to_current_risk_configuration(self):
        for current in ("c" * 64, "", "B" * 64, "z" * 64):
            status = classify(live(), dataclasses.replace(OPEN, risk_configuration_sha256=current))
            self.assertIs(status.state, S.READY_FOR_OWNER_APPROVAL)
        non_hex = "z" * 64
        controls = dataclasses.replace(OPEN, risk_configuration_sha256=non_hex)
        self.assertIs(classify(live(authorization=auth(risk_configuration_sha256=non_hex)), controls).state,
                      S.READY_FOR_OWNER_APPROVAL)

    def test_live_requires_observed_live_order_path(self):
        status = classify(live(live_orders_observed=False), OPEN)
        self.assertIs(status.state, S.READY_FOR_OWNER_APPROVAL)
        self.assertIn("live_order_path_not_observed", status.reasons)

    def test_unknown_mode_and_broker(self):
        self.assertIs(classify(live(mode="LIVE"), OPEN).state, S.QUALIFICATION_PENDING)
        with self.assertRaises(ValueError):
            classify(BrokerEvidence("robinhood"), OPEN)

    def test_snapshot_isolates_lanes_and_is_json_safe(self):
        malformed = BrokerEvidence("coinbase", enabled=True, connected=True, mode="live", verified=None)
        snap = dashboard_snapshot([live(), malformed, BrokerEvidence("robinhood"), live()], OPEN)
        json.dumps(snap)
        self.assertEqual(list(snap["lanes"]), list(BROKERS))
        self.assertEqual(snap["lanes"]["coinbase"]["state"], "QUALIFICATION_PENDING")
        self.assertEqual(snap["lanes"]["coinbase"]["reasons"], ["evidence_invalid"])
        self.assertEqual(snap["lanes"]["kraken"]["state"], "LIVE_TRADING_ACTIVE")
        self.assertEqual(snap["rejected_evidence"], ["kraken", "robinhood"])
        self.assertFalse(snap["grants_authority"])
        self.assertTrue(all(lane["grants_authority"] is False for lane in snap["lanes"].values()))

    def test_snapshot_without_evidence_is_all_disabled(self):
        snap = dashboard_snapshot([], GlobalControls(release_commit=RELEASE))
        self.assertEqual({lane["state"] for lane in snap["lanes"].values()}, {"DISABLED"})
        self.assertFalse(snap["allow_new_orders"])
        self.assertEqual(snap["recovery_mode"], "READ_ONLY_RECOVERY")


if __name__ == "__main__":
    unittest.main()
