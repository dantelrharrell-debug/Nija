"""Offline signed code/receipt handoff; no production approvals or broker I/O."""
import ast
from contextlib import nullcontext
from dataclasses import replace
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from test_kraken_startup_receipts import fixture, owner_approval  # noqa: F401 -- synthetic signing fixture
from test_kraken_canonical_startup_factory import wiring  # noqa: F401 -- synthetic owners
from bot import kraken_canonical_startup_factory as canonical
from bot import kraken_protected_startup_root as root
from bot import kraken_startup_evidence_binding as startup
from bot import pretrade_composition_bridge_v465 as diagnostic_bridge
from bot import pretrade_independent_attestation as attestation
from bot.kraken_startup_receipts import verify_startup_receipt_set

SOURCE = b'''
MARKER = "reviewed-synthetic-source"
def resolve_sources(*, manager, strategy, broker, trust, receipts):
    from nija_offline_protected_source_fixture import build
    return build(manager=manager, strategy=strategy, broker=broker, trust=trust, receipts=receipts)
def review_sources(sources, *, trust):
    from nija_offline_protected_source_fixture import review
    return review(sources, trust=trust)
'''


@pytest.fixture
def protected(wiring, tmp_path, monkeypatch, request):
    monkeypatch.setattr(root, "SECRET_ROOT", tmp_path)
    monkeypatch.setattr(startup, "_source_import_active", False)
    monkeypatch.delitem(sys.modules, root.MODULE_NAME, raising=False)
    request.addfinalizer(lambda: sys.modules.pop(root.MODULE_NAME, None))
    trust = wiring.signed.trust
    manifest = {
        "contract": root.CONTRACT,
        "trust": {
            name: getattr(trust, name) for name in root._TRUST_FIELDS
            if name not in {"public_keys", "reviewed_provider_ids"}
        },
        "receipts": dict(wiring.signed.binding.receipts),
    }
    manifest["trust"]["public_keys"] = {role: key.hex() for role, key in trust.public_keys.items()}
    manifest["trust"]["reviewed_provider_ids"] = dict(trust.reviewed_provider_ids)

    def write(source=SOURCE, change=None):
        payload = {**wiring.signed.payloads["independent_review"],
                   "artifact_sha256": hashlib.sha256(source).hexdigest()}
        manifest["receipts"]["independent_review"] = wiring.signed.sign("independent_review", payload)
        if change is not None:
            change(manifest)
        for name, content in ((root.MANIFEST_NAME, json.dumps(manifest).encode()),
                              (root.SOURCE_NAME, source)):
            path = tmp_path / name
            if path.exists():
                path.chmod(0o600)
            path.write_bytes(content)
            path.chmod(0o400)

    def build(**kwargs):
        assert kwargs["manager"] is wiring.sources.manager
        assert kwargs["strategy"] is wiring.sources.strategy
        assert kwargs["broker"] is wiring.sources.broker
        assert kwargs["trust"] == wiring.signed.trust
        return replace(wiring.sources, receipts=kwargs["receipts"])

    bridge = SimpleNamespace(build=Mock(side_effect=build), review=wiring.review)
    monkeypatch.setitem(sys.modules, "nija_offline_protected_source_fixture", bridge)
    write()
    return SimpleNamespace(wiring=wiring, manifest=manifest, write=write, bridge=bridge, directory=tmp_path)


def test_real_registration_is_passive_and_constructs_all_thirteen_later(protected):
    w = protected.wiring
    assert root.register_from_protected_root() == "protected_startup_factory_registered"
    assert startup.startup_binding_registration_state() == "registered"
    assert attestation._COLLECTOR is None
    protected.bridge.build.assert_not_called()
    w.review.assert_not_called()
    w.private_call.assert_not_called()
    binding = startup._factory(manager=w.sources.manager, strategy=w.sources.strategy)
    assert len(binding.providers) == 13
    assert startup._verify_receipts(binding) is True
    assert attestation._COLLECTOR is None
    w.private_call.assert_not_called()
    w.sources.independent_positions.assert_not_called()
    w.sources.independent_open_intents.assert_not_called()


