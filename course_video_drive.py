"""Opt-in Google Drive verified-head reader for the isolated Foundations sandbox."""

import hashlib
import hmac
import json
import os
import re
from io import BytesIO
from threading import BoundedSemaphore
from time import monotonic

import requests
from flask import Response, request
from werkzeug.wsgi import wrap_file

from course_video_object import video_range_header

_SERVICE_ID = "srv-dbc4oe5g1s2s73925fb0"
_IDENTIFIER = re.compile(r"[A-Za-z0-9_-]{1,256}")
_API = "https://www.googleapis.com/drive/v3/files"
_OAUTH_ENDPOINT = "https://oauth2.googleapis.com/token"
_SCOPE = "https://www.googleapis.com/auth/drive.readonly"
_READER_CONFIG_PATH = "/etc/secrets/.nija-course-drive-reader.json"
_MAX_BYTES = 4 * 1024 * 1024
_SLOT = BoundedSemaphore(1)


class DriveTemporaryError(ValueError):
    """The private origin is temporarily unable to serve a verified revision."""


class DriveSource:
    """Fetch and verify a small, explicitly pinned revision before serving bytes."""

    @staticmethod
    def valid_entry(entry):
        return (all(isinstance(entry.get(key), str) and _IDENTIFIER.fullmatch(entry[key])
                    for key in ("file_id", "revision_id"))
                and type(entry.get("size_bytes")) is int
                and 1 <= entry["size_bytes"] <= _MAX_BYTES)

    @staticmethod
    def _session():
        try:
            from google.auth.exceptions import GoogleAuthError
            from google.auth.transport.requests import AuthorizedSession
            from google.oauth2 import service_account
        except ImportError:
            raise ValueError("drive_auth_not_installed") from None
        with open(_READER_CONFIG_PATH, encoding="utf-8") as file:
            data = json.loads(file.read(16385))
        if (not isinstance(data, dict) or data.get("type") != "service_account"
                or data.get("token_uri") != _OAUTH_ENDPOINT):
            raise ValueError("drive_auth_configuration_invalid")
        try:
            credentials = service_account.Credentials.from_service_account_info(data, scopes=[_SCOPE])
        except (GoogleAuthError, ValueError):
            raise ValueError("drive_auth_configuration_invalid") from None

        class ReaderSession(AuthorizedSession):
            def request(self, *args, **kwargs):
                try:
                    return super().request(*args, **kwargs)
                except GoogleAuthError:
                    raise ValueError("drive_auth_unavailable") from None

        return ReaderSession(credentials, refresh_timeout=8, max_refresh_attempts=0)

    def _verified(self, entry):
        if not self.valid_entry(entry):
            raise ValueError("drive_revision_configuration_invalid")
        url = f"{_API}/{entry['file_id']}"
        settings = dict(allow_redirects=False, timeout=(3, 8), stream=True)
        size = entry["size_bytes"]
        deadline = monotonic() + 30
        try:
            with self._session() as session:
                version = self._checked_head(session, url, settings, entry, deadline)
                payload = bytearray()
                digest = hashlib.sha256()
                with session.get(url, params={"alt": "media"}, headers={"Accept-Encoding": "identity"},
                                 **settings) as media:
                    self._check_status(media)
                    length = media.headers.get("Content-Length")
                    if length is not None and length != str(size):
                        raise ValueError("drive_revision_size_mismatch")
                    for chunk in media.iter_content(65536):
                        if monotonic() >= deadline:
                            raise DriveTemporaryError("drive_revision_fetch_timeout")
                        if len(payload) + len(chunk) > size:
                            raise ValueError("drive_revision_size_mismatch")
                        digest.update(chunk)
                        payload.extend(chunk)
                if len(payload) != size or not hmac.compare_digest(digest.hexdigest(), entry["sha256"]):
                    raise ValueError("drive_revision_integrity_mismatch")
                if self._checked_head(session, url, settings, entry, deadline) != version:
                    raise ValueError("drive_file_changed_during_fetch")
                return payload
        except (requests.ConnectionError, requests.Timeout):
            raise DriveTemporaryError("drive_revision_temporarily_unavailable") from None
        except requests.RequestException:
            raise ValueError("drive_revision_unavailable") from None

    def _checked_head(self, session, url, settings, entry, deadline):
        fields = "id,headRevisionId,version,mimeType,size,trashed,capabilities(canDownload)"
        with session.get(url, params={"fields": fields}, **settings) as metadata:
            self._check_status(metadata)
            raw = bytearray()
            for chunk in metadata.iter_content(4096):
                if monotonic() >= deadline:
                    raise DriveTemporaryError("drive_revision_fetch_timeout")
                if len(raw) + len(chunk) > 4096:
                    raise ValueError("drive_revision_metadata_invalid")
                raw.extend(chunk)
            data = json.loads(raw)
        if not isinstance(data, dict):
            raise ValueError("drive_revision_metadata_invalid")
        version, capabilities = data.get("version"), data.get("capabilities")
        if (data.get("id") != entry["file_id"] or data.get("headRevisionId") != entry["revision_id"]
                or data.get("mimeType") != "video/mp4" or data.get("size") != str(entry["size_bytes"])
                or data.get("trashed") is not False or not isinstance(capabilities, dict)
                or capabilities.get("canDownload") is not True or not isinstance(version, str)
                or not version.isascii() or not version.isdecimal()):
            raise ValueError("drive_revision_metadata_invalid")
        return version

    @staticmethod
    def _check_status(reply):
        if reply.status_code in (429, 500, 502, 503, 504):
            raise DriveTemporaryError("drive_revision_temporarily_unavailable")
        if reply.status_code != 200:
            raise ValueError("drive_revision_unavailable")

    def verify(self, entry):
        self._verified(entry)

    def response(self, entry):
        if not _SLOT.acquire(blocking=False):
            return self._unavailable()
        try:
            data = self._verified(entry)
        except DriveTemporaryError:
            return self._unavailable()
        finally:
            _SLOT.release()
        media = BytesIO(data)
        response = Response(wrap_file(request.environ, media), mimetype="video/mp4", direct_passthrough=True)
        response.content_length = len(data)
        response.headers.update({"Cache-Control": "private, no-store", "Accept-Ranges": "bytes",
                                 "Content-Disposition": "inline"})
        try:
            environ = request.environ.copy()
            value = video_range_header(len(data))
            if value is None:
                environ.pop("HTTP_RANGE", None)
            else:
                environ["HTTP_RANGE"] = value
            return response.make_conditional(environ, accept_ranges=True, complete_length=len(data))
        except BaseException:
            media.close()
            raise

    @staticmethod
    def _unavailable():
        return Response(status=503, headers={"Retry-After": "1", "Cache-Control": "private, no-store"})


def drive_catalog_source():
    if (os.getenv("RENDER_SERVICE_ID") == _SERVICE_ID
            and os.getenv("NIJA_COURSE_SANDBOX_MODE") == "true"
            and os.getenv("NIJA_COURSE_DRIVE_TEST_ONLY") == "true"):
        return DriveSource()
    return None
