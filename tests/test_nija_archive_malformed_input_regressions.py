"""Additional synthetic regressions without changing the historical reviewed tests."""
import csv
import hashlib
import json
from pathlib import Path
import subprocess
import sys

import pytest

from scripts import nija_offline_archive_reconciliation_audit_v460 as audit
from test_nija_offline_archive_reconciliation_audit_v460 import _fixture


@pytest.mark.parametrize("row", [
    "1,EXIT-1,XXBTZUSD,sell,MATCH,MATCH,MATCH",
    '1,"EXIT-1,XXBTZUSD,sell,MATCH,MATCH,MATCH,NOT_VERIFIED,NOT_VERIFIED,NOT_VERIFIED',
    "1, EXIT-1,XXBTZUSD,sell,MATCH,MATCH,MATCH,NOT_VERIFIED,NOT_VERIFIED,NOT_VERIFIED",
])
def test_malformed_or_nonexact_crosswalk_fails_closed(tmp_path, row):
    archive, crosswalk, digest = _fixture(tmp_path)
    crosswalk.write_text(",".join(audit.REQUIRED_CSV) + "\n" + row + "\n")
    with pytest.raises((ValueError, csv.Error)):
        audit.audit(archive, crosswalk, digest)
    run = subprocess.run(
        [sys.executable, "-S", str(Path(audit.__file__).resolve()),
         "--archive", str(archive), "--crosswalk", str(crosswalk),
         "--expected-archive-sha256", digest],
        capture_output=True, text=True,
    )
    assert run.returncode == 2
    assert not run.stderr
    assert json.loads(run.stdout)["live_trading_authorized"] is False


def test_truncated_gzip_fails_with_redacted_report(tmp_path):
    archive, crosswalk, _ = _fixture(tmp_path)
    archive.write_bytes(archive.read_bytes()[:-8])
    digest = hashlib.sha256(archive.read_bytes()).hexdigest()
    run = subprocess.run(
        [sys.executable, "-S", str(Path(audit.__file__).resolve()),
         "--archive", str(archive), "--crosswalk", str(crosswalk),
         "--expected-archive-sha256", digest],
        capture_output=True, text=True,
    )
    assert run.returncode == 2
    assert not run.stderr
    assert json.loads(run.stdout)["status"] == "FAILED_CLOSED"
