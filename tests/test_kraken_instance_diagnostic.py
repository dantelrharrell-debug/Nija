"""Synthetic log fixtures; never import trading runtime or use credentials."""
from datetime import datetime, timezone
from email.message import Message
import hashlib
import io
import json
import os
from pathlib import Path
import tempfile
import time
import subprocess
import sys
import unittest
from unittest.mock import patch, sentinel
from urllib.parse import parse_qs, urlsplit
from urllib.request import HTTPSHandler
from urllib.response import addinfourl

from scripts.nija_kraken_instance_diagnostic import (
    SERVICE, RELEASE_BRANCH, IDENTITY_REQUEST, _read_regular, classify_log, identity_probe,
    inspect_instance, inspect_render_api, report_succeeded,
    _process_start_ticks, render_instance_label, render_instances_match,
)

BASELINE = "a" * 40


class InstanceDiagnosticTests(unittest.TestCase):
    """Current-process evidence must be bounded and non-sensitive."""

    def setUp(self) -> None:
        baseline = patch("scripts.nija_kraken_instance_diagnostic.BASELINE", BASELINE)
        baseline.start()
        self.addCleanup(baseline.stop)

    def test_only_current_timestamped_evidence_is_counted(self) -> None:
        now = datetime(2026, 11, 2, tzinfo=timezone.utc).timestamp()
        text = "\n".join((
            "2026-11-01 23:59:59 EAPI:Invalid nonce",
            "2026-11-02 00:00:01 EAPI:Invalid signature secret=must-not-escape",
            "2026-11-02 00:00:02 collector_installed=false producer_status=collector_missing",
            "EAPI:Invalid key",
        ))
        result = classify_log(text, since=now)
        self.assertEqual(result, {"INVALID_SIGNATURE": 1, "COLLECTOR_MISSING": 1})
        self.assertNotIn("must-not-escape", json.dumps(result))

    def test_unknown_text_never_leaves_classifier(self) -> None:
        self.assertEqual(classify_log("2026-11-02 00:00:01 private payload", since=0), {})

    def test_file_budget_and_symlink_refusal(self) -> None:
        with tempfile.TemporaryDirectory() as root:
            path = Path(root) / "log"
            path.write_bytes(b"0123456789")
            self.assertEqual(_read_regular(path, 3, tail=True), b"789")
            with self.assertRaises(ValueError):
                _read_regular(path, 3)
            link = Path(root) / "link"
            link.symlink_to(path)
            with self.assertRaises(OSError):
                _read_regular(link, 20)

    def test_wrong_service_or_commit_never_inspects_processes(self) -> None:
        for environment, reason in (
            ({}, "service_identity_mismatch"),
            ({"RENDER_SERVICE_ID": SERVICE}, "baseline_commit_mismatch"),
        ):
            with patch.dict("os.environ", environment, clear=True), patch.object(Path, "iterdir") as scan:
                self.assertEqual(inspect_instance()["reason"], reason)
                scan.assert_not_called()

    def test_service_qualified_full_short_ids_and_conflicts(self) -> None:
        short = SERVICE + "-zsc58"
        full = SERVICE + "-7d458c8976-zsc58"
        for value in (short, full):
            self.assertEqual(render_instance_label(value), short)
            self.assertTrue(render_instances_match(value, short))
            self.assertTrue(render_instances_match(value, full))
        self.assertFalse(render_instances_match(full, SERVICE + "-different-zsc58"))
        for invalid in (None, "", "zsc58", "srv-other-zsc58", SERVICE + "-xyz98-extra6"):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                render_instance_label(invalid)
            self.assertFalse(render_instances_match(full, invalid))

    def test_stat_start_ticks_use_field_22_and_validate_pid(self) -> None:
        raw = "101 (python command ) with spaces) S " + "0 " * 18 + "12345 0"
        self.assertEqual(_process_start_ticks(raw, 101), 12345)
        for invalid in (raw.replace("101 ", "102 ", 1), raw.replace("12345", "0"), "101 (python) S"):
            with self.subTest(raw=invalid), self.assertRaises((ValueError, IndexError)):
                _process_start_ticks(invalid, 101)

    def _inspect_synthetic_process(self, *, clock=1700000200, process_environment=None,
                                   restart=False, boot_changed=False, extra_instance=None,
                                   inspector_instance=None) -> dict:
        """Inspect synthetic procfs without accessing production or broker clients."""
        instance = inspector_instance or SERVICE + "-7d458c8976-zsc58"
        environment = {
            "RENDER_SERVICE_ID": SERVICE, "RENDER_GIT_COMMIT": BASELINE,
            "RENDER_INSTANCE_ID": instance,
        }
        child = environment if process_environment is None else process_environment
        encoded = b"\0".join(key.encode() + b"=" + value.encode() for key, value in child.items())
        reads = {"stat": 0, "boot": 0}

        def read_text(path, *args, **kwargs):
            if str(path) == "/proc/sys/kernel/random/boot_id":
                reads["boot"] += 1
                return ("87654321" if boot_changed and reads["boot"] > 1 else "12345678") + (
                    "-1234-1234-1234-123456789abc\n"
                )
            if str(path) == "/proc/stat":
                return "cpu 0 0\nbtime 1700000000\n"
            if str(path) == "/proc/102/stat":
                return "102 (python command) S " + "0 " * 18 + "12345 0"
            if str(path) == "/proc/101/stat":
                reads["stat"] += 1
                ticks = 12346 if restart and reads["stat"] > 1 else 12345
                return "101 (python command) S " + "0 " * 18 + str(ticks) + " 0"
            raise AssertionError("unexpected synthetic read: " + str(path))

        def read_bytes(path):
            if path.name == "cmdline":
                return b"python\0/app/main.py\0"
            if path.name == "environ":
                if path.parent.name == "102":
                    return b"\0".join(
                        key.encode() + b"=" + value.encode()
                        for key, value in {**environment, "RENDER_INSTANCE_ID": extra_instance}.items()
                    )
                return encoded
            raise AssertionError("unexpected synthetic read: " + str(path))

        def regular(path, limit, **kwargs):
            if str(path).endswith(("nija.log", "nija.log.1")):
                raise FileNotFoundError()
            return b"synthetic-source"

        with patch.dict(os.environ, environment, clear=True), patch.object(
            Path, "iterdir", return_value=iter(
                [Path("/proc/101"), Path("/proc/102")] if extra_instance else [Path("/proc/101")]
            ),
        ), patch.object(Path, "read_text", read_text), patch.object(
            Path, "read_bytes", read_bytes,
        ), patch("os.getpid", return_value=999), patch("os.sysconf", return_value=100), patch(
            "time.time", return_value=clock,
        ), patch("scripts.nija_kraken_instance_diagnostic._read_regular", side_effect=regular):
            return inspect_instance()

    def test_inspector_reports_stable_boot_and_raw_ticks_without_uptime_drift(self) -> None:
        before = self._inspect_synthetic_process()
        after = self._inspect_synthetic_process(clock=1700000210)
        self.assertEqual(before["boot_id"], "12345678-1234-1234-1234-123456789abc")
        self.assertEqual(before["boot_id"], after["boot_id"])
        self.assertEqual(before["processes"], after["processes"])
        self.assertEqual(before["processes"][0]["pid"], 101)
        self.assertEqual(before["processes"][0]["start_ticks"], 12345)
        self.assertEqual(before["processes"][0]["started_at_epoch"], 1700000123.45)

    def test_inspector_rejects_conflicting_process_service_commit_or_instance(self) -> None:
        environment = {
            "RENDER_SERVICE_ID": SERVICE, "RENDER_GIT_COMMIT": BASELINE,
            "RENDER_INSTANCE_ID": SERVICE + "-7d458c8976-zsc58",
        }
        for field, value in (
            ("RENDER_SERVICE_ID", "srv-other"), ("RENDER_GIT_COMMIT", "b" * 40),
            ("RENDER_INSTANCE_ID", SERVICE + "-different-zsc58"),
            ("RENDER_INSTANCE_ID", ""),
        ):
            with self.subTest(field=field, value=value):
                report = self._inspect_synthetic_process(process_environment={**environment, field: value})
                self.assertIn("runtime_process_identity_conflict", report["failures"])
                self.assertEqual(report["processes"], [])
                self.assertFalse(report["allow_new_orders"])

    def test_inspector_rejects_pid_reuse_and_boot_change_during_scan(self) -> None:
        restart = self._inspect_synthetic_process(restart=True)
        self.assertIn("runtime_process_identity_conflict", restart["failures"])
        self.assertEqual(restart["processes"], [])
        changed = self._inspect_synthetic_process(boot_changed=True)
        self.assertIn("runtime_boot_identity_changed", changed["failures"])

    def test_short_inspector_rejects_multiple_conflicting_full_process_ids(self) -> None:
        environment = {
            "RENDER_SERVICE_ID": SERVICE, "RENDER_GIT_COMMIT": BASELINE,
            "RENDER_INSTANCE_ID": SERVICE + "-7d458c8976-zsc58",
        }
        report = self._inspect_synthetic_process(
            process_environment=environment, extra_instance=SERVICE + "-different-zsc58",
            inspector_instance=SERVICE + "-zsc58",
        )
        self.assertIn("runtime_process_identity_conflict", report["failures"])
        self.assertEqual(len(report["processes"]), 1)
        self.assertFalse(report_succeeded(report))

    def test_api_missing_authorization_never_requests(self) -> None:
        for environment, reason in (({}, "render_api_credential_unavailable"),):
            with patch.dict("os.environ", environment, clear=True), patch(
                "scripts.nija_kraken_instance_diagnostic._open_render_api"
            ) as request:
                report = inspect_render_api()
                self.assertEqual(report["failures"], [reason])
                self.assertFalse(report["allow_new_orders"])
                request.assert_not_called()

    def test_authenticated_render_read_rejects_redirects(self) -> None:
        destinations = []
        fixture_marker = str(sentinel.render_read_only_fixture)

        def redirect(_handler, request):
            destinations.append(request.full_url)
            self.assertEqual(request.get_header("Authorization"), "Bearer " + fixture_marker)
            headers = Message()
            headers["Location"] = "https://example.invalid/redirected"
            response = addinfourl(io.BytesIO(b""), headers, request.full_url, 302)
            response.msg = "Found"
            return response

        with patch.dict(os.environ, {"RENDER_API_KEY": fixture_marker}, clear=True), patch.object(
            HTTPSHandler, "https_open", redirect,
        ):
            report = inspect_render_api(deployment_only=True)

        self.assertEqual(destinations, ["https://api.render.com/v1/services/" + SERVICE])
        self.assertEqual(report["failures"], ["render_api_http_302"])
        self.assertFalse(report["allow_new_orders"])

    def test_missing_approved_baseline_cannot_accept_an_empty_runtime_commit(self) -> None:
        with patch("scripts.nija_kraken_instance_diagnostic.BASELINE", ""), patch.dict(
            os.environ, {"RENDER_SERVICE_ID": SERVICE, "RENDER_GIT_COMMIT": ""}, clear=True,
        ):
            self.assertEqual(inspect_instance()["reason"], "baseline_commit_mismatch")
            self.assertEqual(identity_probe()["reason"], "baseline_instance_unverified")

    def test_blocked_or_incomplete_reports_are_not_success(self) -> None:
        for report in (
            {"status": "BLOCKED"}, {"status": "DIAGNOSTIC_ONLY", "failures": ["missing"]},
            {"status": "PENDING"}, {"status": "IDENTITY_RECEIPT", "fresh": False},
            {"status": "DIAGNOSTIC_ONLY"},
        ):
            self.assertFalse(report_succeeded(report))

    def test_blocked_cli_exits_unsuccessfully(self) -> None:
        result = subprocess.run(
            [sys.executable, "-B", "-S", "scripts/nija_kraken_instance_diagnostic.py"],
            env={"NIJA_DEFER_RUNTIME_SITE_HOOKS": "1"}, capture_output=True, check=False,
        )
        self.assertEqual(result.returncode, 2)
        self.assertEqual(json.loads(result.stdout)["status"], "BLOCKED")

    def test_consumed_identity_request_id_survives_baseline_update(self) -> None:
        self.assertEqual(IDENTITY_REQUEST, "85c2521edd9754d6f6f7df677f8d6231")

    def test_recovery_workflows_pin_the_checked_out_history_source(self) -> None:
        repository = Path(__file__).resolve().parents[1]
        for source_path in ("bot/kraken_live_history_recovery.py", "bot/kraken_history_response_journal.py",
                            "bot/kraken_current_inventory.py"):
            digest = hashlib.sha256((repository / source_path).read_bytes()).hexdigest()
            for path in (
                ".github/workflows/render-recovery-access.yml",
                ".github/workflows/kraken-recovery-gate-diagnostics.yml",
            ):
                with self.subTest(workflow=path, source=source_path):
                    self.assertIn(digest, (repository / path).read_text())

    def test_incomplete_api_log_page_never_returns_earlier_signals(self) -> None:
        for completion in ({}, {"hasMore": True}, {"hasMore": 0}, {"hasMore": "false"}):
            with self.subTest(completion=completion):
                responses = [
                    {"id": SERVICE, "ownerId": "tea-synthetic", "branch": RELEASE_BRANCH},
                    [{"deploy": {
                        "id": "dep-synthetic", "status": "live", "commit": {"id": BASELINE},
                        "createdAt": "2026-11-02T00:00:00Z",
                    }}],
                    {"hasMore": False, "logs": [{
                        "timestamp": "2026-11-02T00:00:01Z", "message": "KRAKEN_INITIALIZATION",
                        "labels": [{"name": "instance", "value": SERVICE + "-zsc58"}],
                    }]},
                    {"logs": [], **completion},
                ]
                with patch.dict("os.environ", {
                    "RENDER_API_KEY": "synthetic-only",  # pragma: allowlist secret (offline mocked HTTP fixture)
                    "EXPECTED_RENDER_INSTANCE": SERVICE + "-7d458c8976-zsc58",
                    "NIJA_APPROVED_RENDER_DEPLOYMENT_ID": "dep-synthetic",
                }, clear=True), patch(
                    "scripts.nija_kraken_instance_diagnostic._open_render_api",
                    side_effect=[io.BytesIO(json.dumps(row).encode()) for row in responses],
                ) as request:
                    report = inspect_render_api()
                self.assertEqual(request.call_count, 4)
                self.assertEqual(report["status"], "BLOCKED")
                self.assertEqual(report["log_signals"], {})
                self.assertEqual(report["failures"], ["render_log_window_incomplete"])
                self.assertNotIn("log_rows_returned", report)
                self.assertFalse(report["allow_new_orders"])

    def test_api_logs_must_match_the_current_instance(self) -> None:
        for observed_instance, accepted in (
            ("wrong-instance", False), ("zsc58", False), (SERVICE + "-zsc58", True),
            (SERVICE + "-7d458c8976-zsc58", True), ("58", False),
        ):
            with self.subTest(instance=observed_instance):
                responses = [
                    {"id": SERVICE, "ownerId": "tea-synthetic", "branch": RELEASE_BRANCH},
                    [{"deploy": {
                        "id": "dep-synthetic", "status": "live",
                        "commit": {"id": BASELINE}, "createdAt": "2026-11-02T00:00:00Z",
                    }}],
                ] + [{
                    "hasMore": False,
                    "logs": [{
                        "timestamp": "2026-11-02T00:00:01Z",
                        "message": "EAPI:Invalid signature private-canary",
                        "labels": [{"name": "instance", "value": observed_instance}],
                    }],
                }] * 9
                with patch.dict("os.environ", {
                    "RENDER_API_KEY": "synthetic-only",  # pragma: allowlist secret (offline mocked HTTP fixture)
                    "EXPECTED_RENDER_INSTANCE": SERVICE + "-7d458c8976-zsc58",
                    "NIJA_APPROVED_RENDER_DEPLOYMENT_ID": "dep-synthetic",
                }, clear=True), patch(
                    "scripts.nija_kraken_instance_diagnostic._open_render_api",
                    side_effect=[io.BytesIO(json.dumps(row).encode()) for row in responses],
                ) as request:
                    report = inspect_render_api()
                self.assertEqual(request.call_count, 11)
                windows = set()
                for call in request.call_args_list[2:]:
                    query = parse_qs(urlsplit(call.args[0].full_url).query)
                    self.assertEqual(query.get("instance"), [SERVICE + "-zsc58"])
                    self.assertEqual(query.get("type"), ["app"])
                    self.assertEqual(query.get("resource"), [SERVICE])
                    self.assertEqual(query.get("startTime"), ["2026-11-02T00:00:00Z"])
                    windows.add(query["endTime"][0])
                self.assertEqual(len(windows), 1)
                self.assertTrue(windows.pop().endswith("Z"))
                self.assertEqual("INVALID_SIGNATURE" in report["log_signals"], accepted)
                self.assertNotIn("private-canary", json.dumps(report))
                self.assertNotIn("synthetic-only", json.dumps(report))
                self.assertFalse(report["allow_new_orders"])

    def test_api_logs_reject_conflicting_full_ids_across_queries(self) -> None:
        for expected_instance in (
            SERVICE + "-zsc58", SERVICE + "-7d458c8976-zsc58",
        ):
            with self.subTest(expected_instance=expected_instance):
                responses = [
                    {"id": SERVICE, "ownerId": "tea-synthetic", "branch": RELEASE_BRANCH},
                    [{"deploy": {
                        "id": "dep-synthetic", "status": "live",
                        "commit": {"id": BASELINE}, "createdAt": "2026-11-02T00:00:00Z",
                    }}],
                    {"hasMore": False, "logs": [
                        {
                            "timestamp": "2026-11-02T00:00:01Z",
                            "message": "KRAKEN_INITIALIZATION",
                            "labels": [{
                                "name": "instance", "value": SERVICE + "-7d458c8976-zsc58",
                            }],
                        },
                        {
                            "timestamp": "2026-11-02T00:00:02Z",
                            "message": "KRAKEN_INITIALIZATION",
                            "labels": [{
                                "name": "instance", "value": SERVICE + "-different-zsc58",
                            }],
                        },
                        {
                            "timestamp": "2026-11-02T00:00:03Z",
                            "message": "KRAKEN_INITIALIZATION",
                            "labels": [{"name": "instance", "value": SERVICE + "-zsc58"}],
                        },
                    ]},
                ] + [{"hasMore": False, "logs": []}] * 8
                with patch.dict(os.environ, {
                    "RENDER_API_KEY": "synthetic-only",  # pragma: allowlist secret (offline mocked HTTP fixture)
                    "EXPECTED_RENDER_INSTANCE": expected_instance,
                    "NIJA_APPROVED_RENDER_DEPLOYMENT_ID": "dep-synthetic",
                }, clear=True), patch(
                    "scripts.nija_kraken_instance_diagnostic._open_render_api",
                    side_effect=[io.BytesIO(json.dumps(row).encode()) for row in responses],
                ):
                    report = inspect_render_api()
                self.assertEqual(report["status"], "BLOCKED")
                self.assertEqual(report["log_signals"], {})
                self.assertIn("render_api_response_unverified", report["failures"])

    def test_deployment_discovery_does_not_require_instance_or_approved_pin(self) -> None:
        responses = [
            {"id": SERVICE, "branch": RELEASE_BRANCH},
            [{"deploy": {"id": "dep-current", "status": "live", "commit": {"id": "b" * 40}}}],
        ]
        with patch.dict(os.environ, {"RENDER_API_KEY": "synthetic-only"}, clear=True), patch(  # pragma: allowlist secret (offline mocked HTTP fixture)
            "scripts.nija_kraken_instance_diagnostic._open_render_api",
            side_effect=[io.BytesIO(json.dumps(row).encode()) for row in responses],
        ) as request:
            report = inspect_render_api(deployment_only=True)
        self.assertEqual(request.call_count, 2)
        self.assertEqual(report["commit"], "b" * 40)
        self.assertEqual(report["deployment_id"], "dep-current")
        self.assertTrue(report["release_branch_verified"])
        self.assertFalse(report["allow_new_orders"])


