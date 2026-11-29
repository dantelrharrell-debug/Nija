"""Offline candidate: decode a cutoff from bytes pinned by verified startup source.

This is not a receipt verifier or startup registration. The approved
protected resolver supplies the independently reviewed expected digest,
never a digest derived from the candidate bytes at startup.
"""
import hashlib
import hmac
import json
import re

from bot.kraken_retry_cutoff import Boundary

FIELDS = frozenset(("version", "service_id", "release_id", "image_sha256",
                    "account_iiban_sha256", "api_key_sha256", "scope", "epoch",
                    "evidence_sha256", "cutoff_ns", "source_policy_sha256"))


class CutoffBindingDenied(ValueError):
    """Fixed error codes do not reveal production identifiers or raw evidence."""


def _digest(value, length=64):
    return type(value) is str and re.fullmatch(r"[0-9a-f]{%s}" % length, value) is not None


def _unique(rows):
    result = {}
    for key, value in rows:
        if key in result:
            raise CutoffBindingDenied("duplicate_cutoff_field")
        result[key] = value
    return result


def _reject_constant(_):
    raise CutoffBindingDenied("invalid_cutoff_number")


def bind_reviewed_cutoff(raw, *, approved_sha256, trust, now_ns):
    """Use only from the existing verified resolver, with a separate trusted pin."""
    if not _digest(approved_sha256) or type(raw) is not bytes or not 0 < len(raw) <= 8192:
        raise CutoffBindingDenied("cutoff_pin_or_size_invalid")
    if not hmac.compare_digest(hashlib.sha256(raw).hexdigest(), approved_sha256):
        raise CutoffBindingDenied("cutoff_digest_mismatch")
    try:
        data = json.loads(raw, object_pairs_hook=_unique, parse_constant=_reject_constant)
    except (UnicodeDecodeError, ValueError, RecursionError):
        raise CutoffBindingDenied("cutoff_document_invalid") from None
    if type(data) is not dict or set(data) != FIELDS or type(data["version"]) is not int or data["version"] != 1:
        raise CutoffBindingDenied("cutoff_schema_invalid")
    if data["service_id"] != "srv-d98dsr5aeets73fpbaqg" or data["scope"] != "platform:kraken":
        raise CutoffBindingDenied("cutoff_scope_invalid")
    for name in ("service_id", "release_id", "image_sha256", "account_iiban_sha256", "api_key_sha256"):
        if data[name] != getattr(trust, name, None) or (
            name != "service_id" and not _digest(data[name], 40 if name == "release_id" else 64)
        ):
            raise CutoffBindingDenied("cutoff_runtime_binding_mismatch")
    if not all(_digest(data[name]) for name in ("evidence_sha256", "source_policy_sha256")):
        raise CutoffBindingDenied("cutoff_evidence_digest_invalid")
    if type(data["epoch"]) is not str or not re.fullmatch(r"[A-Za-z0-9:_-]{1,128}", data["epoch"]):
        raise CutoffBindingDenied("cutoff_epoch_invalid")
    if type(now_ns) is not int or type(data["cutoff_ns"]) is not int or not 0 < data["cutoff_ns"] <= now_ns < (1<<63):
        raise CutoffBindingDenied("cutoff_time_invalid")
    return Boundary(data["scope"], data["epoch"], data["evidence_sha256"],
                    data["cutoff_ns"], data["source_policy_sha256"])
