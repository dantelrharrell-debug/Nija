"""Operator-only, value-free profit-report configuration diagnostic.

Run within the authorized billing process's configuration context. It does
not read an evidence file, call a provider, write anything, or certify profit.
"""
from __future__ import annotations

import argparse
import hmac
import json
import os
import re
import stat
from collections.abc import Mapping
from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

_PERIOD = re.compile(r"[0-9]{4}-(?:0[1-9]|1[0-2])")
_MAX_EVIDENCE_BYTES = 8 * 1024 * 1024
_REPORTING_TIMEZONES = frozenset({"UTC", "America/Los_Angeles"})


def _valid_period(period: str) -> bool:
    return bool(_PERIOD.fullmatch(period)) and period[:4] != "0000" and period != "9999-12"


def _reporting_states(environ: Mapping[str, str], period: str, now: datetime) -> tuple[str, str]:
    """Check the same supported timezone and month boundary as the API."""
    name = environ.get("NIJA_PROFIT_REPORTING_TIMEZONE", "UTC").strip()
    if name not in _REPORTING_TIMEZONES:
        return "unsupported", "not_checked"
    try:
        zone = ZoneInfo(name)
        year, month = map(int, period.split("-"))
        close = datetime(year + (month == 12), month % 12 + 1, 1, tzinfo=zone)
        closed = now.astimezone(timezone.utc) >= close.astimezone(timezone.utc)
    except ZoneInfoNotFoundError:
        return "zone_data_unavailable", "not_checked"
    except (ValueError, OverflowError):
        return "supported", "boundary_unavailable"
    return "supported", "closed" if closed else "open"


def _key_state(value: str) -> str:
    if not value:
        return "missing"
    if not value.isascii():
        return "non_ascii"
    if len(value) < 32:
        return "below_minimum"
    return "present"


def _evidence_metadata(folder: str, period: str) -> tuple[str, str]:
    if not folder:
        return "missing", "not_checked"
    try:
        root = Path(folder).expanduser().resolve(strict=True)
        if not root.is_dir():
            return "not_directory", "not_checked"
    except FileNotFoundError:
        return "not_found", "not_checked"
    except (OSError, RuntimeError, ValueError):
        return "not_accessible", "not_checked"

    path = root / (period + ".json")
    try:
        item = path.lstat()
        if not stat.S_ISREG(item.st_mode):
            return "present", "not_regular_file"
        if item.st_size > _MAX_EVIDENCE_BYTES:
            return "present", "above_size_limit"
        if not os.access(path, os.R_OK):
            return "present", "not_readable"
        return "present", "readable_metadata_only"
    except FileNotFoundError:
        return "present", "not_found"
    except (OSError, RuntimeError, ValueError):
        return "present", "not_accessible"


def preflight(
    environ: Mapping[str, str], period: str, *, now: datetime | None = None
) -> dict[str, str | bool]:
    """Return fixed statuses only, without printing values, paths or evidence."""
    if not _valid_period(period):
        raise ValueError("period must be YYYY-MM")
    token = environ.get("NIJA_PROFIT_DASHBOARD_TOKEN", "").strip()
    signing = environ.get("NIJA_PROFIT_EVIDENCE_HMAC_KEY", "").strip()
    folder = environ.get("NIJA_PROFIT_EVIDENCE_DIR", "").strip()
    token_state, signing_state = _key_state(token), _key_state(signing)
    distinct = "not_checked"
    if token_state == signing_state == "present":
        distinct = "matching" if hmac.compare_digest(token, signing) else "distinct"
    zone_state, closure = _reporting_states(environ, period, now or datetime.now(timezone.utc))
    directory, evidence = _evidence_metadata(folder, period)
    return {
        "reporting_timezone": zone_state,
        "period_closure": closure,
        "dashboard_token": token_state,
        "evidence_signing_key": signing_state,
        "key_separation": distinct,
        "evidence_directory": directory,
        "period_file": evidence,
        "financial_certification": False,
    }


def main() -> None:
    """Print one value-free JSON object for an explicitly named accounting month."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--period", required=True, metavar="YYYY-MM")
    args = parser.parse_args()
    if not _valid_period(args.period):
        parser.error("--period must be YYYY-MM")
    print(json.dumps(preflight(os.environ, args.period), sort_keys=True))


if __name__ == "__main__":
    main()
