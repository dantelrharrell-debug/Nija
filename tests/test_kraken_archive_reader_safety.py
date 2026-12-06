import sqlite3
from contextlib import closing
from unittest.mock import Mock

import pytest

from scripts.nija_offline_archive_reconciliation_audit_v460 import _configure_archive_reader


def test_archive_reader_disables_schema_trust_and_writes():
    with closing(sqlite3.connect(':memory:')) as db:
        _configure_archive_reader(db)
        assert db.execute('PRAGMA trusted_schema').fetchone() == (0,)
        assert db.execute('PRAGMA query_only').fetchone() == (1,)


def test_archive_reader_fails_closed_when_sqlite_lacks_configuration():
    db = Mock()
    db.execute.return_value.fetchone.return_value = None
    with pytest.raises(ValueError, match='cannot disable archive schema trust'):
        _configure_archive_reader(db)
