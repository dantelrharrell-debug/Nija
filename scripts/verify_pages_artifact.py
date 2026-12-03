"""Validate artifact bytes against authenticated metadata; not release authority."""
import hashlib
import hmac
import re


def verify_artifact(stream, metadata, expected_sha, expected_id, expected_run):
    if not isinstance(expected_sha, str) or not re.fullmatch(r'[0-9a-f]{40}', expected_sha):
        return False
    if type(expected_id) is not int or expected_id <= 0 or type(expected_run) is not int or expected_run <= 0:
        return False
    if metadata.get('id') != expected_id or metadata.get('expired') is not False:
        return False
    run = metadata.get('workflow_run') or {}
    if run.get('id') != expected_run or run.get('head_sha') != expected_sha:
        return False
    digest = metadata.get('digest')
    if not isinstance(digest, str) or not re.fullmatch(r'sha256:[0-9a-f]{64}', digest):
        return False
    size = metadata.get('size_in_bytes')
    if type(size) is not int or size <= 0:
        return False
    actual = hashlib.sha256()
    count = 0
    while True:
        chunk = stream.read(65536)
        if not chunk:
            break
        count += len(chunk)
        if count > size:
            return False
        actual.update(chunk)
    return count == size and hmac.compare_digest('sha256:' + actual.hexdigest(), digest)
