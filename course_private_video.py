"""Opt-in private file streaming for the existing Foundations buyer portal."""

from __future__ import annotations

import hashlib
import hmac
import io
import json
import os
import re
import stat
from contextlib import ExitStack
from dataclasses import dataclass
from pathlib import Path
from threading import BoundedSemaphore

from flask import Response, request
from werkzeug.exceptions import RequestedRangeNotSatisfiable
from werkzeug.http import parse_range_header
from werkzeug.wsgi import wrap_file

_ID = re.compile(r"[a-z0-9][a-z0-9-]{0,47}\Z")
_SHA = re.compile(r"[a-f0-9]{64}\Z")
_FLAGS = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
_MANIFEST_LIMIT = 32 * 1024
_STAGED_LIMIT = 48 * 1024 * 1024
_STAGED_PARENT = Path("/var/data/foundations/.recovery")
_STAGED_NAME = re.compile(r"video-candidate-[0-9]{8}T[0-9]{6}Z-[a-f0-9]{10}\Z")
_STAGED_MODE = "NIJA_COURSE_SEALED_VIDEO_SNAPSHOT"
_STAGED_SLOT = BoundedSemaphore(1)


def _mount_is_readonly(fd):
    """Check the actual mount of an opened descriptor, not path permissions."""
    return bool(os.fstatvfs(fd).f_flag & os.ST_RDONLY)


def _open_regular(root, name, *, sealed_source=False):
    """Open from a read-only mount without following a final symlink."""
    directory = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        info = os.fstat(directory)
        if sealed_source and (info.st_uid != os.geteuid() or info.st_mode & 0o077):
            raise ValueError("video_staging_directory_not_private")
        if not sealed_source and not _mount_is_readonly(directory):
            raise ValueError("video_root_mount_not_readonly")
        fd = os.open(name, _FLAGS, dir_fd=directory)
    finally:
        os.close(directory)
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode):
            raise ValueError("video_source_not_regular")
        if sealed_source and (info.st_uid != os.geteuid() or stat.S_IMODE(info.st_mode) != 0o400):
            raise ValueError("video_staging_file_not_private")
        # A child bind mount can differ from the parent's mount flags.
        if not sealed_source and not _mount_is_readonly(fd):
            raise ValueError("video_source_mount_not_readonly")
        return os.fdopen(fd, "rb")
    except BaseException:
        os.close(fd)
        raise


def _allowed_root(root):
    resolved = root.resolve(strict=True)
    app = Path(__file__).resolve().parent
    return resolved == root and not any(
        base == resolved or base in resolved.parents for base in (app, Path("/tmp"), Path("/var/tmp"))
    )


@dataclass(frozen=True)
class SealedDiskSource:
    """Read verified immutable snapshots of the isolated sandbox's staged media."""

    root: Path

    def open_snapshot(self, entry: dict) -> io.FileIO:
        """Copy a bounded file, seal it, and hash the exact bytes to be served."""
        import fcntl

        # Linux UAPI values also work with Python builds that omit these names.
        add_seals = getattr(fcntl, "F_ADD_SEALS", 1033)
        get_seals = getattr(fcntl, "F_GET_SEALS", 1034)
        seals = 0x000F  # F_SEAL_SEAL | F_SEAL_SHRINK | F_SEAL_GROW | F_SEAL_WRITE
        size = entry["size_bytes"]
        if not 0 < size <= _STAGED_LIMIT:
            raise ValueError("video_staging_size_limit")
        with ExitStack() as stack:
            source = stack.enter_context(_open_regular(self.root, entry["sha256"] + ".mp4", sealed_source=True))
            if os.fstat(source.fileno()).st_size != size:
                raise ValueError("video_size_mismatch")
            fd = os.memfd_create("nija-course-video", os.MFD_CLOEXEC | os.MFD_ALLOW_SEALING)
            snapshot = stack.enter_context(io.FileIO(fd, "w+b"))
            remaining = size
            while remaining:
                chunk = source.read(min(remaining, 256 * 1024))
                if not chunk or snapshot.write(chunk) != len(chunk):
                    raise OSError("video_snapshot_incomplete")
                remaining -= len(chunk)
            if source.read(1):
                raise ValueError("video_size_mismatch")
            fcntl.fcntl(snapshot, add_seals, seals)
            if fcntl.fcntl(snapshot, get_seals) & seals != seals:
                raise ValueError("video_snapshot_unsealed")
            snapshot.seek(0)
            if not hmac.compare_digest(hashlib.file_digest(snapshot, "sha256").hexdigest(), entry["sha256"]):
                raise ValueError("video_digest_mismatch")
            snapshot.seek(0)
            # The caller owns this duplicate. The staging source closes before streaming.
            return io.FileIO(os.dup(snapshot.fileno()), "rb")


def _sealed_disk_allowed(root):
    return (
        os.getenv(_STAGED_MODE) == "true"
        and os.getenv("RENDER_SERVICE_ID") == "srv-dbc4oe5g1s2s73925fb0"
        and os.getenv("NIJA_COURSE_SANDBOX_MODE") == "true"
        and os.getenv("NIJA_COURSE_SANDBOX_DB_ISOLATED") == "true"
        and os.getenv("STRIPE_SECRET_KEY", "").startswith(("sk_test_", "rk_test_"))
        and hasattr(os, "memfd_create")
        and root.parent == _STAGED_PARENT
        and bool(_STAGED_NAME.fullmatch(root.name))
    )


