#!/usr/bin/env python3
"""Report each Kraken customer's credential alias state without reading values into output.

Read-only migration aid for the fail-closed v90 alias validation. It prints the
state (``missing``, ``complete``, ``incomplete``, ``conflicting``), which alias
slots are set, the environment variable *names* involved and the owner action
needed in the secret store. It never prints, hashes or transmits a key or
secret, performs no broker I/O and changes no configuration.
"""

from __future__ import annotations

import argparse
import json
import os
from typing import Mapping

ALIAS_SLOTS = ("primary", "secondary", "tertiary")

ACTIONS = {
    "missing": "No customer Kraken credentials are configured. Provision only with the customer's "
               "authorization (query and trade permissions, withdrawals disabled) under the primary alias.",
    "complete": "No action. One complete pair is configured; identical duplicates may be removed later.",
    "incomplete": "A slot holds only a key or only a secret. In the owner secret store, delete the partial "
                  "slot(s) or complete them, leaving one complete pair under the primary alias.",
    "conflicting": "Aliases hold different complete pairs. Confirm with the customer which pair is current, "
                   "keep it under the primary alias and delete the others.",
}


def alias_prefixes(user_id: str) -> tuple[str, ...]:
    """Return the ``KRAKEN_USER_*`` prefixes v90 checks, in its slot order.

    Mirrors ``bot.broker_manager._user_env_prefix`` plus v90's raw-name slot so
    the audit never has to import the ``bot`` package. Importing ``bot`` runs
    startup credential normalization (which copies values between aliases and
    would hide a partial slot) and starts background workers with side effects.
    """
    normalized = (user_id or "").strip().replace("-", "_")
    if normalized.lower().startswith("user_"):
        normalized = normalized[5:]
    short = normalized.split("_")[0].upper() if "_" in normalized else normalized.upper()
    full = normalized.upper()
    raw_full = (user_id or "").strip().upper().replace("-", "_")
    return tuple(dict.fromkeys(f"KRAKEN_USER_{name}" for name in (short, full, raw_full)))


def credential_state(user_id: str, environ: Mapping[str, str]) -> tuple[str, tuple[str, ...]]:
    """Classify aliases in *environ* exactly as v90 does, without returning values."""
    pairs: list[tuple[str, str]] = []
    slots: list[str] = []
    for index, prefix in enumerate(alias_prefixes(user_id)):
        raw_key = environ.get(f"{prefix}_API_KEY", "")
        raw_secret = environ.get(f"{prefix}_API_SECRET", "")
        if raw_key or raw_secret:
            pairs.append((raw_key.strip(), raw_secret.strip()))
            slots.append(ALIAS_SLOTS[index])
    if not pairs:
        return "missing", ()
    if any(not (key and secret) for key, secret in pairs):
        return "incomplete", tuple(slots)
    if len(set(pairs)) > 1:
        return "conflicting", tuple(slots)
    return "complete", tuple(slots)


def audit(user_id: str, environ: Mapping[str, str] | None = None) -> dict:
    """Return a value-free alias report for one customer from an unmodified environment."""
    env = dict(os.environ if environ is None else environ)
    state, slots = credential_state(user_id, env)
    aliases = {slot: [f"{prefix}_API_KEY", f"{prefix}_API_SECRET"]
               for slot, prefix in zip(ALIAS_SLOTS, alias_prefixes(user_id))}
    return {
        "user_id": user_id,
        "state": state,
        "connect_allowed": state == "complete",
        "set_alias_slots": list(slots),
        "alias_env_names": aliases,
        "primary_alias": aliases[ALIAS_SLOTS[0]],
        "owner_action": ACTIONS[state],
        "values_logged": False,
        "broker_io": False,
    }


def main(argv: list[str] | None = None) -> int:
    """Print one JSON report per ``--user``; exit 1 when any user cannot connect."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--user", action="append", required=True, help="customer user_id, e.g. daivon_frazier")
    args = parser.parse_args(argv)
    reports = [audit(user) for user in args.user]
    print(json.dumps(reports, indent=2, sort_keys=True))
    return 0 if all(r["connect_allowed"] for r in reports) else 1


if __name__ == "__main__":
    raise SystemExit(main())
