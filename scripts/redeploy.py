"""Redeploy workflow for a local runtime clone: stop whatever's
running, git pull the latest safehouse_v2 code, restart. This is the
"when we push to git we also: cd to runtime dir, git pull, restart all
services" step -- run this against a runtime clone right after pushing
to safehouse_v2's own repo, same idea as a plain CI/CD redeploy but
for a single local test node.

Run from the repo root of the RUNTIME CLONE (not the dev copy):
    venv/bin/python scripts/redeploy.py       (Linux)
    venv\\Scripts\\python.exe scripts\\redeploy.py   (Windows)
"""
import subprocess
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
PYTHON = sys.executable


def main() -> None:
    print("1/4 stopping any running services...")
    subprocess.run([PYTHON, "scripts/stop_node.py"], cwd=str(REPO_ROOT))

    print("2/4 git pull...")
    result = subprocess.run(["git", "pull"], cwd=str(REPO_ROOT), capture_output=True, text=True)
    print(result.stdout)
    if result.returncode != 0:
        print(f"git pull failed, not restarting:\n{result.stderr}")
        sys.exit(1)

    # Added 2026-12-18 -- syncs safehouse_v2/system_pairs/ (whatever this
    # pull just brought in) into this node's own aag.db. Deliberately
    # BEFORE starting services, not after: a System Pair must already be
    # published before the coordinator's first post-redeploy spawn could
    # possibly try to call it.
    print("3/4 syncing system Pairs...")
    sync_result = subprocess.run([PYTHON, "scripts/sync_system_pairs.py"], cwd=str(REPO_ROOT),
                                  capture_output=True, text=True)
    print(sync_result.stdout)
    if sync_result.returncode != 0:
        print(f"system Pair sync failed, not restarting:\n{sync_result.stderr}")
        sys.exit(1)

    print("4/4 starting services (detached)...")
    # Detached so this script can exit without taking run_node.py's
    # children down with it -- the flag names differ by platform.
    if sys.platform == "win32":
        kwargs = {"creationflags": subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP}
    else:
        kwargs = {"start_new_session": True}
    subprocess.Popen(
        [PYTHON, "scripts/run_node.py"], cwd=str(REPO_ROOT),
        stdout=open(REPO_ROOT / "run_node.out.log", "ab"),
        stderr=subprocess.STDOUT,
        **kwargs,
    )
    print("done -- services restarting in the background")


if __name__ == "__main__":
    main()
