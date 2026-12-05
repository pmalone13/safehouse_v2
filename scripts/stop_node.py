"""Stops everything run_node.py started, from a SEPARATE process
invocation (e.g. for a redeploy script) -- reads the pidfile run_node.py
writes on startup and signals each pid individually, since the
children aren't in a process group run_node.py's own in-process
Ctrl+C handling could cascade through on Windows.
"""
import json
import os
import signal
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
PIDFILE = REPO_ROOT / "run_node.pids.json"


def main() -> None:
    if not PIDFILE.exists():
        print("no pidfile found -- nothing appears to be running (or it was already stopped)")
        return
    pids = json.loads(PIDFILE.read_text(encoding="utf-8"))
    for label, pid in pids.items():
        try:
            os.kill(pid, signal.SIGTERM)
            print(f"stopped {label} (pid {pid})")
        except OSError as exc:
            print(f"could not stop {label} (pid {pid}): {exc} -- likely already dead")
    PIDFILE.unlink(missing_ok=True)


if __name__ == "__main__":
    main()
    sys.exit(0)
