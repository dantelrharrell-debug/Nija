"""Test real v286/v312 publication and v98 verification with fake Balance data."""

import threading
import time
import unittest
from unittest.mock import patch

from bot import position_sync_failure_truth_v98_patch as v98
from bot import runtime_authoritative_position_coverage_v285_patch as v285
from bot import runtime_kraken_balance_epoch_handoff_v312_patch as v312
from bot import runtime_kraken_position_refresh_liveness_v286_patch as v286


class FixtureKraken:
    broker_type = "kraken"
    account_identifier = "offline"
    connected = True

    def _kraken_private_call(self, *_args, **_kwargs):
        raise AssertionError("the handoff must not issue a private request")


class TestSinglePublicationHandoff(unittest.TestCase):
    def setUp(self):
        self.broker = FixtureKraken()
        self.proxy = v286._KrakenAuthoritativeProxy(self.broker)
        self.flight = {"event": threading.Event(), "started_at": time.monotonic()}
        self.addCleanup(patch.stopall)
        patch.dict(v286.os.environ, {"NIJA_RUNTIME_KRAKEN_BALANCE_EPOCH_HANDOFF_V312_READY": "1"}).start()
        patch.object(v312, "_OBSERVATIONS", {}).start()
        patch.object(v312, "_credential_key", return_value=("fixture", True)).start()
        self.price = patch.object(v286, "_cached_price", return_value=10.0).start()
        self.observe("1")

    def observe(self, btc):
        assert v312._record_observation(self.broker, {"result": {"XXBT": btc}, "error": []})

    def handoff(self):
        return v286._balance_rows_while_waiting(self.broker, self.flight)

    def check(self, rows):
        return v286._check_v98_fetch_result(
            self.proxy, rows, lambda broker, candidate: v98._reuse_exact_kraken_snapshot(broker, candidate, v285)
        )[0]

    def test_same_observation_copied_without_repricing_or_advancing(self):
        first = self.handoff()
        generation = self.broker._nija_authoritative_position_raw_generation_v286
        stamp = self.broker._nija_authoritative_position_snapshot_at_monotonic_v285
        self.price.return_value = 11.0
        second = self.handoff()
        self.assertEqual(first, second)
        self.assertIsNot(first[0], second[0])
        self.assertEqual(generation, self.broker._nija_authoritative_position_raw_generation_v286)
        self.assertEqual(stamp, self.broker._nija_authoritative_position_snapshot_at_monotonic_v285)
        self.assertTrue(self.check(first))
        self.assertTrue(self.check(second))

    def test_different_observation_does_not_overwrite_outstanding_handoff(self):
        first = self.handoff()
        self.observe("2")
        self.assertIsNone(self.handoff())
        self.assertTrue(self.check(first))

    def test_expired_observation_does_not_return_cached_rows(self):
        first = self.handoff()
        v312._OBSERVATIONS["fixture"]["observed_at"] -= 1000
        self.broker._nija_authoritative_position_snapshot_at_monotonic_v285 -= 1000
        self.assertIsNone(self.handoff())
        self.assertFalse(self.check(first))

    def test_other_writer_does_not_republish_or_reuse_old_rows(self):
        first = self.handoff()
        new_rows = [dict(first[0], quantity=9)]
        generation = v286._record_snapshot_success(self.broker, new_rows)
        self.assertIsNone(self.handoff())
        self.assertEqual(generation, self.broker._nija_authoritative_position_raw_generation_v286)
        self.assertFalse(self.check(first))

    def test_matching_balance_under_a_different_credential_is_not_reused(self):
        self.handoff()
        with patch.object(v312, "_credential_key", return_value=("different", True)):
            self.observe("1")
            self.assertIsNone(self.handoff())

    def test_new_flight_can_use_fresh_observation(self):
        self.handoff()
        self.flight = {"event": threading.Event(), "started_at": time.monotonic()}
        self.observe("2")
        self.assertEqual(self.handoff()[0]["quantity"], 2)

    def test_failed_worker_still_prevents_handoff(self):
        self.flight["error"] = RuntimeError("fixture error")
        self.flight["event"].set()
        self.assertIsNone(self.handoff())

    def test_worker_snapshot_is_verifiable_when_it_is_logged(self):
        first = self.handoff()
        results = []

        def on_worker_log(message, *_args, **_kwargs):
            if message.startswith("KRAKEN_AUTHORITATIVE_BALANCE_V286_FETCHED"):
                accepted, rows = v286._check_v98_fetch_result(
                    self.proxy, first,
                    lambda broker, candidate: v98._reuse_exact_kraken_snapshot(broker, candidate, v285),
                )
                results.append((self.flight["event"].is_set(), accepted, rows[0]["quantity"]))

        with (
            patch.object(self.broker, "_kraken_private_call", return_value={"result": {"XXBT": "2"}, "error": []}) as read,
            patch.object(v286.LOGGER, "critical", side_effect=on_worker_log),
        ):
            v286._finish_auth_flight(self.flight, self.broker)
        read.assert_called_once()
        self.assertEqual(results, [(True, True, 2)])

    def test_worker_error_completes_without_publishing_success(self):
        self.handoff()
        with patch.object(self.broker, "_kraken_private_call", side_effect=RuntimeError("fixture unavailable")):
            v286._finish_auth_flight(self.flight, self.broker)
        self.assertTrue(self.flight["event"].is_set())
        self.assertIsNone(self.flight["result"])
        self.assertIsInstance(self.flight["error"], RuntimeError)