def test_signed_handoff_uses_existing_atomic_installer_without_order_authority(protected, monkeypatch):
    w = protected.wiring
    monkeypatch.setattr(canonical, "compose_authenticated_kraken_collector_sources",
                        lambda **kwargs: w.signed.binding.providers)
    assert root.register_from_protected_root() == "protected_startup_factory_registered"
    assert startup.install_from_canonical_startup(w.sources.manager, w.sources.strategy) == (
        "diagnostic_collector_installed"
    )
    report = attestation.inspect_authenticated_attestations("platform:kraken")
    assert all(report["checks"].values())
    assert report["authorizes_orders"] is False
    w.private_call.assert_not_called()


@pytest.mark.parametrize("role", sorted(startup.RECEIPTS))
def test_each_bad_signature_denies_before_source_execution(protected, monkeypatch, role):
    def change(manifest):
        envelope = json.loads(manifest["receipts"][role])
        envelope["payload"]["status"] = "not-certified"
        manifest["receipts"][role] = json.dumps(envelope)
    protected.write(change=change)
    load = Mock()
    monkeypatch.setattr(root, "_load_verified_source", load)
    assert root.register_from_protected_root() == "protected_startup_receipts_denied"
    load.assert_not_called()
    assert startup.startup_binding_registration_state() == "missing"


@pytest.mark.parametrize("role", sorted(startup.RECEIPTS))
def test_each_missing_certification_denies_before_source_execution(protected, monkeypatch, role):
    protected.write(change=lambda manifest: manifest["receipts"].pop(role))
    load = Mock()
    monkeypatch.setattr(root, "_load_verified_source", load)
    assert root.register_from_protected_root() == "protected_startup_receipts_denied"
    load.assert_not_called()


def test_changed_source_bytes_deny_before_loading(protected, monkeypatch):
    path = protected.directory / root.SOURCE_NAME
    path.chmod(0o600)
    path.write_bytes(SOURCE + b'\nMARKER = "changed"\n')
    load = Mock()
    monkeypatch.setattr(root, "_load_verified_source", load)
    assert root.register_from_protected_root() == "protected_startup_source_digest_denied"
    load.assert_not_called()


def test_no_second_source_read_or_bytecode_cache_can_swap_reviewed_bytes(protected, monkeypatch):
    original = root._load_verified_source
    loaded = []
    def load(source):
        path = protected.directory / root.SOURCE_NAME
        path.chmod(0o600)
        path.write_bytes(b'raise RuntimeError("unreviewed-file-swap")')
        module = original(source)
        loaded.append(module.MARKER)
        return module
    monkeypatch.setattr(root, "_load_verified_source", load)
    assert root.register_from_protected_root() == "protected_startup_factory_registered"
    assert loaded == ["reviewed-synthetic-source"]
    assert not (protected.directory / "__pycache__").exists()


@pytest.mark.parametrize("field", ["RENDER_SERVICE_ID", "RENDER_GIT_COMMIT"])
def test_runtime_scope_change_before_loading_denies(protected, monkeypatch, field):
    monkeypatch.setenv(field, "different-runtime")
    load = Mock()
    monkeypatch.setattr(root, "_load_verified_source", load)
    assert root.register_from_protected_root() == "protected_startup_receipts_denied"
    load.assert_not_called()


def test_runtime_change_during_loading_denies_registration(protected, monkeypatch):
    original = root._load_verified_source
    def load(source):
        module = original(source)
        monkeypatch.setenv("RENDER_GIT_COMMIT", "changed-after-validation")
        return module
    monkeypatch.setattr(root, "_load_verified_source", load)
    assert root.register_from_protected_root() == "protected_startup_receipts_denied"
    assert startup.startup_binding_registration_state() == "missing"