def configured_catalog():
    """Return a safe empty catalog unless an operator pins a valid manifest."""
    root = Path(os.getenv("NIJA_COURSE_VIDEO_ROOT", ""))
    digest = os.getenv("NIJA_COURSE_VIDEO_MANIFEST_SHA256", "")
    from course_video_object import object_catalog_source

    source = object_catalog_source()
    sealed_source = _sealed_disk_allowed(root)
    if os.getenv(_STAGED_MODE) == "true" and (not sealed_source or source is not None):
        return None, {}
    if not _SHA.fullmatch(digest) or (source is None and not root.is_absolute()):
        return None, {}
    try:
        # Keep real media off the application tree, public static paths and tmp.
        if source is None:
            if not _allowed_root(root):
                return None, {}
            with _open_regular(root, "manifest.json", sealed_source=sealed_source) as file:
                raw = file.read(_MANIFEST_LIMIT + 1)
        else:
            raw = os.getenv("NIJA_COURSE_OBJECT_MANIFEST", "").encode()
        if len(raw) > _MANIFEST_LIMIT or not hmac.compare_digest(hashlib.sha256(raw).hexdigest(), digest):
            return None, {}
        entries = json.loads(raw)
        if not isinstance(entries, list) or not 1 <= len(entries) <= 20:
            return None, {}
        catalog = {}
        fields = {"id", "title", "sha256", "size_bytes"}
        if source is not None:
            fields.add("version")
        for entry in entries:
            if not isinstance(entry, dict) or set(entry) != fields:
                return None, {}
            key, title, sha, size = (entry[n] for n in ("id", "title", "sha256", "size_bytes"))
            if (not isinstance(key, str) or not _ID.fullmatch(key) or key in catalog
                    or not isinstance(title, str) or not title.strip() or len(title) > 120
                    or not isinstance(sha, str) or not _SHA.fullmatch(sha)
                    or type(size) is not int or not 1 <= size <= (_STAGED_LIMIT if sealed_source else 2 * 1024**3)):
                return None, {}
            if source is not None and not source.valid_version(entry["version"]):
                return None, {}
            catalog[key] = entry
        if sealed_source:
            return SealedDiskSource(root), catalog
        return source if source is not None else root, catalog
    except (OSError, ValueError, RuntimeError):
        return None, {}


def open_media(root, entry):
    media = _open_regular(root, entry["sha256"] + ".mp4")
    if os.fstat(media.fileno()).st_size != entry["size_bytes"]:
        media.close()
        raise ValueError("video_size_mismatch")
    return media


def verify_video_inventory(root, catalog):
    """Offline operator check; do not rehash multi-GB media on every seek."""
    if not catalog or root is None:
        raise ValueError("video_catalog_unavailable")
    from course_video_object import ObjectSource

    if isinstance(root, ObjectSource):
        for entry in catalog.values():
            root.verify(entry)
        return len(catalog)
    if isinstance(root, SealedDiskSource):
        for entry in catalog.values():
            with root.open_snapshot(entry):
                pass
        return len(catalog)
    for entry in catalog.values():
        with open_media(root, entry) as media:
            actual = hashlib.file_digest(media, "sha256").hexdigest()
        if not hmac.compare_digest(actual, entry["sha256"]):
            raise ValueError("video_digest_mismatch")
    return len(catalog)


def _file_response(media, entry, *, direct_passthrough=True):
    from course_video_object import video_range_header

    response = Response(wrap_file(request.environ, media), mimetype="video/mp4",
                        direct_passthrough=direct_passthrough)
    response.content_length = entry["size_bytes"]
    response.headers["Cache-Control"] = "private, no-store"
    response.headers["Accept-Ranges"] = "bytes"
    response.headers["Content-Disposition"] = "inline"
    try:
        environ = request.environ.copy()
        value = video_range_header(entry["size_bytes"])
        if value is None:
            environ.pop("HTTP_RANGE", None)
        else:
            environ["HTTP_RANGE"] = value
        return response.make_conditional(environ, accept_ranges=True,
                                         complete_length=entry["size_bytes"])
    except BaseException:
        media.close()
        raise


def video_response(root, entry):
    from course_video_object import ObjectSource, _temporarily_unavailable, video_range_header

    if isinstance(root, ObjectSource):
        return root.response(entry)
    if isinstance(root, SealedDiskSource):
        # Invalid seeks must not copy a snapshot or compete with a valid stream.
        size = entry["size_bytes"]
        value = video_range_header(size)
        if value is not None:
            parsed = parse_range_header(value)
            if parsed is None or parsed.range_for_length(size) is None:
                raise RequestedRangeNotSatisfiable(size)
        if not _STAGED_SLOT.acquire(blocking=False):
            return _temporarily_unavailable()
        with ExitStack() as stack:
            stack.callback(_STAGED_SLOT.release)
            snapshot = stack.enter_context(root.open_snapshot(entry))
            response = _file_response(snapshot, entry, direct_passthrough=False)
            response.call_on_close(stack.pop_all().close)
            return response
    return _file_response(open_media(root, entry), entry)