class TestRetiredBalanceWorker(unittest.TestCase):
    def test_retired_worker_cannot_publish_or_revoke_new_balance(self):
        from bot import runtime_kraken_position_flight_recovery_v287_patch as v287

        for failure in (False, True):
            with self.subTest(failure=failure):
                broker = FixtureKraken()
                flight = {
                    "event": threading.Event(),
                    "started_at": time.monotonic() - 601,
                    "result": None,
                    "error": None,
                }

                def late_read(*_args, **_kwargs):
                    assert v287._retire_stale_flights() == 1
                    v286._record_snapshot_success(broker, [])
                    if failure:
                        raise RuntimeError("obsolete Balance read failed")
                    return {"error": [], "result": {"XXBT": "1"}}

                with (
                    patch.object(v286, "_AUTH_FLIGHTS", {id(broker): flight}),
                    patch.object(broker, "_kraken_private_call", side_effect=late_read),
                    patch.object(v286, "_cached_price", return_value=10.0),
                ):
                    v286._finish_auth_flight(flight, broker)

                assert flight["event"].is_set()
                assert flight["result"] is None
                assert v285._snapshot_status(broker)[0] is True
                assert broker._nija_authoritative_position_raw_generation_v286 == 1
                assert getattr(broker, "_nija_authoritative_position_failure_serial_v286", 0) == 0

    def test_prewait_publishers_honor_retirement_during_row_preparation(self):
        from bot import runtime_kraken_position_flight_recovery_v287_patch as v287
        from bot import runtime_kraken_recent_balance_prewait_v319_patch as v319

        for patch_worker in (v312._patch_v286_finish_flight, v319._patch_v286_new_flight):
            with self.subTest(wrapper=patch_worker.__module__):
                broker = FixtureKraken()
                flight = {
                    "event": threading.Event(),
                    "started_at": time.monotonic() - 601,
                    "result": None,
                    "error": None,
                }

                def build_rows(*_args):
                    assert v287._retire_stale_flights() == 1
                    v286._record_snapshot_success(broker, [])
                    return []

                with (
                    patch.object(v286, "_finish_auth_flight", v286._finish_auth_flight),
                    patch.object(v286, "_AUTH_FLIGHTS", {id(broker): flight}),
                    patch.object(v312, "_OBSERVATIONS", {}),
                    patch.object(v312, "_credential_key", return_value=("fixture", True)),
                    patch.object(v312, "_build_observation_rows", side_effect=build_rows) as build,
                    patch.object(broker, "_kraken_private_call") as private_read,
                ):
                    assert v312._record_observation(broker, {"error": [], "result": {}})
                    assert patch_worker()
                    v286._finish_auth_flight(flight, broker)

                build.assert_called_once()
                private_read.assert_not_called()
                assert flight["result"] is None
                assert flight["event"].is_set()
                assert v285._snapshot_status(broker)[0] is True
                assert broker._nija_authoritative_position_raw_generation_v286 == 1

    def test_recent_balance_prewait_still_publishes_for_current_worker(self):
        from bot import runtime_kraken_recent_balance_prewait_v319_patch as v319

        broker = FixtureKraken()
        flight = {
            "event": threading.Event(),
            "started_at": time.monotonic(),
            "result": None,
            "error": None,
        }
        with (
            patch.object(v286, "_finish_auth_flight", v286._finish_auth_flight),
            patch.object(v286, "_AUTH_FLIGHTS", {id(broker): flight}),
            patch.object(v312, "_OBSERVATIONS", {}),
            patch.object(v312, "_credential_key", return_value=("fixture", True)),
            patch.object(broker, "_kraken_private_call") as private_read,
        ):
            assert v312._record_observation(broker, {"error": [], "result": {}})
            assert v319._patch_v286_new_flight()
            v286._finish_auth_flight(flight, broker)

        private_read.assert_not_called()
        assert flight["event"].is_set()
        assert flight["error"] is None
        assert v285._snapshot_status(broker)[0] is True
        assert broker._nija_authoritative_position_raw_generation_v286 == 1