def test_expiry_during_source_loading_denies(protected, monkeypatch):
    now = protected.wiring.signed.now
    ticks = iter([now, now, now + 31])
    monkeypatch.setattr(root, "verify_startup_receipt_set", lambda receipts, trust: (
        verify_startup_receipt_set(receipts, trust, clock=lambda: next(ticks))
    ))
    assert root.register_from_protected_root() == "protected_startup_receipts_denied"
    assert startup.startup_binding_registration_state() == "missing"


@pytest.mark.parametrize("source", [b'raise RuntimeError("private-source-payload")', b"invalid python :",
                                   b'raise SystemExit("private-source-payload")',
                                   b"def resolve_sources(**kwargs): return None"])
def test_bad_approved_source_denies_without_exporting_contents(protected, capsys, source):
    protected.write(source=source)
    result = root.register_from_protected_root()
    assert result in {"protected_startup_registration_denied", "protected_startup_source_interface_denied"}
    assert startup.startup_binding_registration_state() == "missing"
    assert "private-source-payload" not in repr(capsys.readouterr())


@pytest.mark.parametrize("stage", [
    "manifest_read", "manifest_parse", "receipt_validation", "source_read",
    "source_digest", "source_import", "source_interface", "receipt_revalidation",
    "canonical_registration",
])
def test_generic_denials_log_only_fixed_stage_and_keep_existing_status(
    protected, monkeypatch, caplog, stage
):
    def deny(*args, **kwargs):
        raise RuntimeError("private-source-payload /do-not-report-this-path")

    if stage in {"manifest_read", "source_read"}:
        target = root.MANIFEST_NAME if stage == "manifest_read" else root.SOURCE_NAME
        original_read = root._read_protected

        def failing_read(name, limit):
            if name == target:
                deny()
            return original_read(name, limit)

        monkeypatch.setattr(root, "_read_protected", failing_read)
    elif stage in {"receipt_validation", "receipt_revalidation"}:
        original_verify = root.verify_startup_receipt_set
        calls = 0

        def failing_verifier(*args, **kwargs):
            nonlocal calls
            calls += 1
            if calls == (1 if stage == "receipt_validation" else 2):
                deny()
            return original_verify(*args, **kwargs)

        monkeypatch.setattr(root, "verify_startup_receipt_set", failing_verifier)
    else:
        failure_points = {
            "manifest_parse": "_manifest",
            "source_digest": "approved_source_digest",
            "source_import": "_load_verified_source",
            "canonical_registration": "register_canonical_kraken_collector_startup",
        }
        if stage == "source_interface":
            class ReviewSource:
                def __getattr__(self, name):
                    deny()

            monkeypatch.setattr(root, "_load_verified_source", lambda _source: ReviewSource())
        else:
            monkeypatch.setattr(root, failure_points[stage], deny)

    assert root.register_from_protected_root() == "protected_startup_registration_denied"
    assert startup.startup_binding_registration_state() == "missing"
    assert attestation._COLLECTOR is None
    assert root.MODULE_NAME not in sys.modules
    protected.wiring.private_call.assert_not_called()
    records = [r for r in caplog.records if r.name == root.LOGGER.name]
    assert [r.getMessage() for r in records] == [
        f"KRAKEN_PROTECTED_STARTUP_STAGE_DENIED stage={stage} authorizes_orders=false"
    ]
    assert records[0].exc_info is None
    assert "private-source-payload" not in caplog.text
    assert "/do-not-report-this-path" not in caplog.text


def test_approved_source_cannot_accidentally_self_register_during_import(protected):
    protected.write(source=b'''from bot.kraken_startup_evidence_binding import register_reviewed_startup_binding
register_reviewed_startup_binding(lambda **kwargs: None, verify_receipts=lambda binding: False)
''')
    assert root.register_from_protected_root() == "protected_startup_registration_denied"
    assert startup.startup_binding_registration_state() == "missing"
    assert startup._source_import_active is False


