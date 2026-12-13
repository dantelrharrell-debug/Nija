#!/bin/sh
# Isolated pytest execution; retain complete logs and trust process exit status.
# Usage: scripts/run_bot_tests_isolated.sh [python-executable] [file-regex]
PY="${1:-python3}"
PAT="${2:-nonce|writer|emergency|authority|killswitch|kill_switch|terminal|durable_recovery|heartbeat|stop}"
umask 077
LOG_DIR=$(mktemp -d "${TMPDIR:-/tmp}/nija-isolated-tests.XXXXXXXX") || exit 2
printf 'Logs: %s\n' "$LOG_DIR"
fail=0
count=0
for path in bot/tests/*.py; do
  [ -f "$path" ] || continue
  f=${path##*/}
  printf '%s\n' "$f" | grep -Eq -- "$PAT"
  match=$?
  case "$match" in
    0) ;;
    1) continue ;;
    *) echo "Invalid selection regex" >&2; exit 2 ;;
  esac
  count=$((count + 1))
  log="$LOG_DIR/$f.log"
  "$PY" -B -m pytest -q -p no:cacheprovider --junitxml="$LOG_DIR/$f.xml" "$path" >"$log" 2>&1
  status=$?
  printf '%s\t%s\n' "$f" "$status" >>"$LOG_DIR/status.tsv" || exit 2
  if [ "$status" -eq 0 ]; then
    printf 'PASS %s (exit 0)\n' "$f"
  else
    printf 'FAIL %s (exit %s)\n' "$f" "$status"
    fail=1
  fi
  tail -n 1 "$log" || exit 2
done
if [ "$count" -eq 0 ]; then
  echo "No test files selected" >&2
  exit 2
fi
exit "$fail"