class TestBalancePrefetchPublicationEpoch(unittest.TestCase):
    def test_prewait_does_not_supersede_a_newer_snapshot_or_auth_failure(self):
        from bot import runtime_kraken_recent_balance_prewait_v319_patch as v319

        for patch_worker in (v312._patch_v286_finish_flight, v319._patch_v286_new_flight):
            for failure in (False, True):
                with self.subTest(wrapper=patch_worker.__module__, failure=failure):
                    broker = FixtureKraken()
                    v286._record_snapshot_success(broker, [])
                    flight = {
                        "event": threading.Event(),
                        "started_at": time.monotonic(),
                        "result": None,
                        "error": None,
                    }

                    def build_rows(*_args):
                        if failure:
                            v286._record_snapshot_failure(broker, "newer_authenticated_failure")
                        else:
                            v286._record_snapshot_success(broker, [])
                        return []

                    calls = []

                    def normal_worker(current_flight, current_broker):
                        calls.append((current_flight, current_broker))

                    with (
                        patch.object(v286, "_finish_auth_flight", normal_worker),
                        patch.object(v312, "_OBSERVATIONS", {}),
                        patch.object(v312, "_credential_key", return_value=("fixture", True)),
                        patch.object(v312, "_build_observation_rows", side_effect=build_rows) as build,
                    ):
                        assert v312._record_observation(broker, {"error": [], "result": {}})
                        assert patch_worker()
                        v286._finish_auth_flight(flight, broker)

                    build.assert_called_once()
                    assert calls == [(flight, broker)]
                    assert not flight["event"].is_set()
                    assert v285._snapshot_status(broker)[0] is not failure
                    assert broker._nija_authoritative_position_raw_generation_v286 == (1 if failure else 2)

    def test_timeout_fallback_does_not_clear_new_failure_during_valuation(self):
        from bot import runtime_kraken_authoritative_snapshot_liveness_v330_patch as v330

        broker = FixtureKraken()
        v286._record_snapshot_success(broker, [])
        flight = {"event": threading.Event(), "started_at": time.monotonic() - 1.0}

        def pending(_broker):
            raise TimeoutError("fixture original timeout")

        def build_rows(*_args):
            v286._record_snapshot_failure(broker, "newer_authenticated_failure")
            return []

        with (
            patch.object(v286, "_authoritative_positions", pending),
            patch.object(v286, "_AUTH_FLIGHTS", {id(broker): flight}),
            patch.object(v312, "_OBSERVATIONS", {}),
            patch.object(v312, "_credential_key", return_value=("fixture", True)),
            patch.object(v312, "_build_observation_rows", side_effect=build_rows) as build,
        ):
            assert v312._record_observation(broker, {"error": [], "result": {}})
            assert v330._patch_timeout_epoch_recovery()
            with self.assertRaisesRegex(TimeoutError, "fixture original timeout"):
                v286._authoritative_positions(broker)

        build.assert_called_once()
        assert v285._snapshot_status(broker)[0] is False
        assert broker._nija_authoritative_position_raw_generation_v286 == 1
