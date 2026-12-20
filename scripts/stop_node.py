"""Stops everything run_node.py started, from a SEPARATE process
invocation (e.g. for a redeploy script) -- reads the pidfile run_node.py
writes on startup and signals each pid individually, since the
children aren't in a process group run_node.py's own in-process
Ctrl+C handling could cascade through on Windows.

Also kills orphaned claude -p stay-alive sessions (see _kill_orphaned_claude_sessions
below) -- added 2026-12-20, real bug hit live TWICE the same day on two
different nodes. Killing coordinator (one of the pidfile-tracked pids
above) does NOT cascade-kill any claude -p session it had already
spawned as its own child -- confirmed on both Windows and Linux, a
parent kill just orphans the child (reparented to init on Linux, left
running standalone on Windows), it doesn't terminate it. A redeploy
would then leave a stale, pre-fix session running invisibly alongside
the fresh one the new coordinator spawns for the next message -- which
is exactly what happened: Ted reported an old session's stale
python-not-python3 Bash pattern, and separately a stale pre-file-fix
session, both confusing to debug before being traced to this exact
cause. Paul's own call, live: "stopping node does not restart existing
claudes. I think it should."
"""
import json
import os
import signal
import sys
from pathlib import Path

import psutil

REPO_ROOT = Path(__file__).resolve().parent.parent
PIDFILE = REPO_ROOT / "run_node.pids.json"
# Same computation as core/coordinator.py's own AAG_CLI_PATH -- a
# literal, node-specific path that can ONLY appear in a claude -p
# command line this node's own coordinator spawned (never Paul's own
# interactive claude session, never another node's spawns even if one
# happened to run on the same machine, since the path is unique to
# this checkout).
_AAG_CLI_PATH_MARKER = str(
    (REPO_ROOT / "scripts" / "aag_cli.py").resolve().as_posix()
)


def _kill_orphaned_claude_sessions() -> None:
    """Scans ALL running processes (not just this node's own pidfile-
    tracked ones) for any claude -p process whose own command line
    contains this node's literal aag_cli.py path -- the one marker that
    can only appear in a spawn this node's own coordinator produced.
    Never matches Paul's own interactive `claude --dangerously-skip-permissions`
    session (no -p, no aag_cli.py path at all)."""
    killed = 0
    for proc in psutil.process_iter(["pid", "name", "cmdline"]):
        try:
            cmdline = proc.info["cmdline"] or []
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            continue
        cmdline_str = " ".join(cmdline)
        if "claude" in (proc.info.get("name") or "").lower() or "claude" in cmdline_str.lower():
            if _AAG_CLI_PATH_MARKER in cmdline_str:
                try:
                    proc.send_signal(signal.SIGTERM)
                    print(f"stopped orphaned claude session (pid {proc.info['pid']})")
                    killed += 1
                except (psutil.NoSuchProcess, psutil.AccessDenied) as exc:
                    print(f"could not stop orphaned claude session (pid {proc.info['pid']}): {exc}")
    if killed == 0:
        print("no orphaned claude sessions found for this node")


def stop_all() -> None:
    """Extracted out of main() 2026-12-11 so scripts/windows_service.py's
    SvcStop can call the exact same stop logic a foreground `python
    stop_node.py` run uses. Silent no-op if nothing's running (no
    pidfile) -- a service stop can legitimately race a node that never
    finished starting, that's not an error worth surfacing as one."""
    if not PIDFILE.exists():
        print("no pidfile found -- nothing appears to be running (or it was already stopped)")
    else:
        pids = json.loads(PIDFILE.read_text(encoding="utf-8"))
        for label, pid in pids.items():
            try:
                os.kill(pid, signal.SIGTERM)
                print(f"stopped {label} (pid {pid})")
            except OSError as exc:
                print(f"could not stop {label} (pid {pid}): {exc} -- likely already dead")
        PIDFILE.unlink(missing_ok=True)
    _kill_orphaned_claude_sessions()


def main() -> None:
    stop_all()


if __name__ == "__main__":
    main()
    sys.exit(0)
