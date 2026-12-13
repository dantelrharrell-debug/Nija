#!/bin/sh
# Run each bot/tests file in its own process (deterministic; avoids order-dependent
# pollution from import-time hooks and module-level patches). Usage:
#   scripts/run_bot_tests_isolated.sh [python-executable] [file-glob-regex]
# Exit code is non-zero if any file fails. Test-only helper; no network needed.
PY="${1:-python3}"
PAT="${2:-nonce|writer|emergency|authority|killswitch|kill_switch|terminal|durable_recovery|heartbeat|stop}"
fail=0
for f in $(ls bot/tests | grep -E "$PAT" | grep '\.py$'); do
  out=$("$PY" -B -m pytest -q -p no:cacheprovider "bot/tests/$f" 2>&1 | tail -1)
  case "$out" in
    *failed*|*error*) echo "FAIL $f: $out"; fail=1 ;;
    *) echo "ok   $f: $out" ;;
  esac
done
exit $fail
