"""Starts everything one node needs: the log server first (everything
else silently drops log records if it isn't up), then the coordinator,
the MCP server, the peer email-transport poll loop, and the
Paul-facing email ingest. Each runs as its own subprocess -- same
"separate processes per concern" convention as bayhouse's
start_all.ps1, written in plain Python instead of PowerShell so the
identical script runs on Ted's Linux VM too.

Run from the repo root:
    venv/bin/python scripts/run_node.py   (Linux)
    venv\\Scripts\\python.exe scripts\\run_node.py   (Windows)
"""
import json
import os
import subprocess
import sys
import time
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
PYTHON = sys.executable
PIDFILE = REPO_ROOT / "run_node.pids.json"


def _spawn(label: str, *args: str) -> subprocess.Popen:
    print(f"starting {label}...")
    return subprocess.Popen([PYTHON, *args], cwd=str(REPO_ROOT))


def main() -> None:
    labels = ("logging_server", "coordinator", "mcp_server", "email_poll_loop",
              "paul_email_transport", "aag_scheduler", "webapp")
    procs = []
    procs.append(_spawn("logging_server", "logging_server.py"))
    time.sleep(2)  # give the log server a moment before anything tries to log to it
    procs.append(_spawn("coordinator", "-m", "core.coordinator"))
    procs.append(_spawn("mcp_server", "-m", "transports.mcp_server"))
    procs.append(_spawn("email_poll_loop", "-m", "scripts.email_poll_loop"))
    procs.append(_spawn("paul_email_transport", "-m", "transports.paul_email_transport"))
    procs.append(_spawn("aag_scheduler", "-m", "scripts.aag_scheduler"))
    procs.append(_spawn("webapp", "-m", "core.webapp"))

    # Written so scripts/stop_node.py (a SEPARATE process invocation) can
    # find and terminate these -- run_node.py's own in-process
    # KeyboardInterrupt handling below only helps for an interactive,
    # foreground Ctrl+C; a redeploy run from a different process needs
    # this file instead.
    pids = {"run_node": os.getpid()}
    pids.update({label: p.pid for label, p in zip(labels, procs)})
    PIDFILE.write_text(json.dumps(pids, indent=2), encoding="utf-8")

    print(f"{len(procs)} process(es) started (pidfile: {PIDFILE}). Ctrl+C to stop all.")
    try:
        while True:
            time.sleep(5)
            for label, p in zip(labels, procs):
                if p.poll() is not None:
                    print(f"WARNING: {label} exited with code {p.returncode}")
    except KeyboardInterrupt:
        print("stopping...")
        for p in procs:
            p.terminate()
        PIDFILE.unlink(missing_ok=True)


if __name__ == "__main__":
    main()