def test_resolver_cannot_substitute_signed_receipts(protected):
    assert root.register_from_protected_root() == "protected_startup_factory_registered"
    protected.bridge.build.side_effect = None
    protected.bridge.build.return_value = protected.wiring.sources
    w = protected.wiring
    with pytest.raises(canonical.CanonicalKrakenStartupDenied, match="canonical_startup_source_binding_denied"):
        startup._factory(manager=w.sources.manager, strategy=w.sources.strategy)
    assert attestation._COLLECTOR is None
    w.private_call.assert_not_called()


@pytest.mark.parametrize("name", [root.SOURCE_NAME, root.MANIFEST_NAME])
def test_missing_artifacts_leave_existing_monitoring_and_collector_untouched(protected, monkeypatch, name):
    previous = object()
    monkeypatch.setattr(attestation, "_COLLECTOR", previous)
    (protected.directory / name).unlink()
    assert root.register_from_protected_root() == "protected_startup_artifacts_missing"
    assert attestation._COLLECTOR is previous


@pytest.mark.parametrize("change", [
    lambda m: m.update(contract="unrecognized"),
    lambda m: m.update(unexpected=True),
    lambda m: m["trust"].update(unexpected=True),
    lambda m: m["trust"].update(public_keys={"independent_review": "not-a-public-value"}),
])
def test_invalid_protected_manifest_denies(protected, change):
    protected.write(change=change)
    assert root.register_from_protected_root() == "protected_startup_registration_denied"
    assert startup.startup_binding_registration_state() == "missing"


def test_duplicate_manifest_keys_deny(protected):
    path = protected.directory / root.MANIFEST_NAME
    path.chmod(0o600)
    path.write_text('{"contract":"one","contract":"two"}')
    assert root.register_from_protected_root() == "protected_startup_registration_denied"


@pytest.mark.parametrize("name", [root.SOURCE_NAME, root.MANIFEST_NAME])
def test_group_or_world_writable_files_deny(protected, name):
    (protected.directory / name).chmod(0o622)
    assert root.register_from_protected_root() == "protected_startup_registration_denied"


def test_render_style_internal_secret_symlinks_are_supported(protected):
    version = protected.directory / "..version"
    version.mkdir()
    for name in (root.MANIFEST_NAME, root.SOURCE_NAME):
        path = protected.directory / name
        path.rename(version / name)
        path.symlink_to(version / name)
    assert root.register_from_protected_root() == "protected_startup_factory_registered"


def test_standard_module_identity_supports_passive_reviewed_classes(protected):
    protected.write(source=b'''from dataclasses import dataclass
@dataclass
class Passive:
    value: str
''' + SOURCE)
    assert root.register_from_protected_root() == "protected_startup_factory_registered"
    assert sys.modules[root.MODULE_NAME].Passive("synthetic").value == "synthetic"


@pytest.mark.parametrize("name", [root.SOURCE_NAME, root.MANIFEST_NAME])
def test_oversized_protected_artifacts_deny_before_execution(protected, monkeypatch, name):
    path = protected.directory / name
    path.chmod(0o600)
    path.write_bytes(b"x" * 131073)
    load = Mock()
    monkeypatch.setattr(root, "_load_verified_source", load)
    assert root.register_from_protected_root() == "protected_startup_registration_denied"
    load.assert_not_called()


def test_secret_symlink_outside_protected_mount_denies(protected):
    outside = protected.directory.parent / "unapproved-source.py"
    outside.write_bytes(SOURCE)
    path = protected.directory / root.SOURCE_NAME
    path.unlink()
    path.symlink_to(outside)
    assert root.register_from_protected_root() == "protected_startup_registration_denied"


def test_nonregular_source_does_not_block_on_read(protected):
    path = protected.directory / root.SOURCE_NAME
    path.unlink()
    os.mkfifo(path, mode=0o600)
    assert root.register_from_protected_root() == "protected_startup_registration_denied"


