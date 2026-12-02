"""Offline fail-closed checks for pinned, read-only Kraken writer evidence."""
import hashlib
import sys
import types
import unittest
from pathlib import Path
from unittest.mock import patch

if "bot" not in sys.modules:
    package = types.ModuleType("bot")
    package.__path__ = [str(Path(__file__).resolve().parents[1] / "bot")]
    sys.modules["bot"] = package

from bot.kraken_writer_nonce_evidence_v488 import (
    KrakenWriterEvidenceDenied, make_kraken_writer_nonce_providers,
)
from bot.pretrade_attestation_validation_v452 import REQUIRED, evaluate_pretrade_certificate

KEY = "synthetic-test-only-key"
SCOPE = "platform:kraken"
KEY_ID = hashlib.sha256(KEY.encode()).hexdigest()[:16]
IDS = {"writer_lease": "approved-writer", "nonce_sequence": "approved-nonce"}


class Manager:
    _redis = object()
    _strict_redis_lease = True
    _owner_id = "owner"
    _owner_fingerprint = "fingerprint"
    lease_version = 17

    def __init__(self):
        self.nonce = 100000

    def get_writer_lease_status(self, key):
        assert key == KEY_ID
        return {"enabled": True, "key_id": key, "error": "", "owner_id": "owner",
                "owner_fingerprint": "fingerprint", "token": 17,
                "ttl_remaining_ms": 25000, "stable_for_s": 12.0}

    def get_last_nonce(self, key):
        assert key == KEY_ID
        return self.nonce


class Broker:
    connected = True
    account_type = "platform"
    broker_type = "kraken"
    user_id = None
    api_key = KEY
    _gateway_url = ""
    _gateway_only_mode = False
    _nonce_key_id = KEY_ID
    _nonce_lease_version = 17

    def __init__(self):
        self._distributed_nonce_manager = Manager()
        self._kraken_private_call_nonce = lambda: 1
        self.api = types.SimpleNamespace(key=KEY, _nonce=self._kraken_private_call_nonce)


def build(broker, *, clock=lambda: 1000.0):
    return make_kraken_writer_nonce_providers(
        broker, account_scope=SCOPE,
        approved_api_key_sha256=hashlib.sha256(KEY.encode()).hexdigest(),
        reviewed_provider_ids=IDS, independently_reviewed=True,
        clock=clock,
    )


