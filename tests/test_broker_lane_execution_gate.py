"""Adversarial tests for the per-brokerage execution authorization gate."""
import base64
import copy
import hashlib
import json
import os
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat

from bot import broker_lane_execution_gate as gate
from bot.broker_operational_status import BROKERS, REQUIREMENTS

RELEASE = "1" * 40
NOW = 2_000_000_000.0


def lane_entry(**overrides):
    entry = {
        "enabled": True, "connected": True, "mode": "live", "recovery_active": False, "emergency_stop": False,
        "verified": {r: "authentic_production" for r in REQUIREMENTS},
        "approved_by": "dante", "approved_at": "2033-05-18T03:33:20Z",
    }
    entry.update(overrides)
    return entry


class LaneGateTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.key = Ed25519PrivateKey.generate()
        public = self.key.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw)
        self.risk_path = os.path.join(self.tmp.name, "risk.json")
        with open(self.risk_path, "w") as handle:
            handle.write('{"max_order_usd": "25"}')
        self.risk = hashlib.sha256(open(self.risk_path, "rb").read()).hexdigest()
        self.doc_path = os.path.join(self.tmp.name, "lanes.json")
        self.env = {
            gate.AUTHORIZATION_PATH_ENV: self.doc_path,
            gate.PUBLIC_KEY_ENV: base64.b64encode(public).decode(),
            gate.RISK_CONFIGURATION_PATH_ENV: self.risk_path,
            "NIJA_RELEASE_COMMIT": RELEASE,
        }
        patcher = patch.dict(os.environ, self.env, clear=False)
        patcher.start()
        self.addCleanup(patcher.stop)
        os.environ.pop("RENDER_GIT_COMMIT", None)
        self.payload = {
            "schema": gate.SCHEMA, "release_commit": RELEASE, "risk_configuration_sha256": self.risk,
            "allow_new_orders": True, "recovery_mode": None, "global_emergency_stop": False,
            "issued_at_epoch": NOW - 60, "expires_at_epoch": NOW + 3600, "lanes": {"kraken": lane_entry()},
        }
        self.write(self.payload)

    def write(self, payload, *, key=None, raw=None):
        body = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()
        signature = base64.b64encode((key or self.key).sign(body)).decode()
        with open(self.doc_path, "w") as handle:
            handle.write(raw if raw is not None else json.dumps({"payload": payload, "signature": signature}))

    def decide(self, lane="kraken"):
        return gate.lane_execution_decision(lane, now=NOW)

    def mutate(self, **changes):
        payload = copy.deepcopy(self.payload)
        payload.update(changes)
        self.write(payload)

    def test_fully_authorized_lane_allowed(self):
        self.assertEqual(self.decide(), gate.LaneDecision(True, "kraken", "lane_authorized"))

    def test_authorizing_one_lane_never_enables_another(self):
        for lane in BROKERS:
            if lane != "kraken":
                self.assertFalse(self.decide(lane).allowed, lane)

    def test_lane_entry_cannot_be_reused_under_another_lane(self):
        self.mutate(lanes={"kraken": lane_entry(), "coinbase": {"alias_of": "kraken"}})
        self.assertFalse(self.decide("coinbase").allowed)
        self.assertTrue(self.decide("kraken").allowed)

    def test_interactive_brokers_disabled_even_when_signed(self):
        self.mutate(lanes={"interactive_brokers": lane_entry()})
        self.assertEqual(self.decide("interactive_brokers").reason, "owner_policy_disabled")
        self.assertEqual(self.decide("IBKR").reason, "owner_policy_disabled")

    def test_aliases_and_unknown_lanes(self):
        self.mutate(lanes={"alpaca": lane_entry()})
        self.assertTrue(self.decide("alpaca_equity").allowed)
        self.assertTrue(self.decide("ALPACA").allowed)
        for name in ("robinhood", "", None, 7, "kraken_futures"):
            self.assertEqual(self.decide(name).reason, "unsupported_lane")

    def test_account_wide_controls_fail_closed(self):
        for changes, reason in (
            ({"allow_new_orders": False}, "lane_state:READY_FOR_OWNER_APPROVAL"),
            ({"allow_new_orders": "true"}, "lane_state:READY_FOR_OWNER_APPROVAL"),
            ({"recovery_mode": "READ_ONLY_RECOVERY"}, "lane_state:READ_ONLY_RECOVERY"),
            ({"global_emergency_stop": True}, "lane_state:EMERGENCY_STOP"),
        ):
            self.mutate(**changes)
            self.assertEqual(self.decide().reason, reason, changes)

    def test_lane_controls_fail_closed(self):
        verified = {r: "authentic_production" for r in REQUIREMENTS}
        for entry, reason in (
            (lane_entry(emergency_stop=True), "lane_state:EMERGENCY_STOP"),
            (lane_entry(recovery_active=True), "lane_state:READ_ONLY_RECOVERY"),
            (lane_entry(connected=False), "lane_state:DISCONNECTED"),
            (lane_entry(enabled=False), "lane_state:DISABLED"),
            (lane_entry(mode="paper"), "lane_state:PAPER_TRADING"),
            (lane_entry(verified=dict(verified, orders="authentic_brokerage")), "lane_state:QUALIFICATION_PENDING"),
            (lane_entry(verified={}), "lane_state:QUALIFICATION_PENDING"),
            (lane_entry(verified=dict(verified, orders="trusted")), "lane_evidence_class_invalid"),
            (lane_entry(approved_by=" "), "lane_state:READY_FOR_OWNER_APPROVAL"),
        ):
            self.mutate(lanes={"kraken": entry})
            self.assertEqual(self.decide().reason, reason, entry)

    def test_signature_required_and_bound_to_payload(self):
        self.write(self.payload, key=Ed25519PrivateKey.generate())
        self.assertEqual(self.decide().reason, "signature_invalid")
        good = json.loads(open(self.doc_path).read())
        self.write(self.payload)
        envelope = json.loads(open(self.doc_path).read())
        envelope["payload"]["lanes"]["coinbase"] = lane_entry()
        self.write(None, raw=json.dumps(envelope))
        self.assertEqual(self.decide().reason, "signature_invalid")
        self.write(None, raw=json.dumps({"payload": self.payload}))
        self.assertEqual(self.decide().reason, "signed_envelope_required")
        self.assertTrue(good)

    def test_release_and_risk_configuration_binding(self):
        with patch.dict(os.environ, {"NIJA_RELEASE_COMMIT": "2" * 40}):
            self.assertEqual(self.decide().reason, "release_commit_mismatch")
        with patch.dict(os.environ, {"NIJA_RELEASE_COMMIT": ""}):
            self.assertEqual(self.decide().reason, "release_commit_mismatch")
        with open(self.risk_path, "a") as handle:
            handle.write(" ")
        self.assertEqual(self.decide().reason, "risk_configuration_mismatch")

    def test_authorization_window(self):
        self.assertEqual(gate.lane_execution_decision("kraken", now=NOW + 3600).reason, "authorization_not_current")
        self.assertEqual(gate.lane_execution_decision("kraken", now=NOW - 61).reason, "authorization_not_current")

    def test_missing_or_corrupt_configuration_denies(self):
        for name in (gate.AUTHORIZATION_PATH_ENV, gate.PUBLIC_KEY_ENV, gate.RISK_CONFIGURATION_PATH_ENV):
            with patch.dict(os.environ, {name: ""}):
                self.assertFalse(self.decide().allowed, name)
        with patch.dict(os.environ, {gate.PUBLIC_KEY_ENV: "not base64!"}):
            self.assertEqual(self.decide().reason, "owner_public_key_invalid")
        for raw in ("", "{", "[]", "\xff", "x" * (gate.MAX_DOCUMENT_BYTES + 1)):
            self.write(None, raw=raw)
            self.assertFalse(self.decide().allowed, raw[:5])
        os.remove(self.doc_path)
        self.assertEqual(self.decide().reason, "authorization_document_unreadable")

    def test_schema_extra_or_missing_fields_deny(self):
        payload = dict(self.payload, extra=True)
        self.write(payload)
        self.assertEqual(self.decide().reason, "authorization_schema_invalid")
        entry = lane_entry()
        entry["leverage"] = True
        self.mutate(lanes={"kraken": entry})
        self.assertEqual(self.decide().reason, "lane_schema_invalid")

    def test_restart_is_stateless(self):
        self.assertTrue(self.decide().allowed)
        self.mutate(global_emergency_stop=True)
        self.assertFalse(self.decide().allowed)
        self.write(self.payload)
        self.assertTrue(self.decide().allowed)