@pytest.mark.parametrize("reason", [
    "outside_mount", "not_regular", "writable_by_others",
    "owner_not_allowed", "size_invalid", "file_over_limit", "read_empty", "read_over_limit",
])
def test_manifest_read_denial_names_only_the_failed_policy(
    protected, monkeypatch, caplog, reason,
):
    path = protected.directory / root.MANIFEST_NAME
    if reason == "outside_mount":
        outside = protected.directory.parent / "must-not-be-logged.json"
        outside.write_text("must-not-be-logged-payload")
        path.unlink()
        path.symlink_to(outside)
    elif reason == "not_regular":
        path.unlink()
        path.mkdir()
    elif reason == "writable_by_others":
        path.chmod(0o622)
    elif reason == "owner_not_allowed":
        def metadata(_fd):
            return SimpleNamespace(st_mode=0o100600, st_size=1, st_uid=os.geteuid() + 1)
        monkeypatch.setattr(root.os, "fstat", metadata)
    elif reason in {"read_empty", "read_over_limit"}:
        data = b"" if reason == "read_empty" else b"x" * 65537
        stream = Mock()
        stream.read.return_value = data
        monkeypatch.setattr(root.os, "fdopen", Mock(return_value=nullcontext(stream)))
    elif reason in {"size_invalid", "file_over_limit"}:
        path.chmod(0o600)
        path.write_bytes(b"" if reason == "size_invalid" else b"x" * 65537)
    loader = Mock()
    monkeypatch.setattr(root, "_load_verified_source", loader)

    assert root.register_from_protected_root() == "protected_startup_registration_denied"
    assert startup.startup_binding_registration_state() == "missing"
    assert attestation._COLLECTOR is None
    loader.assert_not_called()
    protected.wiring.private_call.assert_not_called()
    records = [record for record in caplog.records if record.name == root.LOGGER.name]
    case = {"size_invalid": "file_empty", "file_over_limit": "file_over_limit",
            "read_empty": "read_empty", "read_over_limit": "read_over_limit"}.get(reason)
    label = f"size_invalid size_case={case}" if case else reason
    assert [record.getMessage() for record in records] == [
        f"KRAKEN_PROTECTED_STARTUP_ARTIFACT_DENIED stage=manifest_read reason={label} authorizes_orders=false",
    ]
    assert records[0].exc_info is None
    assert str(path) not in caplog.text
    assert "must-not-be-logged" not in caplog.text


def test_preexisting_registration_is_preserved_without_loading_files(protected, monkeypatch):
    existing_factory, existing_verify = Mock(), Mock()
    startup.register_reviewed_startup_binding(existing_factory, verify_receipts=existing_verify)
    read = Mock()
    monkeypatch.setattr(root, "_read_protected", read)
    assert root.register_from_protected_root() == "existing_startup_binding_preserved"
    assert startup._factory is existing_factory and startup._verify_receipts is existing_verify
    read.assert_not_called()


def test_partial_registration_is_not_overwritten(protected, monkeypatch):
    existing = object()
    monkeypatch.setattr(startup, "_factory", existing)
    assert root.register_from_protected_root() == "incomplete_startup_binding_preserved"
    assert startup._factory is existing


def test_preexisting_module_identity_is_not_replaced(protected, monkeypatch):
    existing = object()
    monkeypatch.setitem(sys.modules, root.MODULE_NAME, existing)
    assert root.register_from_protected_root() == "protected_startup_registration_denied"
    assert sys.modules[root.MODULE_NAME] is existing
    assert startup.startup_binding_registration_state() == "missing"


def test_environment_paths_or_approval_flags_cannot_select_code(protected, monkeypatch):
    (protected.directory / root.MANIFEST_NAME).unlink()
    monkeypatch.setenv("NIJA_COLLECTOR_CERTIFIED", "true")
    monkeypatch.setenv("NIJA_KRAKEN_STARTUP_ROOT", str(protected.directory / root.SOURCE_NAME))
    assert root.register_from_protected_root() == "protected_startup_artifacts_missing"