class TestWriterNonceEvidence(unittest.TestCase):
    def setUp(self):
        from bot import writer_generation_handoff_v45_patch as process_source

        self.process_source = process_source
        self.process_ttl = 25000
        self.process_runtime = types.SimpleNamespace(
            acquired=True, lost=False, _local_fallback=False,
            _generation=11, _token="offline-process-token",
            _lock_key="offline:process-lock", _lock_value="offline-owner:offline-process-token",
        )
        self.process_reads = []

        def get(key):
            self.process_reads.append(("get", key))
            if key == self.process_runtime._lock_key:
                return self.process_runtime._lock_value
            self.assertEqual(key, "offline:process-generation")
            return self.process_runtime._generation

        def pttl(key):
            self.process_reads.append(("pttl", key))
            self.assertEqual(key, self.process_runtime._lock_key)
            return self.process_ttl

        self.process_runtime._client = types.SimpleNamespace(get=get, pttl=pttl)
        patches = (
            # Match build()'s fixed wall clock unless a timing case overrides it.
            patch("bot.kraken_writer_nonce_evidence_v488.time.monotonic", return_value=1000.0),
            patch.object(process_source, "_runtime", side_effect=lambda: (self.process_runtime, "")),
            patch("bot.writer_authority_generation_convergence_v57_patch._v45_module",
                  return_value=process_source),
            patch.dict("os.environ", {
                "NIJA_WRITER_FENCING_TOKEN": self.process_runtime._token,
                "NIJA_LEASE_GENERATION_KEY": "offline:process-generation",
            }),
        )
        for patcher in patches:
            patcher.start()
            self.addCleanup(patcher.stop)

    @staticmethod
    def lease_statuses(broker, lifetimes):
        status = broker._distributed_nonce_manager.get_writer_lease_status
        remaining = iter(lifetimes)

        def read(key):
            return {**status(key), "ttl_remaining_ms": next(remaining)}

        broker._distributed_nonce_manager.get_writer_lease_status = read

    def test_valid_runtime_yields_only_two_diagnostic_fields(self):
        broker = Broker()
        with patch("bot.execution_authority_context.assert_distributed_writer_authority"):
            providers = build(broker)
            self.assertEqual(set(providers), {"writer_lease", "nonce_sequence"})
            rows = {field: observe() for field, observe in providers.items()}
        self.assertTrue(all(row["verified"] is True for row in rows.values()))
        self.assertTrue(all(row["authorizes_orders"] is False for row in rows.values()))
        self.assertNotIn(KEY, str(rows))
        trusted = {field: "approved-" + field for field in REQUIRED}
        trusted.update(IDS)
        cert = evaluate_pretrade_certificate(
            rows, account=SCOPE, trusted_provider_ids=trusted, now_epoch=1000.0)
        self.assertFalse(cert["certified"])
        self.assertFalse(cert["authorizes_orders"])
        self.assertIn("position_ledger_reconciliation", cert["missing"])

    def test_requires_independent_review(self):
        with self.assertRaises(KrakenWriterEvidenceDenied):
            make_kraken_writer_nonce_providers(
                Broker(), account_scope=SCOPE,
                approved_api_key_sha256=hashlib.sha256(KEY.encode()).hexdigest(),
                reviewed_provider_ids=IDS)

    def test_disconnected_key_or_nonce_owner_denied(self):
        for change in ("connected", "key", "redis", "token", "generator", "canonical_missing"):
            broker = Broker()
            if change == "connected":
                broker.connected = False
            elif change == "key":
                broker.api.key = "other"
            elif change == "redis":
                broker._distributed_nonce_manager._redis = None
            elif change == "token":
                broker._nonce_lease_version = 18
            elif change == "canonical_missing":
                del broker._kraken_private_call_nonce
            else:
                broker.api._nonce = lambda: 1
            with self.subTest(change=change), patch(
                    "bot.execution_authority_context.assert_distributed_writer_authority"):
                with self.assertRaises(KrakenWriterEvidenceDenied):
                    build(broker)["writer_lease"]()

    def test_nonce_regression_denied(self):
        broker = Broker()
        counter = iter([100, 99])
        broker._distributed_nonce_manager.get_last_nonce = lambda _: next(counter)
        with patch("bot.execution_authority_context.assert_distributed_writer_authority"):
            with self.assertRaises(KrakenWriterEvidenceDenied):
                build(broker)["nonce_sequence"]()

    def test_failed_canonical_fence_denied(self):
        with patch("bot.execution_authority_context.assert_distributed_writer_authority",
                   side_effect=RuntimeError("lost")):
            with self.assertRaises(KrakenWriterEvidenceDenied):
                build(Broker())["writer_lease"]()

    def test_client_replacement_during_read_rejects_old_nonce_evidence(self):
        broker = Broker()
        original_status = broker._distributed_nonce_manager.get_writer_lease_status

        def replace_client(key):
            broker.api = types.SimpleNamespace(key=KEY, _nonce=broker._kraken_private_call_nonce)
            return original_status(key)

        broker._distributed_nonce_manager.get_writer_lease_status = replace_client
        with patch("bot.execution_authority_context.assert_distributed_writer_authority"):
            with self.assertRaisesRegex(KrakenWriterEvidenceDenied, "writer_evidence_changed_or_stale"):
                build(broker)["writer_lease"]()

    def test_nonce_lease_expiry_is_preserved_for_both_observations(self):
        for field in IDS:
            with self.subTest(field=field):
                broker = Broker()
                self.lease_statuses(broker, [8000, 25000])
                with patch("bot.execution_authority_context.assert_distributed_writer_authority"):
                    row = build(broker)[field]()
                self.assertEqual(row["observed_at_epoch"], 1000.0)
                self.assertEqual(row["expires_at_epoch"], 1008.0)
                cert = evaluate_pretrade_certificate(
                    {field: row}, account=SCOPE,
                    trusted_provider_ids={name: IDS.get(name, "approved-" + name) for name in REQUIRED},
                    now_epoch=1008.0,
                )
                self.assertEqual(cert["failure_reasons"][field], "observation_expired")

    def test_process_lease_expiry_is_preserved_for_both_observations(self):
        self.process_ttl = 7000
        for field in IDS:
            with self.subTest(field=field), patch(
                    "bot.execution_authority_context.assert_distributed_writer_authority"):
                row = build(Broker())[field]()
                self.assertEqual(row["expires_at_epoch"], 1007.0)
        self.assertEqual(sum(command == "pttl" for command, _ in self.process_reads), 4)

    def test_process_renewal_does_not_extend_original_evidence(self):
        lifetimes = iter([7000, 25000])
        self.process_runtime._client.pttl = lambda _key: next(lifetimes)
        with patch("bot.execution_authority_context.assert_distributed_writer_authority"):
            row = build(Broker())["writer_lease"]()
        self.assertEqual(row["expires_at_epoch"], 1007.0)

    def test_read_elapsed_time_cannot_extend_either_lease(self):
        for limiting_lease in ("nonce", "process"):
            for field in IDS:
                with self.subTest(limiting_lease=limiting_lease, field=field):
                    broker = Broker()
                    self.process_ttl = 7000 if limiting_lease == "process" else 25000
                    if limiting_lease == "nonce":
                        self.lease_statuses(broker, [7000, 25000])
                    ticks = iter([1000.0, 1008.0])
                    with patch("bot.execution_authority_context.assert_distributed_writer_authority"):
                        with self.assertRaises(KrakenWriterEvidenceDenied):
                            build(broker, clock=lambda: next(ticks))[field]()

    def test_frozen_wall_clock_cannot_extend_a_lease(self):
        self.process_ttl = 7000
        with patch("bot.execution_authority_context.assert_distributed_writer_authority"), patch(
                "bot.kraken_writer_nonce_evidence_v488.time.monotonic", side_effect=[1000.0, 1008.0]):
            with self.assertRaises(KrakenWriterEvidenceDenied):
                build(Broker())["writer_lease"]()

    def test_partial_read_consumes_the_larger_clock_elapsed_time(self):
        for limiting_lease in ("nonce", "process"):
            for field in IDS:
                for wall_elapsed, monotonic_elapsed, expected_expiry in (
                        (0.0, 6.0, 1001.0), (1.0, 6.0, 1002.0),
                        (6.0, 1.0, 1007.0), (6.0, 6.0, 1007.0), (1.0, 6.875, 1001.125)):
                    with self.subTest(limiting_lease=limiting_lease, field=field,
                                      wall_elapsed=wall_elapsed, monotonic_elapsed=monotonic_elapsed):
                        broker = Broker()
                        self.process_ttl = 25000
                        if limiting_lease == "nonce":
                            self.lease_statuses(broker, [7000, 25000])
                        else:
                            lifetimes = iter([7000, 25000])
                            self.process_runtime._client.pttl = lambda _key: next(lifetimes)
                        wall_ticks = iter([1000.0, 1000.0 + wall_elapsed])
                        with patch("bot.execution_authority_context.assert_distributed_writer_authority"), patch(
                                "bot.kraken_writer_nonce_evidence_v488.time.monotonic",
                                side_effect=[100.0, 100.0 + monotonic_elapsed]):
                            row = build(broker, clock=lambda: next(wall_ticks))[field]()
                        self.assertEqual(row["observed_at_epoch"], 1000.0)
                        self.assertEqual(row["expires_at_epoch"], expected_expiry)
                        cert = evaluate_pretrade_certificate(
                            {field: row}, account=SCOPE,
                            trusted_provider_ids={name: IDS.get(name, "approved-" + name) for name in REQUIRED},
                            now_epoch=expected_expiry,
                        )
                        self.assertEqual(cert["failure_reasons"][field], "observation_expired")

    def test_exactly_consumed_or_unrepresentable_lease_remainder_is_denied(self):
        for field in IDS:
            for started, wall_elapsed, monotonic_elapsed in (
                    (1000.0, 0.0, 7.0), (1000.0, 7.0, 1.0), (1_800_000_000.0, 0.0, 6.99999999)):
                with self.subTest(field=field, started=started, wall_elapsed=wall_elapsed,
                                  monotonic_elapsed=monotonic_elapsed):
                    self.process_ttl = 7000
                    wall_ticks = iter([started, started + wall_elapsed])
                    with patch("bot.execution_authority_context.assert_distributed_writer_authority"), patch(
                            "bot.kraken_writer_nonce_evidence_v488.time.monotonic",
                            side_effect=[100.0, 100.0 + monotonic_elapsed]):
                        with self.assertRaisesRegex(KrakenWriterEvidenceDenied, "writer_lease_expired_during_read"):
                            build(Broker(), clock=lambda: next(wall_ticks))[field]()

    def test_monotonic_clock_regression_denied(self):
        with patch("bot.execution_authority_context.assert_distributed_writer_authority"), patch(
                "bot.kraken_writer_nonce_evidence_v488.time.monotonic", side_effect=[1000.0, 999.0]):
            with self.assertRaises(KrakenWriterEvidenceDenied):
                build(Broker())["writer_lease"]()

    def test_invalid_process_lease_cannot_certify(self):
        for lifetime in (-2, -1, 0):
            with self.subTest(lifetime=lifetime), patch(
                    "bot.execution_authority_context.assert_distributed_writer_authority"):
                self.process_ttl = lifetime
                with self.assertRaises(KrakenWriterEvidenceDenied):
                    build(Broker())["writer_lease"]()

    def test_process_generation_change_during_read_is_rejected(self):
        broker = Broker()
        original = broker._distributed_nonce_manager.get_writer_lease_status

        def changed_generation(key):
            self.process_runtime._generation += 1
            return original(key)

        broker._distributed_nonce_manager.get_writer_lease_status = changed_generation
        with patch("bot.execution_authority_context.assert_distributed_writer_authority"):
            with self.assertRaises(KrakenWriterEvidenceDenied):
                build(broker)["nonce_sequence"]()

    def test_process_runtime_replacement_cannot_reuse_old_identity(self):
        broker = Broker()
        original = broker._distributed_nonce_manager.get_writer_lease_status

        def replace_runtime(key):
            self.process_runtime = types.SimpleNamespace(**vars(self.process_runtime))
            return original(key)

        broker._distributed_nonce_manager.get_writer_lease_status = replace_runtime
        with patch("bot.execution_authority_context.assert_distributed_writer_authority"):
            with self.assertRaises(KrakenWriterEvidenceDenied):
                build(broker)["writer_lease"]()

    def test_long_leases_do_not_extend_sixty_second_maximum(self):
        self.process_ttl = 120000
        broker = Broker()
        self.lease_statuses(broker, [120000, 120000])
        with patch("bot.execution_authority_context.assert_distributed_writer_authority"):
            row = build(broker)["writer_lease"]()
        self.assertEqual(row["expires_at_epoch"], 1060.0)


if __name__ == "__main__":
    unittest.main()