class IdentityProbeTests(unittest.TestCase):
    """Only the existing broker may consume one immutable diagnostic request."""

    def setUp(self) -> None:
        baseline = patch("scripts.nija_kraken_instance_diagnostic.BASELINE", BASELINE)
        baseline.start()
        self.addCleanup(baseline.stop)
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.root = Path(self.directory.name).resolve()
        self.environment = patch.dict(os.environ, {
            "RENDER_SERVICE_ID": SERVICE, "RENDER_GIT_COMMIT": BASELINE,
            "NIJA_KRAKEN_HISTORY_RECOVERY_DIR": str(self.root),
        }, clear=True)
        self.environment.start()
        self.addCleanup(self.environment.stop)
        # Request-publisher behavior uses explicitly approved synthetic source
        # bytes, independently of changes to the real production consumers.
        # Never refresh production approval digests merely to make tests pass.
        from scripts.nija_kraken_instance_diagnostic import IDENTITY_CONSUMER_PINS
        app_root = self.root / "synthetic-app"
        fixture_pins = []
        for relative, _ in IDENTITY_CONSUMER_PINS:
            source = app_root / relative
            source.parent.mkdir(parents=True, exist_ok=True)
            raw = ("synthetic-reviewed-source:" + relative).encode()
            source.write_bytes(raw)
            fixture_pins.append((relative, hashlib.sha256(raw).hexdigest()))
        for name, value in (
            ("RECOVERY_ROOT", self.root), ("APP_ROOT", app_root),
            ("IDENTITY_CONSUMER_PINS", tuple(fixture_pins)),
        ):
            change = patch("scripts.nija_kraken_instance_diagnostic." + name, value)
            change.start()
            self.addCleanup(change.stop)
        self.write("collector.lock", b"")
        self.write("approved-binding-platform-20261028.json", b"{}")

    def write(self, name: str, raw: bytes) -> Path:
        """Create a private synthetic recovery file."""
        path = self.root / name
        path.write_bytes(raw)
        path.chmod(0o600)
        return path

    def receipt(self, *, request_id=IDENTITY_REQUEST, **overrides) -> None:
        """Write a synthetic receipt containing no account material."""
        row = {
            "request_id": request_id, "account_scope": "platform:kraken",
            "trading_authorized": False, "diagnostic_only": True, "collector_installed": False,
            "independent_certification_complete": False,
            "collection_succeeded": True, "configured_account_and_key_match": True,
            "observation": {
                "verified": True, "read_only": True, "scope_verified": True,
                "observed_at_epoch": time.time(), "account": "platform:kraken",
                "source": "authenticated_broker",
                "provider_id": "kraken-account-identity-v480-private-recovery-v491",
            },
            "private_canary": "never-export-account-data",
        }
        row.update(overrides)
        self.write(request_id + ".identity.evidence.json", json.dumps(row).encode())

    def test_explicit_fresh_request_preserves_historical_claim_and_one_read_budget(self) -> None:
        historical = self.write(IDENTITY_REQUEST + ".identity.claimed.json", b"historical-claim")
        request_id = "b" * 32
        report = identity_probe(publish=True, request_id=request_id)
        self.assertTrue(report["request_created"])
        self.assertFalse(report["allow_new_orders"])
        request = json.loads((self.root / "identity_request.json").read_bytes())
        self.assertEqual(request["request_id"], request_id)
        self.assertEqual(request["account_scope"], "platform:kraken")
        self.assertEqual(request["max_pages"], 1)
        self.assertEqual(historical.read_bytes(), b"historical-claim")
        self.assertEqual(identity_probe()["reason"], "consumed_request_never_replayed")
        self.assertEqual(
            identity_probe(publish=True, request_id="c" * 32)["reason"],
            "existing_recovery_request_preserved",
        )
        self.assertEqual(json.loads((self.root / "identity_request.json").read_bytes()), request)

    def test_explicit_claim_is_never_replayed_or_replaced(self) -> None:
        request_id = "b" * 32
        claim = self.write(request_id + ".identity.claimed.json", b"consumed")
        report = identity_probe(publish=True, request_id=request_id)
        self.assertEqual(report["reason"], "consumed_request_never_replayed")
        self.assertFalse(report["request_created"])
        self.assertEqual(claim.read_bytes(), b"consumed")
        self.assertFalse((self.root / "identity_request.json").exists())

    def test_invalid_explicit_id_is_rejected_before_any_file_read(self) -> None:
        for request_id in (None, 1, "", "B" * 32, "a" * 31, "a" * 33,
                           "../outside", "a" * 31 + "/", "a" * 32 + "\n"):
            with self.subTest(request_id=request_id), patch.object(Path, "lstat") as read:
                report = identity_probe(publish=True, request_id=request_id)
                self.assertEqual(report["reason"], "identity_request_id_invalid")
                self.assertIsNone(report["request_id"])
                self.assertFalse(report["request_created"])
                read.assert_not_called()

    def test_explicit_result_reads_only_matching_receipt_without_publishing(self) -> None:
        request_id = "b" * 32
        self.receipt(request_id=request_id)
        report = identity_probe(request_id=request_id)
        self.assertTrue(report["configured_account_key_match"])
        self.assertEqual(report["request_id"], request_id)
        self.assertFalse(report["request_created"])
        self.assertNotIn("never-export-account-data", json.dumps(report))
        self.assertEqual(identity_probe()["reason"], "identity_receipt_not_available")
        self.assertFalse((self.root / "identity_request.json").exists())
        path = self.root / (request_id + ".identity.evidence.json")
        row = json.loads(path.read_bytes())
        row["request_id"] = IDENTITY_REQUEST
        path.write_text(json.dumps(row))
        self.assertEqual(identity_probe(request_id=request_id)["reason"], "identity_receipt_invalid")

    def test_explicit_id_does_not_skip_approved_consumer_pins(self) -> None:
        from scripts import nija_kraken_instance_diagnostic as diagnostic

        source = diagnostic.APP_ROOT / diagnostic.IDENTITY_CONSUMER_PINS[0][0]
        source.write_bytes(b"unreviewed-consumer")
        report = identity_probe(publish=True, request_id="b" * 32)
        self.assertEqual(report["reason"], "identity_consumer_source_changed")
        self.assertFalse(report["request_created"])
        self.assertFalse((self.root / "identity_request.json").exists())

    def test_cli_explicit_identity_ids_fail_closed_without_runtime_or_with_invalid_id(self) -> None:
        import runpy

        for mode in ("--request-identity", "--identity-result"):
            for request_id, expected in (("b" * 32, "baseline_instance_unverified"),
                                         ("../invalid", "identity_request_id_invalid")):
                with self.subTest(mode=mode, request_id=request_id):
                    output = io.StringIO()
                    args = ["scripts/nija_kraken_instance_diagnostic.py",
                            mode, "--request-id", request_id]
                    with patch.dict(os.environ, {"NIJA_DEFER_RUNTIME_SITE_HOOKS": "1"}, clear=True), patch.object(
                        sys, "argv", args,
                    ), patch.object(sys, "stdout", output), self.assertRaises(SystemExit) as stopped:
                        runpy.run_path(args[0], run_name="__main__")
                    self.assertEqual(stopped.exception.code, 2)
                    report = json.loads(output.getvalue())
                    self.assertEqual(report["reason"], expected)
                    self.assertFalse(report["request_created"])

    def test_identity_probe_rejects_unreviewed_consumer_source(self) -> None:
        from scripts import nija_kraken_instance_diagnostic as diagnostic

        original = diagnostic._read_regular

        def replace_one_source(path, limit):
            if path.name == "kraken_identity_request_recovery_v491.py":
                return b"synthetic-unreviewed-code"
            return original(path, limit)

        with patch.object(diagnostic, "_read_regular", side_effect=replace_one_source):
            report = identity_probe(publish=True)

        self.assertFalse(report["request_created"])
        self.assertFalse(report["allow_new_orders"])
        self.assertEqual(report["reason"], "identity_consumer_source_changed")
        self.assertFalse((self.root / "identity_request.json").exists())

    def test_publishes_once_without_overwriting_other_modes_or_bindings(self) -> None:
        before = (self.root / "approved-binding-platform-20261028.json").read_bytes()
        report = identity_probe(publish=True)
        self.assertTrue(report["request_created"])
        request = json.loads((self.root / "identity_request.json").read_bytes())
        self.assertEqual(set(request), {"request_id", "account_scope", "created_at", "max_pages"})
        self.assertEqual(request["request_id"], IDENTITY_REQUEST)
        self.assertEqual(request["account_scope"], "platform:kraken")
        self.assertEqual(request["max_pages"], 1)
        self.assertEqual(
            (self.root / "approved-binding-platform-20261028.json").read_bytes(), before,
        )
        self.assertEqual(identity_probe(publish=True)["reason"], "existing_recovery_request_preserved")
        self.assertFalse(identity_probe()["allow_new_orders"])

    def test_existing_request_or_claim_is_never_replaced_or_replayed(self) -> None:
        for name in ("request.json", "exact_request.json", "identity_request.json",
                     IDENTITY_REQUEST + ".identity.claimed.json"):
            with self.subTest(name=name):
                path = self.write(name, b"preserve-original")
                report = identity_probe(publish=True)
                self.assertFalse(report["request_created"])
                self.assertEqual(path.read_bytes(), b"preserve-original")
                path.unlink()

    def test_only_fresh_matching_diagnostic_receipt_counts_as_comparison(self) -> None:
        self.receipt()
        report = identity_probe()
        self.assertTrue(report["configured_account_key_match"])
        self.assertFalse(report["independent_certification_complete"])
        self.assertFalse(report["allow_new_orders"])
        self.assertNotIn("never-export-account-data", json.dumps(report))
        for observation in (
            {}, {"observed_at_epoch": time.time() - 61},
            {"observed_at_epoch": time.time() + 10},
            {"observed_at_epoch": True},
        ):
            self.receipt(observation=observation)
            self.assertFalse(identity_probe()["configured_account_key_match"])

    def test_unsafe_receipt_scope_and_source_fail_closed(self) -> None:
        self.receipt(trading_authorized=True)
        self.assertEqual(identity_probe()["reason"], "identity_receipt_invalid")
        self.receipt()
        path = self.root / (IDENTITY_REQUEST + ".identity.evidence.json")
        path.chmod(0o644)
        self.assertEqual(identity_probe()["reason"], "private_identity_receipt_required")
        path.unlink()
        path.symlink_to(self.root / "collector.lock")
        self.assertEqual(identity_probe()["reason"], "private_identity_receipt_required")

    def test_missing_binding_or_wrong_environment_never_publishes(self) -> None:
        (self.root / "approved-binding-platform-20261028.json").unlink()
        self.assertEqual(identity_probe(publish=True)["reason"], "required_identity_recovery_file_missing")
        self.assertFalse((self.root / "identity_request.json").exists())
        with patch.dict(os.environ, {"RENDER_GIT_COMMIT": "wrong"}):
            self.assertEqual(identity_probe(publish=True)["reason"], "baseline_instance_unverified")
        with patch.dict(os.environ, {"NIJA_KRAKEN_HISTORY_RECOVERY_DIR": "/wrong"}):
            self.assertEqual(identity_probe(publish=True)["reason"], "identity_request_consumer_directory_unverified")

    def test_failure_messages_are_fixed_and_never_export_provider_text(self) -> None:
        self.receipt(collection_succeeded=False, failure_code="approved_api_key_identity_mismatch")
        self.assertEqual(identity_probe()["reason"], "approved_api_key_identity_mismatch")
        self.receipt(collection_succeeded=False, failure_code="private-credential-canary")
        self.assertEqual(identity_probe()["reason"], "identity_comparison_unverified")

    def test_receipt_diagnostics_preserve_only_known_labels_and_actual_booleans(self) -> None:
        for method in ("response_echo", "native_signed_request_v1"):
            with self.subTest(method=method):
                self.receipt(
                    collection_succeeded=False, configured_account_and_key_match=False,
                    observation=None, failure_code="authenticated_api_key_identity_missing",
                    identity_method=method,
                    parsed_identity_field_presence={"apiKey": False, "validUntil": True},
                    http_identity_field_presence={"apiKey": True, "validUntil": False},
                    identity_response_shape={"raw": "never-export-response-body"},
                    apiKey="<never-export-key-material>",
                )
                path = self.root / (IDENTITY_REQUEST + ".identity.evidence.json")
                before = path.read_bytes()
                report = identity_probe(publish=True)
                self.assertEqual(report["identity_method"], method)
                self.assertEqual(report["parsed_identity_field_presence"], {"apiKey": False, "validUntil": True})
                self.assertEqual(report["http_identity_field_presence"], {"apiKey": True, "validUntil": False})
                self.assertEqual(report["reason"], "authenticated_api_key_identity_missing")
                self.assertFalse(report["configured_account_key_match"])
                self.assertFalse(report["fresh"])
                self.assertFalse(report["request_created"])
                self.assertFalse(report["allow_new_orders"])
                self.assertFalse(report["independent_certification_complete"])
                self.assertFalse(report_succeeded(report))
                self.assertNotIn("never-export", json.dumps(report))
                self.assertNotIn("identity_response_shape", report)
                self.assertEqual(path.read_bytes(), before)
                self.assertFalse((self.root / "identity_request.json").exists())

    def test_absent_receipt_diagnostics_are_not_invented(self) -> None:
        self.receipt()
        report = identity_probe()
        self.assertTrue(report["configured_account_key_match"])
        for field in ("identity_method", "parsed_identity_field_presence", "http_identity_field_presence"):
            self.assertNotIn(field, report)

    def test_unknown_or_malformed_identity_method_is_not_exported(self) -> None:
        for method in (None, True, 1, [], {}, "", "RESPONSE_ECHO",
                       "native_signed_request_v1\n", "never-export-method-payload"):
            with self.subTest(method=method):
                self.receipt(identity_method=method)
                report = identity_probe()
                self.assertNotIn("identity_method", report)
                self.assertTrue(report["configured_account_key_match"])
                self.assertNotIn("never-export", json.dumps(report))

    def test_malformed_presence_maps_are_omitted_without_coercion_or_partial_defaults(self) -> None:
        fields = ("parsed_identity_field_presence", "http_identity_field_presence")
        valid = {"apiKey": False, "validUntil": True}
        invalid = (
            None, [], {}, {"apiKey": False}, {"validUntil": True},
            {"apiKey": True, "validUntil": False, "extra": "never-export-extra"},
            {"apiKey": 1, "validUntil": False}, {"apiKey": True, "validUntil": 0},
            {"apiKey": "<never-export-field-value>", "validUntil": False},
            {"apiKey": False, "validUntil": "false"},
            {"apiKey": {"raw": "never-export-nested-value"}, "validUntil": False},
        )
        for field in fields:
            other = next(name for name in fields if name != field)
            for presence in invalid:
                with self.subTest(field=field, presence=presence):
                    self.receipt(**{field: presence, other: valid})
                    report = identity_probe()
                    self.assertNotIn(field, report)
                    self.assertEqual(report[other], valid)
                    self.assertTrue(report["configured_account_key_match"])
                    self.assertNotIn("never-export", json.dumps(report))

    def test_diagnostic_metadata_does_not_override_staleness_or_invalid_receipt(self) -> None:
        diagnostics = {
            "identity_method": "native_signed_request_v1",
            "parsed_identity_field_presence": {"apiKey": True, "validUntil": True},
            "http_identity_field_presence": {"apiKey": True, "validUntil": True},
        }
        self.receipt(**diagnostics)
        path = self.root / (IDENTITY_REQUEST + ".identity.evidence.json")
        row = json.loads(path.read_bytes())
        row["observation"]["observed_at_epoch"] = time.time() - 61
        path.write_text(json.dumps(row))
        report = identity_probe()
        self.assertEqual(report["identity_method"], diagnostics["identity_method"])
        self.assertFalse(report["fresh"])
        self.assertFalse(report["configured_account_key_match"])
        self.assertFalse(report_succeeded(report))
        self.receipt(trading_authorized=True, **diagnostics)
        report = identity_probe()
        self.assertEqual(report["reason"], "identity_receipt_invalid")
        for field in diagnostics:
            self.assertNotIn(field, report)


class IdentityConsumerSourcePinTests(unittest.TestCase):
    def test_identity_consumer_pins_match_exact_source_and_inventory(self):
        from scripts import nija_kraken_instance_diagnostic as diagnostic
        root = Path(__file__).resolve().parents[1]
        inventory = json.loads((root / "ops/recovery/render_readonly_baseline.json").read_text())
        for path, expected in diagnostic.IDENTITY_CONSUMER_PINS:
            with self.subTest(path=path):
                self.assertEqual(hashlib.sha256((root / path).read_bytes()).hexdigest(), expected)
                self.assertEqual(inventory["source_sha256"][path], expected)
