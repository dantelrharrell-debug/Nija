"""Identity binding for capital observations (Revision 135).

A capital observation (a balance read from a brokerage adapter) is only
reusable -- as a fallback, a sticky value, or a preserved authority balance --
when it is provably the same observation source that is asking to reuse it.

An :class:`ObservationBinding` ties an observation to:

* ``brokerage``        - the venue, which must agree between the caller's label
  and the adapter's own type;
* ``account_scope``    - the adapter's account label (PLATFORM / USER:<id>);
* ``credential_fp``    - a truncated SHA-256 fingerprint of the credential the
  adapter authenticates with (never the credential itself, never logged);
* ``authenticated_id`` - an explicit authenticated account identity, when the
  adapter publishes one as a plain attribute;
* ``adapter_token`` / ``generation`` - a process-unique, never-reused identity
  for the adapter object, and a counter that increments when the adapter's
  credential fingerprint or account scope changes in place.

Safety properties
-----------------
* A replacement adapter with the same venue label NEVER inherits a predecessor's
  observation (different ``adapter_token``).
* In-place account switching (credential or scope change on the same object)
  invalidates earlier observations (``generation`` bump).
* An adapter that exposes no authenticated identity is *unverifiable*: its
  observations may be recorded for telemetry but are never reusable when
  ``NIJA_CAPITAL_REQUIRE_AUTHENTICATED_IDENTITY`` is true (the default).
* Reading identity never calls adapter methods and never touches the network.
"""
from __future__ import annotations

import hashlib
import itertools
import os
import threading
import weakref
from typing import Any, Dict, NamedTuple, Optional, Tuple

_KNOWN_VENUES = ("coinbase", "kraken", "okx", "alpaca", "binance", "tradier")
_CREDENTIAL_PATHS: Tuple[Tuple[str, ...], ...] = (
    ("_api_key",),
    ("api_key",),
    ("client", "api_key"),
    ("client", "API_KEY"),
    ("_client", "api_key"),
    ("api", "key"),
    ("_api", "key"),
    ("kraken_api", "api", "key"),
)
_TRANSPORT_PATHS: Tuple[Tuple[str, ...], ...] = (
    ("client",),
    ("_client",),
    ("api",),
    ("_api",),
    ("kraken_api", "api"),
)
_AUTH_ID_ATTRS = ("authenticated_account_id", "authenticated_identity")
_TRUE = {"1", "true", "yes", "on", "enabled", "y"}
_FALSE = {"0", "false", "no", "off", "disabled", "n"}


class ObservationBinding(NamedTuple):
    brokerage: str
    account_scope: str
    credential_fp: str
    authenticated_id: str
    adapter_token: int
    generation: int

    @property
    def authenticated(self) -> bool:
        return bool(self.credential_fp or self.authenticated_id)

    def public(self) -> Dict[str, Any]:
        """Telemetry-safe view (fingerprints are already truncated hashes)."""
        return {
            "brokerage": self.brokerage,
            "account_scope": self.account_scope,
            "identity_level": "authenticated" if self.authenticated else "unauthenticated_instance",
            "credential_fp": self.credential_fp,
            "adapter_token": self.adapter_token,
            "generation": self.generation,
        }


class _Entry:
    __slots__ = ("ref", "strong", "token", "fp", "scope", "generation", "auth_id", "transport")

    def __init__(self, ref: Any, strong: Any, token: int, fp: str, scope: str,
                 auth_id: str = "", transport: Any = None) -> None:
        self.auth_id = auth_id
        # Strong reference keeps the current transport alive so its id() cannot be
        # recycled by a replacement client (identity comparison is by object).
        self.transport = transport
        self.ref = ref
        self.strong = strong
        self.token = token
        self.fp = fp
        self.scope = scope
        self.generation = 1


_LOCK = threading.Lock()
_COUNTER = itertools.count(1)
_REGISTRY: Dict[int, _Entry] = {}


def require_authenticated_identity() -> bool:
    raw = str(os.getenv("NIJA_CAPITAL_REQUIRE_AUTHENTICATED_IDENTITY", "true") or "true").strip().lower()
    return raw not in _FALSE


def normalize_brokerage(value: Any) -> str:
    text = str(getattr(value, "value", value) or "").strip().lower()
    text = text.split(".")[-1]
    for venue in _KNOWN_VENUES:
        if venue in text:
            return venue
    return text


def _unwrap(adapter: Any) -> Any:
    """Unwrap the bounded-fetch proxy so identity is read from the real adapter."""
    try:
        return object.__getattribute__(adapter, "_broker")
    except AttributeError:
        return adapter


