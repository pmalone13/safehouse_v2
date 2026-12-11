"""Starts everything one node needs: the log server first (everything
else silently drops log records if it isn't up), then the coordinator,
the MCP server, the peer email-transport poll loop, the Paul-facing
email ingest, and (2026-12-11) the Paul-facing Twilio SMS webhook +
its reply-delivery loop. Each runs as its own subprocess -- same
"separate processes per concern" convention as bayhouse's
start_all.ps1, written in plain Python instead of PowerShell so the
identical script runs on Ted's Linux VM too.

twilio_webhook/twilio_poll_loop always spawn (same "every node gets
the same process set" convention every other entry here already
follows) but no-op immediately if twilio_webhook_port/
twilio_webhook_url/twilio_allowed_sender_digits aren't all configured
in this node's own node_config.json -- see transports/twilio_webhook.py's
and scripts/twilio_poll_loop.py's own main() for the exact gate.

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


def start_all() -> dict[str, subprocess.Popen]:
    """Spawns every process this node needs and writes the pidfile.
    Extracted out of main() 2026-12-11 so scripts/windows_service.py can
    call the exact same start logic a foreground `python run_node.py`
    run uses -- no second, drifting copy of "what processes make up a
    node" anywhere. Returns {label: Popen} (not the old positional
    labels/procs tuple-pair) specifically so a caller that needs to
    poll process health -- the service's own monitor loop, same as
    this file's own main() below -- can do it by name, not index."""
    procs: dict[str, subprocess.Popen] = {}
    procs["logging_server"] = _spawn("logging_server", "logging_server.py")
    time.sleep(2)  # give the log server a moment before anything tries to log to it
    procs["coordinator"] = _spawn("coordinator", "-m", "core.coordinator")
    procs["mcp_server"] = _spawn("mcp_server", "-m", "transports.mcp_server")
    procs["email_poll_loop"] = _spawn("email_poll_loop", "-m", "scripts.email_poll_loop")
    procs["paul_email_transport"] = _spawn("paul_email_transport", "-m", "transports.paul_email_transport")
    procs["twilio_webhook"] = _spawn("twilio_webhook", "-m", "transports.twilio_webhook")
    procs["twilio_poll_loop"] = _spawn("twilio_poll_loop", "-m", "scripts.twilio_poll_loop")
    procs["aag_scheduler"] = _spawn("aag_scheduler", "-m", "scripts.aag_scheduler")
    procs["webapp"] = _spawn("webapp", "-m", "core.webapp")

    # Written so scripts/stop_node.py (a SEPARATE process invocation) can
    # find and terminate these -- run_node.py's own in-process
    # KeyboardInterrupt handling below only helps for an interactive,
    # foreground Ctrl+C; a redeploy run from a different process needs
    # this file instead. Also what scripts/windows_service.py's own
    # SvcStop relies on if it ever needs to clean up via a SEPARATE
    # stop_all() call rather than the Popen handles it already holds.
    pids = {"run_node": os.getpid()}
    pids.update({label: p.pid for label, p in procs.items()})
    PIDFILE.write_text(json.dumps(pids, indent=2), encoding="utf-8")
    return procs


def main() -> None:
    procs = start_all()
    print(f"{len(procs)} process(es) started (pidfile: {PIDFILE}). Ctrl+C to stop all.")
    try:
        while True:
            time.sleep(5)
            for label, p in procs.items():
                if p.poll() is not None:
                    print(f"WARNING: {label} exited with code {p.returncode}")
    except KeyboardInterrupt:
        print("stopping...")
        for p in procs.values():
            p.terminate()
        PIDFILE.unlink(missing_ok=True)


if __name__ == "__main__":
    main()