class ChokepointWiringTests(unittest.TestCase):
    ALLOWED = SimpleNamespace(allowed=True, reason="ok")
    DENIED_LANE = gate.LaneDecision(False, "kraken", "authorization_document_not_configured")

    def test_broker_manager_blocks_before_canonical_gate_and_startup_probe(self):
        from bot import broker_manager
        with patch.object(broker_manager, "lane_execution_decision", return_value=self.DENIED_LANE), \
             patch.object(broker_manager, "can_execute", return_value=self.ALLOWED) as canonical, \
             patch.object(broker_manager, "can_execute_startup_probe", return_value=(True, "probe")):
            with self.assertRaises(broker_manager.ExecutionBlocked):
                broker_manager._reject_if_unauthorized_order_submit("kraken", "BTC-USD", "buy", 1.0)
        canonical.assert_not_called()

    def test_broker_integration_blocks_before_canonical_gate(self):
        from bot import broker_integration
        with patch.object(broker_integration, "lane_execution_decision", return_value=self.DENIED_LANE), \
             patch.object(broker_integration, "can_execute", return_value=self.ALLOWED) as canonical, \
             patch.object(broker_integration, "can_execute_startup_probe", return_value=(True, "probe")):
            with self.assertRaises(broker_integration.ExecutionBlocked):
                broker_integration._reject_if_unauthorized_order_submit("kraken", "BTC-USD", "buy", 1.0)
        canonical.assert_not_called()

    def test_live_adapters_block_without_recording_rejection(self):
        from bot import live_broker_adapters
        with patch.object(live_broker_adapters, "lane_execution_decision", return_value=self.DENIED_LANE), \
             patch.object(live_broker_adapters, "can_execute", return_value=self.ALLOWED) as canonical, \
             patch.object(live_broker_adapters, "get_exchange_kill_switch_protector") as protector:
            result = live_broker_adapters._authority_blocked("tradier_options", "SPY", "BUY", 1.0)
        self.assertEqual(result["status"], "ERROR")
        canonical.assert_not_called()
        protector.assert_not_called()

    def test_lane_allowed_still_requires_canonical_gate(self):
        from bot import broker_manager
        allowed_lane = gate.LaneDecision(True, "kraken", "lane_authorized")
        denied = SimpleNamespace(allowed=False, reason="allow_new_orders_false")
        with patch.object(broker_manager, "lane_execution_decision", return_value=allowed_lane), \
             patch.object(broker_manager, "can_execute", return_value=denied), \
             patch.object(broker_manager, "can_execute_startup_probe", return_value=(False, "none")), \
             patch.object(broker_manager, "emit_pretrade_execution_validator_trace"):
            with self.assertRaises(broker_manager.ExecutionBlocked):
                broker_manager._reject_if_unauthorized_order_submit("kraken", "BTC-USD", "buy", 1.0)

    def test_unconfigured_environment_blocks_every_lane_at_real_chokepoint(self):
        from bot import broker_manager
        with patch.dict(os.environ, {gate.AUTHORIZATION_PATH_ENV: ""}), \
             patch.object(broker_manager, "can_execute", return_value=self.ALLOWED):
            for lane in BROKERS:
                with self.assertRaises(broker_manager.ExecutionBlocked):
                    broker_manager._reject_if_unauthorized_order_submit(lane, "X", "sell", 1.0)

    def test_profile_env_flags_cannot_bypass_lane_gate(self):
        import importlib
        from bot import broker_profiles
        with patch.dict(os.environ, {"NIJA_ALPACA_EXECUTION_ENABLED": "true", "NIJA_BINANCE_EXECUTION_ENABLED": "1",
                                     gate.AUTHORIZATION_PATH_ENV: ""}):
            profiles = importlib.reload(broker_profiles)
            self.assertEqual(profiles.BROKER_PROFILES["alpaca"]["execution_mode"], "active")
            for lane in ("alpaca", "binance"):
                self.assertFalse(gate.lane_execution_decision(lane).allowed)
        profiles = importlib.reload(broker_profiles)
        self.assertEqual(profiles.BROKER_PROFILES["alpaca"]["execution_mode"], "passive")
        self.assertEqual(profiles.BROKER_PROFILES["binance"]["execution_mode"], "passive")


