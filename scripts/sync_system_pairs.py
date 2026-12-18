"""Thin CLI entrypoint for core/aag_system_sync.py -- run this (or let
scripts/redeploy.py run it for you) any time safehouse_v2/system_pairs/
changes, so this node's own aag.db picks up the current baseline.

    venv/bin/python scripts/sync_system_pairs.py       (Linux)
    venv\\Scripts\\python.exe scripts\\sync_system_pairs.py   (Windows)
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from core import aag_system_sync


def main() -> int:
    result = aag_system_sync.sync()
    print(f"synced: {result['synced'] or '(none)'}")
    if result["skipped_collision"]:
        print(f"SKIPPED (name collision with an existing LOCAL Pair -- not overwritten): "
              f"{result['skipped_collision']}")
    if result["retired"]:
        print(f"retired (removed from system_pairs/): {result['retired']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