def test_final_interpreter_registers_after_outer_exec_loses_old_registry(protected):
    # The only signers and protected sources here are ephemeral synthetic fixtures.
    prefix = (
        f"import sys, types; sys.path[:] = {sys.path!r}; "
        "package = types.ModuleType('bot'); package.__path__ = ['bot']; sys.modules['bot'] = package; "
    )
    child = prefix + (
        "from pathlib import Path; from bot import kraken_protected_startup_root as root; "
        f"root.SECRET_ROOT = Path({str(protected.directory)!r}); "
        "print(root.register_from_protected_root())"
    )
    bootstrap = prefix + (
        "import os; from bot.kraken_startup_evidence_binding import register_reviewed_startup_binding; "
        "register_reviewed_startup_binding(lambda **kwargs: None, verify_receipts=lambda binding: False); "
        f"os.execv(sys.executable, [sys.executable, '-S', '-c', {child!r}])"
    )
    result = subprocess.run([sys.executable, "-S", "-c", bootstrap],
                            cwd=Path(__file__).parents[1], capture_output=True, text=True, timeout=15, check=True)
    assert result.stdout.strip() == "protected_startup_factory_registered"
    assert result.stderr == ""
    assert startup.startup_binding_registration_state() == "missing"


def test_real_bot_main_calls_protected_registration_after_strategy_before_install_and_engine():
    tree = ast.parse((Path(__file__).parents[1] / "bot/bot_main.py").read_text())
    main = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "main")
    calls = {n.func.id: n.lineno for n in ast.walk(main)
             if isinstance(n, ast.Call) and isinstance(n.func, ast.Name)}
    assert calls["_publish_canonical_strategy_for_runtime"] < calls["register_from_protected_root"]
    assert calls["register_from_protected_root"] < calls["install_from_canonical_startup"]
    assert calls["install_from_canonical_startup"] < calls["start_trading_engine"]

@pytest.mark.parametrize("blocked_name", [root.MANIFEST_NAME, root.SOURCE_NAME])
def test_unreadable_protected_artifact_has_distinct_fail_closed_status(
    protected, monkeypatch, blocked_name,
):
    """A mount permission denial is not a missing file or signed approval."""
    original_read = root._read_protected
    def read_or_deny(name, maximum_bytes):
        if name == blocked_name:
            raise PermissionError("synthetic protected file access denied")
        return original_read(name, maximum_bytes)

    monkeypatch.setattr(root, "_read_protected", read_or_deny)
    assert root.register_from_protected_root() == "protected_startup_permission_denied"
    assert startup.startup_binding_registration_state() == "missing"
    assert attestation._COLLECTOR is None
    protected.bridge.build.assert_not_called()
    protected.wiring.private_call.assert_not_called()


def test_certified_owner_only_receipt_is_denied_before_reading_source(protected, owner_approval, monkeypatch):
    trust, payload = owner_approval
    kind = startup.OWNER_RELEASE
    w = protected.wiring
    payload["artifacts"]["protected_source"] = hashlib.sha256(SOURCE).hexdigest()

    def use_owner_envelope(manifest):
        manifest["trust"]["public_keys"] = {kind: trust.public_keys[kind].hex()}
        manifest["receipts"] = {kind: w.signed.sign(kind, payload)}

    protected.write(change=use_owner_envelope)
    read_protected = Mock(wraps=root._read_protected)
    monkeypatch.setattr(root, "_read_protected", read_protected)

    assert root.register_from_protected_root() == "protected_startup_receipts_denied"
    read_protected.assert_called_once_with(root.MANIFEST_NAME, 65536)
    assert root.MODULE_NAME not in sys.modules
    assert startup.startup_binding_registration_state() == "missing"
    assert attestation._COLLECTOR is None
    protected.bridge.build.assert_not_called()
    w.private_call.assert_not_called()