class TransportGateTests(unittest.TestCase):
    """Lower-level submit paths that bypass the per-method chokepoints."""

    def setUp(self):
        patcher = patch.dict(os.environ, {gate.AUTHORIZATION_PATH_ENV: ""})
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_kraken_transport_gates_order_mutations_only(self):
        for method in sorted(gate.KRAKEN_ORDER_METHODS):
            with self.assertRaises(gate.LaneExecutionBlocked):
                gate.enforce_kraken_transport(method, {"pair": "XBTUSD"}, "test")
        for params in ({"validate": "true"}, {"validate": 1}, None):
            with self.assertRaises(gate.LaneExecutionBlocked):
                gate.enforce_kraken_transport("AddOrder", params, "test")
        gate.enforce_kraken_transport("AddOrder", {"validate": True}, "test")
        for method in ("Balance", "BalanceEx", "OpenOrders", "QueryOrders", "CancelOrder", "CancelAll"):
            gate.enforce_kraken_transport(method, {}, "test")

    def test_lane_block_is_an_execution_authority_denial(self):
        from bot.execution_authority_context import ExecutionBlocked
        self.assertTrue(issubclass(gate.LaneExecutionBlocked, ExecutionBlocked))

    def test_kraken_broker_private_call_blocks_addorder_before_api(self):
        from bot import broker_manager
        broker = broker_manager.KrakenBroker.__new__(broker_manager.KrakenBroker)
        broker._hard_stopped = False
        broker.api = None
        with self.assertRaises(gate.LaneExecutionBlocked):
            broker._kraken_private_call("AddOrder", {"pair": "XBTUSD", "type": "buy"})

    def test_broker_integration_kraken_api_call_blocks_addorder(self):
        from bot import broker_integration
        adapter = broker_integration.KrakenBrokerAdapter(api_key="k", api_secret="s")
        with self.assertRaises(gate.LaneExecutionBlocked):
            adapter._kraken_api_call("AddOrder", {"pair": "XBTUSD"})

    def test_okx_rest_client_place_order_blocked(self):
        from bot import broker_manager
        client = broker_manager._OKXRestClient.__new__(broker_manager._OKXRestClient)
        with patch.object(broker_manager._OKXRestClient, "_request") as request:
            with self.assertRaises(gate.LaneExecutionBlocked):
                client.place_order(instId="BTC-USDT", side="buy", sz="1")
        request.assert_not_called()

    def test_multi_asset_coinbase_adapter_blocked(self):
        from bot import multi_asset_executor
        client = SimpleNamespace(market_order_buy=lambda *a, **k: self.fail("submitted"))
        adapter = multi_asset_executor.CoinbaseBrokerAdapter(client=client)
        with patch.object(multi_asset_executor, "assert_distributed_writer_authority", return_value=None), \
             patch.object(multi_asset_executor, "has_execution_authority", return_value=True):
            result = adapter.place_order("BTC-USD", "BUY", 1.0)
        self.assertEqual(result["status"], "ERROR")
        self.assertIn("LANE_EXECUTION_NOT_AUTHORIZED", result["error"])


    def test_kraken_private_call_rechecks_lane_immediately_before_submit(self):
        import inspect
        from bot import broker_manager
        source = inspect.getsource(broker_manager.KrakenBroker._kraken_private_call)
        recheck = source.index('"broker_manager.kraken_private_call.pre_submit"')
        deadline = source.index("assert_mutation_deadline(method)", recheck)
        submit = source.index("query_direct_order(self, method, params")
        self.assertLess(recheck, deadline)
        self.assertLess(deadline, submit)


