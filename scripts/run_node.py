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
import subprocess
import sys
import time
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
PYTHON = sys.executable


def _spawn(label: str, *args: str) -> subprocess.Popen:
    print(f"starting {label}...")
    return subprocess.Popen([PYTHON, *args], cwd=str(REPO_ROOT))


def main() -> None:
    procs = []
    procs.append(_spawn("logging_server", "logging_server.py"))
    time.sleep(2)  # give the log server a moment before anything tries to log to it
    procs.append(_spawn("coordinator", "-m", "core.coordinator"))
    procs.append(_spawn("mcp_server", "-m", "transports.mcp_server"))
    procs.append(_spawn("email_poll_loop", "-m", "scripts.email_poll_loop"))
    procs.append(_spawn("paul_email_transport", "-m", "transports.paul_email_transport"))

    print(f"{len(procs)} process(es) started. Ctrl+C to stop all.")
    try:
        while True:
            time.sleep(5)
            labels = ("logging_server", "coordinator", "mcp_server", "email_poll_loop", "paul_email_transport")
            for label, p in zip(labels, procs):
                if p.poll() is not None:
                    print(f"WARNING: {label} exited with code {p.returncode}")
    except KeyboardInterrupt:
        print("stopping...")
        for p in procs:
            p.terminate()


if __name__ == "__main__":
    main()
