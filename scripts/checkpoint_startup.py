"""Verify startup evidence in an isolated process without importing runtime hooks."""
import sys
import sysconfig
from pathlib import Path


def isolated_import_paths():
    """Expose installed wheels without executing site, .pth files or user hooks."""
    prefix = Path(sys.executable).parent.parent
    roots = sysconfig.get_paths(vars={"base": str(prefix), "platbase": str(prefix)})
    sys.path.extend(dict.fromkeys([str(Path(__file__).resolve().parents[1]),
                                   roots["purelib"], roots["platlib"]]))


def main() -> int:
    from scripts.check_state_storage import _snapshot_module

    _snapshot_module()
    from bot.checkpoint_gate import require_current
    from bot.state_checkpoint import CheckpointError

    try:
        require_current()
    except CheckpointError:
        return 78
    return 0


if __name__ == "__main__":
    isolated_import_paths()
    raise SystemExit(main())