class LaneDenialTelemetryTests(unittest.TestCase):
    """A lane denial must never feed the exchange kill-switch rejection window."""

    def setUp(self):
        patcher = patch.dict(os.environ, {gate.AUTHORIZATION_PATH_ENV: ""})
        patcher.start()
        self.addCleanup(patcher.stop)

    def _denial_texts(self):
        from bot import broker_manager, multi_asset_executor
        texts = []
        with self.assertRaises(gate.LaneExecutionBlocked) as transport:
            gate.enforce_lane_execution("okx", "test")
        texts.append(str(transport.exception))
        from bot.execution_authority_context import ExecutionBlocked
        with self.assertRaises(ExecutionBlocked) as direct:
            broker_manager._reject_if_unauthorized_order_submit("alpaca", "SPY", "buy", 1.0)
        texts.append(str(direct.exception))
        client = SimpleNamespace(market_order_buy=lambda *a, **k: self.fail("submitted"))
        adapter = multi_asset_executor.CoinbaseBrokerAdapter(client=client)
        with patch.object(multi_asset_executor, "assert_distributed_writer_authority", return_value=None), \
             patch.object(multi_asset_executor, "has_execution_authority", return_value=True):
            texts.append(adapter.place_order("BTC-USD", "BUY", 1.0)["error"])
        return texts

    def test_routed_lane_denial_text_is_not_recorded_as_exchange_rejection(self):
        from bot import execution_pipeline
        pipeline = execution_pipeline.ExecutionPipeline.__new__(execution_pipeline.ExecutionPipeline)
        protector = SimpleNamespace(record_order_result=lambda **kwargs: self.fail(f"recorded {kwargs}"))
        with patch.object(execution_pipeline, "get_exchange_kill_switch_protector", return_value=protector):
            for text in self._denial_texts():
                self.assertIn(gate.LANE_DENIAL_MARKER, text)
                pipeline._emit_execution_rejection_telemetry(symbol="BTC-USD", side="buy", reason=text)


if __name__ == "__main__":
    unittest.main()
