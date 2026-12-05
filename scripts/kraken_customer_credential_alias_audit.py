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
import importlib
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

ACTIONS = {
    "missing": "No customer Kraken credentials are configured. Provision only with the customer's "
               "authorization (query and trade permissions, withdrawals disabled) under the primary alias.",
    "complete": "No action. One complete pair is configured; identical duplicates may be removed later.",
    "incomplete": "A slot holds only a key or only a secret. In the owner secret store, delete the partial "
                  "slot(s) or complete them, leaving one complete pair under the primary alias.",
    "conflicting": "Aliases hold different complete pairs. Confirm with the customer which pair is current, "
                   "keep it under the primary alias and delete the others.",
}


def audit(user_id: str) -> dict:
    """Return a value-free alias report for one customer."""
    v90 = importlib.import_module("bot.kraken_user_connection_convergence_v90_patch")
    broker_manager = importlib.import_module("bot.broker_manager")
    state, slots = v90.kraken_user_credential_state(user_id)
    short, full = broker_manager._user_env_prefix(user_id)
    raw_full = (user_id or "").strip().upper().replace("-", "_")
    prefixes = list(dict.fromkeys(f"KRAKEN_USER_{name}" for name in (short, full, raw_full)))
    aliases = {slot: [f"{prefix}_API_KEY", f"{prefix}_API_SECRET"]
               for slot, prefix in zip(v90._ALIAS_SLOTS, prefixes)}
    return {
        "user_id": user_id,
        "state": state,
        "connect_allowed": state == "complete",
        "set_alias_slots": list(slots),
        "alias_env_names": aliases,
        "primary_alias": aliases[v90._ALIAS_SLOTS[0]],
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
