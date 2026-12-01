# CI may override this registry without changing the production base image.
ARG PYTHON_BASE=python:3.11.18-slim-trixie@sha256:139bddfb66e90ab739a881d4ce70cd49c22f57837463fba3cd59639091313df1

# Git is needed only for the source-checkout fallback when baking release metadata.
FROM ${PYTHON_BASE} AS release-metadata
RUN apt-get update && apt-get install -y --no-install-recommends git && rm -rf /var/lib/apt/lists/*
WORKDIR /app
COPY . .
ARG GIT_BRANCH=""
ARG GIT_COMMIT=""
ARG RENDER_GIT_BRANCH=""
ARG RENDER_GIT_COMMIT=""
ARG RENDER_SERVICE_ID=""
ARG RENDER_SERVICE_NAME=""
ARG RAILWAY_GIT_BRANCH=""
ARG RAILWAY_GIT_COMMIT_SHA=""
ARG RAILWAY_DEPLOYMENT_ID=""
ARG RAILWAY_ENVIRONMENT_NAME=""
ARG BUILD_TIMESTAMP=""
RUN ./inject_git_metadata.sh

FROM ${PYTHON_BASE}

RUN apt-get update && apt-get upgrade -y && apt-get install -y --no-install-recommends redis-tools && \
    rm -rf /var/lib/apt/lists/* && ! command -v git
RUN groupadd -r nija && useradd -r -g nija -u 1000 nija
# Render runtime Secret Files are mounted with group 1000 access. Keep the
# non-root trading process and grant only that supplementary group.
RUN (getent group 1000 >/dev/null || groupadd --gid 1000 render-secrets) && \
    usermod -a -G 1000 nija && \
    id -G nija | tr ' ' '\n' | grep -qx 1000
WORKDIR /app
COPY requirements.txt .
# PyPI/CDN 5xx responses are transient infrastructure failures, not dependency
# resolution failures. Retry the exact locked requirements with bounded
# exponential backoff while keeping the official index and TLS verification.
RUN set -eu; \
    attempt=1; \
    while [ "$attempt" -le 4 ]; do \
        if pip install --disable-pip-version-check --no-cache-dir --retries 10 --timeout 30 --report /opt/nija-pip-install.json -r requirements.txt; then \
            break; \
        fi; \
        if [ "$attempt" -eq 4 ]; then \
            echo "pip install failed after $attempt attempts" >&2; \
            exit 1; \
        fi; \
        sleep_seconds=$((attempt * 5)); \
        echo "pip install attempt $attempt failed; retrying in ${sleep_seconds}s" >&2; \
        sleep "$sleep_seconds"; \
        attempt=$((attempt + 1)); \
    done
COPY scripts/ scripts/
COPY . .
RUN python -S /app/scripts/install_sitecustomize_defer_guard.py && \
    python -S /app/apply_bot_package_defer_fix.py && \
    python -S /app/scripts/apply_startup_handoff_fix.py && \
    python -S /app/scripts/apply_canonical_launcher_v26.py && \
    python -S /app/scripts/apply_writer_generation_handoff_v45.py && \
    python -S /app/scripts/apply_render_signal_forwarding_v262.py && \
    bash -n /app/start.sh && \
    bash -n /app/scripts/credential_diagnostics.sh && \
    bash -n /app/scripts/kraken_credential_aliases.sh && \
    bash -n /app/scripts/production_bootstrap.sh && \
    bash -n /app/scripts/render_entrypoint.sh
RUN NIJA_DEFER_RUNTIME_SITE_HOOKS=1 python -S -m py_compile \
        /app/main.py \
        /app/bot.py \
        /app/bot/bot.py \
        /app/bot/bot_main.py \
        /app/bot/canonical_broker_bootstrap_handoff_patch.py \
        /app/bot/canonical_broker_main_entry_guard_v20.py \
        /app/bot/canonical_broker_prebootstrap_v22.py \
        /app/bot/canonical_broker_startup_convergence_v24.py \
        /app/bot/live_broker_profit_exit_convergence_v25.py \
        /app/bot/live_engine_profit_exit_convergence_v25.py \
        /app/bot/kraken_connection_convergence_v44_patch.py \
        /app/bot/kraken_all_account_supervision_v86.py \
        /app/bot/stalled_writer_release_guard_v22.py \
        /app/bot/writer_generation_handoff_v45_patch.py \
        /app/apply_bot_package_defer_fix.py \
        /app/scripts/install_sitecustomize_defer_guard.py \
        /app/scripts/apply_startup_handoff_fix.py \
        /app/scripts/apply_canonical_launcher_v26.py \
        /app/scripts/apply_writer_generation_handoff_v45.py \
        /app/scripts/apply_render_signal_forwarding_v262.py \
        /app/scripts/canonical_runtime_launcher_v26.py \
        /app/scripts/render_memory_pressure_guard.py \
        /app/scripts/public_market_observer_v428.py \
        /app/scripts/runtime_entrypoint_attestation.py \
        /app/render_liveness_server.py \
        /app/render_readiness_state_bridge.py \
        /app/prebot_writer_authority_bootstrap.py \
        /app/prebot_writer_authority_fail_closed.py \
        /app/source_runtime_guard_bootstrap.py \
        /app/runtime_patch_idempotence_guard.py \
        /app/account_capital_isolation_v4_patch.py \
        /app/coinbase_authenticated_connect_recovery_patch.py \
        /app/coinbase_connect_recursion_terminal_guard.py \
        /app/scan_symbol_sanitizer_patch.py \
        /app/kraken_equity_freshness_v3_patch.py \
        /app/critical_runtime_repairs_v6.py \
        /app/critical_runtime_repairs_v7.py \
        /app/critical_runtime_repairs_v8.py \
        /app/critical_runtime_repairs_v9.py \
        /app/critical_runtime_repairs_v10.py \
        /app/runtime_convergence_v15_patch.py \
        /app/preactivation_readiness_convergence_v16_patch.py \
        /app/exit_protection_assurance_patch.py \
        /app/venue_readiness_execution_repair_patch.py \
        /app/secondary_venue_activation_patch.py \
        /app/secondary_venue_connect_semantics_repair.py \
        /app/secondary_venue_runtime_diagnostics.py \
        /app/secondary_venue_strict_readiness_patch.py \
        /app/profit_first_loss_prevention_patch.py \
        /app/bot/activation_pending_commit_monitor_patch.py \
        /app/bot/writer_lock_release_guard.py \
        /app/bot/global_runtime_startup_guards.py \
        /app/bot/scan_wrapper_hard_clamp_patch.py \
        /app/bot/kraken_verified_cost_basis_recovery_patch.py \
        /app/bot/position_cost_basis_entry_lock_patch.py \
        /app/bot/phase3_execution_handoff_repair_patch.py \
        /app/bot/live_entry_completion_repair_patch.py \
        /app/bot/phase3_admission_trace_repair_patch.py \
        /app/bot/final_account_router_exit_convergence_patch.py \
        /app/bot/daily_gain_profit_harvest_patch.py \
        /app/bot/kraken_tpe_min_notional_allocation_patch.py \
        /app/bot/runtime_guard_audit_patch.py \
        /app/import_hook_recursion_shield_patch.py \
        /app/disconnected_broker_execution_guard_patch.py \
        /app/scripts/three_venue_config_check.py

RUN NIJA_DEFER_RUNTIME_SITE_HOOKS=1 python -S -c "import pathlib, sysconfig; root = pathlib.Path(sysconfig.get_paths()['purelib']); prefix = '/app\n'; guard = 'import os; os.environ.get(\"NIJA_DEFER_RUNTIME_SITE_HOOKS\", \"0\") != \"1\" and '; p0 = root / '000_nija_prebot_writer_authority.pth'; p0.write_text(prefix + guard + '__import__(\"prebot_writer_authority_fail_closed\").install(defer_if_render=True)\n', encoding='utf-8'); p1 = root / 'nija_import_hook_recursion_shield.pth'; p1.write_text(prefix + guard + '__import__(\"import_hook_recursion_shield_patch\").install_import_hook()\n', encoding='utf-8'); p2 = root / 'nija_disconnected_broker_execution_guard.pth'; p2.write_text(prefix + guard + '__import__(\"disconnected_broker_execution_guard_patch\").install_import_hook()\n', encoding='utf-8'); p3 = root / 'nija_secondary_venue_connect_semantics.pth'; p3.write_text(prefix + guard + '__import__(\"secondary_venue_connect_semantics_repair\")\n', encoding='utf-8'); p4 = root / '0001_nija_secondary_venue_runtime_diagnostics.pth'; p4.write_text(prefix + guard + '__import__(\"secondary_venue_runtime_diagnostics\")\n', encoding='utf-8'); p5 = root / '0002_nija_profit_first_loss_prevention.pth'; p5.write_text(prefix + guard + '__import__(\"profit_first_loss_prevention_patch\").install_import_hook()\n', encoding='utf-8'); p6 = root / '0003_nija_runtime_patch_idempotence.pth'; p6.write_text(prefix + guard + '__import__(\"runtime_patch_idempotence_guard\").install()\n', encoding='utf-8'); p7 = root / '0004_nija_account_capital_isolation.pth'; p7.write_text(prefix + guard + '__import__(\"account_capital_isolation_v4_patch\").install()\n', encoding='utf-8'); p8 = root / '0005_nija_coinbase_connect_terminal.pth'; p8.write_text(prefix + guard + '__import__(\"coinbase_connect_recursion_terminal_guard\").install()\n', encoding='utf-8'); p9 = root / '0006_nija_scan_symbol_sanitizer.pth'; p9.write_text(prefix + guard + '__import__(\"scan_symbol_sanitizer_patch\").install()\n', encoding='utf-8'); p10 = root / '0007_nija_kraken_equity_freshness.pth'; p10.write_text(prefix + guard + '__import__(\"kraken_equity_freshness_v3_patch\").install()\n', encoding='utf-8'); p11 = root / '0008_nija_critical_runtime_repairs_v9.pth'; p11.write_text(prefix + guard + '__import__(\"critical_runtime_repairs_v9\").install()\n', encoding='utf-8'); p12 = root / '0009_nija_critical_runtime_repairs_v10.pth'; p12.write_text(prefix + guard + '__import__(\"critical_runtime_repairs_v10\").install()\n', encoding='utf-8'); p13 = root / '0010_nija_exit_protection_assurance.pth'; p13.write_text(prefix + guard + '__import__(\"exit_protection_assurance_patch\").install_import_hook()\n', encoding='utf-8'); p14 = root / '0011_nija_runtime_convergence_v15.pth'; p14.write_text(prefix + guard + '__import__(\"runtime_convergence_v15_patch\").install()\n', encoding='utf-8'); assert all(p.is_file() for p in (p0,p1,p2,p3,p4,p5,p6,p7,p8,p9,p10,p11,p12,p13,p14))"
RUN python -S -c "import pathlib; required = [pathlib.Path('/app/apply_bot_package_defer_fix.py'), pathlib.Path('/app/prebot_writer_authority_fail_closed.py'), pathlib.Path('/app/import_hook_recursion_shield_patch.py'), pathlib.Path('/app/disconnected_broker_execution_guard_patch.py'), pathlib.Path('/app/secondary_venue_connect_semantics_repair.py'), pathlib.Path('/app/secondary_venue_runtime_diagnostics.py'), pathlib.Path('/app/profit_first_loss_prevention_patch.py'), pathlib.Path('/app/runtime_patch_idempotence_guard.py'), pathlib.Path('/app/account_capital_isolation_v4_patch.py'), pathlib.Path('/app/coinbase_authenticated_connect_recovery_patch.py'), pathlib.Path('/app/coinbase_connect_recursion_terminal_guard.py'), pathlib.Path('/app/scan_symbol_sanitizer_patch.py'), pathlib.Path('/app/kraken_equity_freshness_v3_patch.py'), pathlib.Path('/app/critical_runtime_repairs_v6.py'), pathlib.Path('/app/critical_runtime_repairs_v7.py'), pathlib.Path('/app/critical_runtime_repairs_v8.py'), pathlib.Path('/app/critical_runtime_repairs_v9.py'), pathlib.Path('/app/critical_runtime_repairs_v10.py'), pathlib.Path('/app/runtime_convergence_v15_patch.py'), pathlib.Path('/app/preactivation_readiness_convergence_v16_patch.py'), pathlib.Path('/app/exit_protection_assurance_patch.py'), pathlib.Path('/app/bot/canonical_broker_bootstrap_handoff_patch.py'), pathlib.Path('/app/bot/canonical_broker_main_entry_guard_v20.py'), pathlib.Path('/app/bot/canonical_broker_prebootstrap_v22.py'), pathlib.Path('/app/bot/canonical_broker_startup_convergence_v24.py'), pathlib.Path('/app/bot/live_broker_profit_exit_convergence_v25.py'), pathlib.Path('/app/bot/live_engine_profit_exit_convergence_v25.py'), pathlib.Path('/app/bot/stalled_writer_release_guard_v22.py'), pathlib.Path('/app/bot/writer_generation_handoff_v45_patch.py'), pathlib.Path('/app/scripts/apply_writer_generation_handoff_v45.py'), pathlib.Path('/app/scripts/apply_render_signal_forwarding_v262.py'), pathlib.Path('/app/scripts/runtime_entrypoint_attestation.py'), pathlib.Path('/app/bot/position_cost_basis_entry_lock_patch.py'), pathlib.Path('/app/bot/phase3_execution_handoff_repair_patch.py'), pathlib.Path('/app/bot/live_entry_completion_repair_patch.py'), pathlib.Path('/app/bot/phase3_admission_trace_repair_patch.py'), pathlib.Path('/app/bot/final_account_router_exit_convergence_patch.py')]; missing = [str(p) for p in required if not p.is_file()]; assert not missing, 'missing runtime modules: ' + ', '.join(missing); print('NIJA_BUILD_MODULE_PRESENCE_OK')"
RUN NIJA_DEFER_RUNTIME_SITE_HOOKS=1 python -S -m py_compile \
        /app/scripts/nija_trade_ledger_snapshot_v436.py \
        /app/scripts/nija_ledger_evidence_v438.py \
        /app/scripts/nija_offline_kraken_csv_audit_v440.py \
        /app/scripts/nija_kraken_readonly_history_collector_v441.py \
        /app/scripts/nija_kraken_failure_receipt_triage_v464.py \
        /app/bot/kraken_live_history_recovery.py \
        /app/bot/durable_recovery_state.py \
        /app/scripts/nija_state_store_persistence_audit_v441.py \
        /app/scripts/nija_account_state_offhost_evidence_v449.py \
        /app/scripts/nija_legacy_global_state_evidence_v462.py \
        /app/scripts/nija_account_state_diagnostics.py && \
    test -s /app/scripts/nija_trade_ledger_snapshot_v436.py && \
    test -s /app/scripts/nija_ledger_evidence_v438.py && \
    test -s /app/scripts/nija_offline_kraken_csv_audit_v440.py && \
    test -s /app/scripts/nija_kraken_failure_receipt_triage_v464.py && \
    test -s /app/scripts/nija_state_store_persistence_audit_v441.py && \
    test -s /app/scripts/nija_account_state_offhost_evidence_v449.py && \
    test -s /app/scripts/nija_legacy_global_state_evidence_v462.py && \
    test -s /app/scripts/nija_account_state_diagnostics.py
# Import the recovery dependency chain without starting the bot package or a broker.
RUN NIJA_DEFER_RUNTIME_SITE_HOOKS=1 python -S -c "import importlib, sys, types; package = types.ModuleType('bot'); package.__path__ = ['/app/bot']; sys.modules['bot'] = package; recovery = importlib.import_module('bot.kraken_live_history_recovery'); assert callable(recovery.collect_requested_history), 'missing read-only history entrypoint'; print('NIJA_READONLY_HISTORY_IMPORT_OK')"

RUN NIJA_DEFER_RUNTIME_SITE_HOOKS=1 GIT_BRANCH=build-attestation GIT_COMMIT=build-attestation DRY_RUN_MODE=true python -S /app/scripts/runtime_entrypoint_attestation.py

RUN test -f /app/scripts/nija_trade_ledger_snapshot_v436.py && \
    test -f /app/scripts/public_market_observer_v428.py && \
    test -f /app/scripts/redis_connectivity_check.sh && \
    test -f /app/scripts/credential_diagnostics.sh && \
    test -f /app/scripts/kraken_credential_aliases.sh && \
    test -f /app/scripts/production_bootstrap.sh && \
    test -f /app/scripts/three_venue_config_check.py && \
    test -f /app/scripts/render_entrypoint.sh && \
    test -f /app/scripts/apply_canonical_launcher_v26.py && \
    test -f /app/scripts/apply_writer_generation_handoff_v45.py && \
    test -f /app/scripts/apply_render_signal_forwarding_v262.py && \
    test -f /app/scripts/canonical_runtime_launcher_v26.py && \
    test -f /app/scripts/render_memory_pressure_guard.py && \
    test -f /app/bot/writer_generation_handoff_v45_patch.py && \
    chmod +x /app/scripts/redis_connectivity_check.sh \
             /app/scripts/production_bootstrap.sh \
             /app/scripts/render_entrypoint.sh && \
    if [ -f /app/scripts/debug_startup_safe_mode.sh ]; then chmod +x /app/scripts/debug_startup_safe_mode.sh; fi
RUN if [ -d /app/scripts ]; then chmod +x /app/scripts/*.sh || true; fi

ARG GIT_BRANCH=""
ARG GIT_COMMIT=""
ARG BUILD_TIMESTAMP=""
ENV GIT_BRANCH=${GIT_BRANCH}
ENV GIT_COMMIT=${GIT_COMMIT}
ENV BUILD_TIMESTAMP=${BUILD_TIMESTAMP}
COPY --from=release-metadata /app/.env.build /app/.env.build
COPY --from=release-metadata /app/bot/version_info.py /app/bot/version_info.py
ENV CANDLELITE_CONFIG_DIR=/tmp/candlelite
RUN mkdir -p /app/cache /app/data /app/logs /tmp/candlelite && \
    chown -R nija:nija /app /tmp/candlelite
# Render requires a private ~/.ssh directory and a login shell for the
# non-root runtime user before account-level SSH public keys can authenticate.
# This changes image configuration only; never relocate trading state here.
RUN install -d -m 0700 -o nija -g nija /home/nija /home/nija/.ssh && \
    usermod --home /home/nija --shell /bin/bash nija && \
    test -x /bin/bash && \
    test "$(stat -c '%a' /home/nija/.ssh)" = '700'
USER nija
HEALTHCHECK --interval=30s --timeout=30s --start-period=300s --retries=5 \
    CMD python -S -c "import json,urllib.request; r=urllib.request.urlopen('http://127.0.0.1:5000/healthz',timeout=10); p=json.loads(r.read().decode('utf-8')); raise SystemExit(0 if r.status==200 and p.get('status')=='alive' else 1)"
CMD ["bash", "scripts/render_entrypoint.sh"]
