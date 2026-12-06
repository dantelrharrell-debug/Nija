"""Require complete pinned GuardDog coverage; export identifiers, never payloads."""
from __future__ import annotations

import json
import os
from pathlib import Path
import re
import stat
import sys

NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}\Z")
RULE = re.compile(r"[a-z][a-z0-9_-]{0,127}\Z")
MAX_REPORT_BYTES = 16 * 1024 * 1024
# Distinct status for a complete, finding-free report whose only analyzer
# errors are registry throttling or network timeouts; the workflow may retry it.
RETRYABLE = 75
TRANSIENT_ERROR = re.compile(
    r"\b(?:429|502|503|504)\b|too many requests|rate.?limit|timed?.?out|"
    r"temporar(?:y|ily)|connection (?:reset|aborted)|remote end closed",
    re.IGNORECASE,
)
PIN = re.compile(r"([A-Za-z0-9][A-Za-z0-9._-]*)(?:\[[A-Za-z0-9_,.-]+\])?"
                 r"==([A-Za-z0-9][A-Za-z0-9.!+_-]*)\Z")


def _final(status: int) -> int:
    """Never let a scanner exit status collide with the retry status."""
    return 2 if status == RETRYABLE else status


def _unique(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate_json_key")
        result[key] = value
    return result


def _name(value):
    if not isinstance(value, str) or not NAME.fullmatch(value):
        raise ValueError("invalid_package_name")
    return re.sub(r"[-_.]+", "-", value).lower()


def required_packages(path: Path) -> dict[str, str]:
    """Read only unconditional exact pins; unsupported syntax denies coverage."""
    expected = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.split("#", 1)[0].strip()
        if not line:
            continue
        match = PIN.fullmatch(line)
        if not match:
            raise ValueError("unsupported_requirement")
        name, version = _name(match[1]), match[2]
        if name in expected:
            raise ValueError("duplicate_requirement")
        expected[name] = version
    if not expected:
        raise ValueError("empty_requirements")
    return expected


def _read_report(path: Path):
    # Validate the same descriptor we parse. Keep the actual read bounded
    # independently of stat, in case a scanner is still writing the result.
    if path.is_symlink():
        raise ValueError("unsafe_report")
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    fd = os.open(path, flags)
    try:
        metadata = os.fstat(fd)
        if not stat.S_ISREG(metadata.st_mode):
            raise ValueError("unsafe_report")
        if metadata.st_size > MAX_REPORT_BYTES:
            raise ValueError("oversized_report")
        with os.fdopen(fd, "rb", closefd=False) as report:
            payload = report.read(MAX_REPORT_BYTES + 1)
        if len(payload) > MAX_REPORT_BYTES:
            raise ValueError("oversized_report")
    finally:
        os.close(fd)
    return json.loads(payload.decode("utf-8"), object_pairs_hook=_unique)


def _transient_only(failures: dict) -> bool:
    return bool(failures) and all(
        isinstance(message, str) and TRANSIENT_ERROR.search(message)
        for message in failures.values()
    )


def _summary(result: dict) -> tuple[int, int, list[str]]:
    count, failures = result.get("issues"), result.get("errors")
    rules, risks = result.get("results"), result.get("risks", [])
    if (type(count) is not int or count < 0 or not isinstance(failures, dict)
            or not isinstance(rules, dict) or not isinstance(risks, list)
            or any(not RULE.fullmatch(key) for key in rules)
            or any(value is not None and type(value) not in (str, list, dict)
                   for value in rules.values())):
        raise ValueError("invalid_package_summary")
    active = sorted(key for key, value in rules.items() if value)
    if not count and (active or risks):
        raise ValueError("inconsistent_package_summary")
    return count, len(failures), active


def check_wheel_report(path: Path, scanner_status: int, wheel: Path) -> int:
    """Require a result for the selected wheel and deny analyzer errors."""
    if type(scanner_status) is not int or not 0 <= scanner_status <= 255:
        return 2
    try:
        data = _read_report(path)
        if (not isinstance(data, dict) or data.get("package") != str(wheel)
                or not data.get("results") or "risks" not in data):
            raise ValueError("invalid_wheel_report")
        issues, errors, active = _summary(data)
    except (OSError, ValueError, TypeError, RecursionError):
        print("GuardDog: missing or invalid exact-wheel result; scan denied.")
        return _final(scanner_status) or 2
    print(f"GuardDog wheel findings={issues} error_entries={errors} "
          f"scanner_exit={scanner_status} rules={','.join(active)}")
    return _final(scanner_status) or (1 if issues else 2 if errors else 0)


def check_report(path: Path, scanner_status: int, requirements: Path) -> int:
    """Deny missing/wrong packages, findings, scanner errors and malformed data."""
    try:
        if type(scanner_status) is not int or not 0 <= scanner_status <= 255:
            raise ValueError("invalid_status")
        expected = required_packages(requirements)
        rows = _read_report(path)
        if not isinstance(rows, list) or not rows:
            raise ValueError("missing_package_results")
        issues = errors = 0
        transient = True
        unscanned = 0
        observed = set()
        summaries = []
        for row in rows:
            if not isinstance(row, dict):
                raise ValueError("invalid_package_result")
            name = _name(row.get("dependency"))
            if (name in observed or name not in expected
                    or row.get("version") != expected[name]):
                raise ValueError("unexpected_package_or_version")
            observed.add(name)
            result = row.get("result")
            if (isinstance(result, dict) and "package_version" not in result
                    and result.get("issues") == 0 and set(result) <= {"issues", "errors"}
                    and isinstance(result.get("errors"), dict)
                    and _transient_only(result["errors"])):
                # Registry throttling before analysis (e.g. download-package
                # 429): the package was not scanned, so success is impossible.
                errors += len(result["errors"])
                unscanned += 1
                continue
            if (not isinstance(result, dict)
                    or result.get("package_version") != expected[name]):
                raise ValueError("invalid_package_result")
            count, failures, active = _summary(result)
            if failures and not _transient_only(result["errors"]):
                transient = False
            issues += count
            errors += failures
            if count or failures:
                summaries.append((name, count, failures, active))
        if observed != set(expected):
            raise ValueError("incomplete_package_coverage")
    except (OSError, ValueError, TypeError, RecursionError):
        print("GuardDog: missing, incomplete or invalid report; scan denied.")
        return _final(scanner_status) if type(scanner_status) is int and 0 < scanner_status <= 255 else 2
    print(f"GuardDog: packages={len(rows)} findings={issues} "
          f"error_entries={errors} unscanned={unscanned} scanner_exit={scanner_status}")
    for name, count, failures, active in summaries:
        print(f"GuardDog package={name} findings={count} error_entries={failures} "
              f"rules={','.join(active)}")
    if issues:
        return _final(scanner_status) or 1
    if errors and transient:
        print("GuardDog: only transient registry/network errors; retry permitted.")
        return RETRYABLE
    if scanner_status:
        return _final(scanner_status)
    return 2 if errors else 0


if __name__ == "__main__":
    if len(sys.argv) == 5 and sys.argv[1] == "--wheel" and sys.argv[3].isdigit():
        raise SystemExit(check_wheel_report(Path(sys.argv[2]), int(sys.argv[3]), Path(sys.argv[4])))
    if len(sys.argv) != 4 or not sys.argv[2].isdigit():
        print("GuardDog: report path, scanner status and requirements required; scan denied.")
        raise SystemExit(2)
    raise SystemExit(check_report(Path(sys.argv[1]), int(sys.argv[2]), Path(sys.argv[3])))