@pytest.mark.parametrize("sample_case", ["complete", "missing_risk", "unavailable"])
def test_owner_recovery_diagnostics_report_without_registering_for_admission(
    protected, owner_approval, monkeypatch, caplog, sample_case,
):
    trust, payload = owner_approval
    kind = startup.OWNER_RELEASE
    w = protected.wiring
    w.signed.trust = trust
    payload.update(status="diagnostic", artifacts={"protected_source": hashlib.sha256(SOURCE).hexdigest()})

    def use_diagnostic_envelope(manifest):
        manifest["trust"]["public_keys"] = {kind: trust.public_keys[kind].hex()}
        manifest["receipts"] = {kind: w.signed.sign(kind, payload)}

    providers = dict(w.signed.binding.providers)
    if sample_case == "missing_risk":
        providers["risk_limits"] = lambda: None
    if sample_case == "unavailable":
        monkeypatch.setattr(diagnostic_bridge, "make_collector", Mock(side_effect=RuntimeError("private detail")))
    protected.write(change=use_diagnostic_envelope)
    monkeypatch.setattr(canonical, "compose_authenticated_kraken_collector_sources",
                        lambda **kwargs: providers)
    assert root.register_from_protected_root() == "protected_startup_recovery_diagnostics_registered"
    with caplog.at_level("INFO", logger=startup.__name__):
        status = startup.install_from_canonical_startup(w.sources.manager, w.sources.strategy)
    assert attestation._COLLECTOR is None
    if sample_case == "unavailable":
        assert status == "recovery_diagnostics_unavailable"
        assert "status=observation_batch_unavailable" in caplog.text
        assert "KRAKEN_RECOVERY_OBSERVATION field=" not in caplog.text
        assert "private detail" not in caplog.text
    else:
        assert caplog.text.count("KRAKEN_RECOVERY_OBSERVATION field=") == 13
    if sample_case == "missing_risk":
        assert status == "recovery_diagnostics_incomplete"
        assert "field=risk_limits status=provider_result_invalid" in caplog.text
    if sample_case == "complete":
        assert status == "recovery_diagnostics_sampled"
        assert caplog.text.count("status=validated") == 13
    assert "authorizes_orders=true" not in caplog.text
    w.private_call.assert_not_called()


def test_offline_candidate_preflight_paths_and_pins_never_execute_private_source(protected):
    from scripts.protected_startup_candidate_preflight import inspect_candidate

    source = SOURCE + b'\nraise RuntimeError("private source must never execute during preflight")\n'
    protected.write(source=source)
    trust = protected.wiring.signed.trust
    binding_path = protected.directory / root.MANIFEST_NAME
    binding_sha = hashlib.sha256(binding_path.read_bytes()).hexdigest()
    source_sha = hashlib.sha256(source).hexdigest()
    args = (protected.directory, binding_sha, source_sha, trust.release_id, trust.image_sha256)
    assert inspect_candidate(*args) == "artifact_bytes_receipts_and_static_interfaces_verified"
    assert startup.startup_binding_registration_state() == "missing"
    assert attestation._COLLECTOR is None
    protected.bridge.build.assert_not_called()
    assert inspect_candidate(args[0], "0" * 64, *args[2:]) == "binding_differs_from_independent_pin"
    assert inspect_candidate(*args[:-1], "0" * 64) == "target_pin_mismatch"
    source_path = protected.directory / root.SOURCE_NAME
    source_path.chmod(0o600)
    source_path.write_bytes(SOURCE)
    assert inspect_candidate(*args) == "source_differs_from_independent_pin"


def test_offline_candidate_preflight_empty_binding_cannot_pass_with_empty_digest(protected):
    from scripts.protected_startup_candidate_preflight import inspect_candidate

    path = protected.directory / root.MANIFEST_NAME
    path.chmod(0o600)
    path.write_bytes(b"")
    trust = protected.wiring.signed.trust
    result = inspect_candidate(protected.directory, hashlib.sha256(b"").hexdigest(),
                               hashlib.sha256(SOURCE).hexdigest(), trust.release_id,
                               trust.image_sha256)
    assert result == "unsafe_file_metadata"
    assert startup.startup_binding_registration_state() == "missing"
