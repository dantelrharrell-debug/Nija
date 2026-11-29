"""Gunicorn access-log configuration must omit bearer claim credentials."""
from pathlib import Path
import runpy
from types import SimpleNamespace

from gunicorn.glogging import Logger


def test_course_claim_query_is_not_logged():
    config_path = Path(__file__).resolve().parents[1] / "gunicorn.conf.py"
    fmt = runpy.run_path(str(config_path))["access_log_format"]
    logger = object.__new__(Logger)
    request = SimpleNamespace(
        method="GET", path="/course-portal/claim",
        query="token=synthetic-claim-canary", uri="/course-portal/claim?token=synthetic-claim-canary",
        version=(1, 1), headers=[],
    )
    from datetime import timedelta
    response = SimpleNamespace(status="303 See Other", sent=0, headers=[])
    environ = {
        "REMOTE_ADDR": "127.0.0.1",
        "REQUEST_METHOD": request.method,
        "RAW_URI": request.uri,
        "PATH_INFO": request.path,
        "QUERY_STRING": request.query,
        "SERVER_PROTOCOL": "HTTP/1.1",
        "HTTP_REFERER": request.uri,
    }
    atoms = logger.atoms(response, request, environ, timedelta(milliseconds=1))
    message = fmt % atoms
    assert "synthetic-claim-canary" not in message
    assert "token=" not in message
    assert "/course-portal/claim" in message
    assert "303" in message
