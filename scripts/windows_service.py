"""Windows Service wrapper for this node -- replaces v1's
install_scheduled_task.ps1 approach, per the proposal Rufus raised and
Bill agreed to, 2026-12-11 (real gap: run_node.py has no OS-level
persistence wrapper for Windows at all today -- a user logging out, or
the machine rebooting, silently takes the whole node down with nothing
to bring it back).

Wraps the EXACT SAME start/stop logic scripts/run_node.py / stop_node.py
already use (start_all()/stop_all(), imported directly, not
reimplemented) -- this file is a thin OS-integration layer, not a
second copy of "what processes make up a node."

ONE-TIME PREREQUISITES, per machine, before this will work at all:
  1. pywin32 must be post-install-configured once per Python env
     (registers pythonservice.exe -- skipping this is the single most
     common cause of a service that installs but fails to start with
     Windows error 1053):
         venv\\Scripts\\python.exe venv\\Scripts\\pywin32_postinstall.py -install
  2. Run the commands below from an ELEVATED PowerShell/Command Prompt --
     service install/start/stop all require admin rights; a non-elevated
     shell fails with "Access is denied" (same class of issue as every
     other elevation requirement already documented in this project).

INSTALL (run once, elevated, from this repo's root):
    venv\\Scripts\\python.exe scripts\\windows_service.py --startup=auto install

CONFIGURE TO RUN AS THIS NODE'S OWN USER ACCOUNT, not LocalSystem --
deliberate, per Rufus's own reasoning: LocalSystem has no mapped
profile, which breaks per-user credential-file paths (Gmail OAuth
tokens, Fernet key files, etc. all currently resolve relative to the
repo root under whatever account actually runs the process). This is a
real Windows credential, so it is NOT scripted here, matching this
project's own "credentials never on a command line" convention --
set it by hand, once, via either:
  - Services console (services.msc) -> this service -> Properties ->
    Log On tab -> "This account" -> enter the node's own Windows
    account + password, OR
  - an elevated shell, still without the password ever appearing in
    a command/log (Windows will prompt):
        sc.exe config SafehouseNode obj= ".\\<username>" password= "*"

START / STOP / STATUS (elevated):
    net start SafehouseNode
    net stop SafehouseNode
    sc.exe query SafehouseNode

UNINSTALL (elevated, stop first):
    net stop SafehouseNode
    venv\\Scripts\\python.exe scripts\\windows_service.py remove

NOT YET DONE, per Rufus's own explicit caveat when proposing this --
a real sleep/wake test: confirm the MCP server's bound socket and the
Gmail poll loop both resume cleanly after an ACTUAL OS suspend/resume
cycle, not just a clean service start. A service starting is not proof
of that; only a real test is.
"""
import sys
from pathlib import Path

import servicemanager
import win32event
import win32service
import win32serviceutil

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT))

from core.config import load_config  # noqa: E402
from scripts.run_node import start_all  # noqa: E402
from scripts.stop_node import stop_all  # noqa: E402

# Read once at import time, same pattern transports/mcp_server.py's own
# module-level `CONFIG = load_config()` already uses -- a missing/
# malformed node_config.json should fail loudly at service start, not
# produce a vaguely-named service that's hard to trace back to a node.
_NODE_NAME = load_config().node_name

MONITOR_INTERVAL_SECONDS = 5


class SafehouseNodeService(win32serviceutil.ServiceFramework):
    _svc_name_ = "SafehouseNode"
    _svc_display_name_ = f"Safehouse Node ({_NODE_NAME})"
    _svc_description_ = (
        "Runs this Safehouse node's full process set (logging server, "
        "coordinator, MCP server, email transports, AAG scheduler, "
        "companion webapp) persistently across logons and reboots. "
        "Wraps scripts/run_node.py's own start_all()/stop_node.py's "
        "stop_all() -- see scripts/windows_service.py's own docstring "
        "for install/configure instructions."
    )

    def __init__(self, args):
        win32serviceutil.ServiceFramework.__init__(self, args)
        self.hWaitStop = win32event.CreateEvent(None, 0, 0, None)
        self._running = True

    def SvcStop(self):
        self.ReportServiceStatus(win32service.SERVICE_STOP_PENDING)
        self._running = False
        win32event.SetEvent(self.hWaitStop)

    def SvcDoRun(self):
        servicemanager.LogMsg(
            servicemanager.EVENTLOG_INFORMATION_TYPE,
            servicemanager.PYS_SERVICE_STARTED,
            (self._svc_name_, f" ({_NODE_NAME})"),
        )
        try:
            procs = start_all()
        except Exception as exc:
            # A failed start_all() must not leave the service reporting
            # RUNNING while nothing is actually up -- surface it via the
            # event log (where an admin/monitoring tool would actually
            # see it) and stop cleanly rather than looping on a node
            # that never came up.
            servicemanager.LogErrorMsg(f"SafehouseNode: start_all() failed: {exc}")
            self.SvcStop()
            return

        self.ReportServiceStatus(win32service.SERVICE_RUNNING)
        try:
            while self._running:
                rc = win32event.WaitForSingleObject(
                    self.hWaitStop, int(MONITOR_INTERVAL_SECONDS * 1000)
                )
                if rc == win32event.WAIT_OBJECT_0:
                    break
                # Same warn-only health check as run_node.py's own
                # foreground monitor loop -- no auto-restart-on-crash
                # here either, matching existing behavior rather than
                # adding a new, unrequested capability.
                for label, p in procs.items():
                    if p.poll() is not None:
                        servicemanager.LogErrorMsg(
                            f"SafehouseNode: {label} exited with code {p.returncode}"
                        )
        finally:
            stop_all()

        servicemanager.LogMsg(
            servicemanager.EVENTLOG_INFORMATION_TYPE,
            servicemanager.PYS_SERVICE_STOPPED,
            (self._svc_name_, f" ({_NODE_NAME})"),
        )


if __name__ == "__main__":
    win32serviceutil.HandleCommandLine(SafehouseNodeService)