def _dig(obj: Any, path: Tuple[str, ...]) -> Any:
    current = obj
    for name in path:
        try:
            current = object.__getattribute__(current, name)
        except AttributeError:
            try:
                current = vars(current).get(name)
            except TypeError:
                return None
        if current is None:
            return None
    return current


def _credential_fingerprint(adapter: Any, brokerage: str) -> str:
    for path in _CREDENTIAL_PATHS:
        value = _dig(adapter, path)
        if isinstance(value, str) and value.strip():
            digest = hashlib.sha256(
                f"nija-capital-binding-v1:{brokerage}:{value.strip()}".encode("utf-8")
            ).hexdigest()
            return digest[:16]
    return ""


def _authenticated_id(adapter: Any) -> str:
    for name in _AUTH_ID_ATTRS:
        value = _dig(adapter, (name,))
        if isinstance(value, (str, int)) and str(value).strip():
            return str(value).strip()
    return ""


def _transport(adapter: Any) -> Any:
    for path in _TRANSPORT_PATHS:
        value = _dig(adapter, path)
        if value is not None:
            return value
    return None


def _account_scope(adapter: Any) -> str:
    label = _dig(adapter, ("account_identifier",))
    if isinstance(label, str) and label.strip():
        return label.strip()
    account_type = _dig(adapter, ("account_type",))
    user_id = _dig(adapter, ("user_id",))
    kind = str(getattr(account_type, "value", account_type) or "").strip().upper()
    return f"{kind}:{user_id}" if user_id else kind


def describe(adapter: Any, venue_label: str) -> Tuple[Optional[ObservationBinding], str]:
    """Return ``(binding, reason)``; ``binding`` is None when unverifiable."""
    if adapter is None:
        return None, "adapter_missing"
    real = _unwrap(adapter)
    label = normalize_brokerage(venue_label)
    own = normalize_brokerage(_dig(real, ("broker_type",)))
    if own and label and own != label:
        return None, "brokerage_label_mismatch"
    brokerage = label or own
    if not brokerage:
        return None, "brokerage_unknown"
    scope = _account_scope(real)
    fp = _credential_fingerprint(real, brokerage)
    auth_id = _authenticated_id(real)
    transport = _transport(real)
    key = id(real)
    with _LOCK:
        entry = _REGISTRY.get(key)
        if entry is not None:
            alive = entry.ref() if entry.ref is not None else entry.strong
            if alive is not real:
                entry = None  # id reuse after garbage collection
        if entry is None:
            try:
                ref: Any = weakref.ref(real, lambda _r, _k=key: _drop(_k))
                strong = None
            except TypeError:
                ref, strong = None, real
            entry = _Entry(ref, strong, next(_COUNTER), fp, scope, auth_id, transport)
            _REGISTRY[key] = entry
        elif (
            (entry.fp, entry.scope, entry.auth_id) != (fp, scope, auth_id)
            or entry.transport is not transport
        ):
            # Rev 137: ANY change of credential, scope, authenticated account or
            # transport/client advances the generation, so A->B->A never revives
            # a receipt issued under the first A.
            entry.generation += 1
            entry.fp, entry.scope, entry.auth_id = fp, scope, auth_id
            entry.transport = transport
        return (
            ObservationBinding(brokerage, scope, fp, auth_id, entry.token, entry.generation),
            "ok",
        )


def _drop(key: int) -> None:
    with _LOCK:
        _REGISTRY.pop(key, None)


def binding_for(adapter: Any, venue_label: str) -> Optional[ObservationBinding]:
    return describe(adapter, venue_label)[0]


def verify(
    recorded: Optional[ObservationBinding],
    current: Optional[ObservationBinding],
    *,
    require_authenticated: Optional[bool] = None,
) -> Tuple[bool, str]:
    """Return ``(usable, reason)``; reasons never contain credential material."""
    if recorded is None:
        return False, "unverifiable_recorded_observation"
    if current is None:
        return False, "unverifiable_current_adapter"
    if recorded.brokerage != current.brokerage:
        return False, "brokerage_mismatch"
    if recorded.adapter_token != current.adapter_token:
        return False, "adapter_replaced"
    if recorded.generation != current.generation:
        return False, "adapter_generation_mismatch"
    if recorded.account_scope != current.account_scope:
        return False, "account_scope_mismatch"
    if recorded.credential_fp != current.credential_fp:
        return False, "credential_mismatch"
    if recorded.authenticated_id != current.authenticated_id:
        return False, "authenticated_id_mismatch"
    needed = require_authenticated_identity() if require_authenticated is None else require_authenticated
    if needed and not recorded.authenticated:
        return False, "unauthenticated_identity"
    return True, "ok"


__all__ = [
    "ObservationBinding",
    "binding_for",
    "describe",
    "normalize_brokerage",
    "require_authenticated_identity",
    "verify",
]
