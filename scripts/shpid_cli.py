"""An out-of-band side channel between a live, spawned conversational
turn (core/coordinator.py's stay-alive `claude -p` process) and anyone
with a shell on this machine -- Paul, over an SSH session, in
particular. The message queue (queue_db.py/queue_cli.py) only reaches a
turn through whatever transport originated a message (email, MCP
`ask()`); there's no transport-level way to interrupt or even just
observe a turn that's already mid-session. This CLI is the only
sanctioned way to touch `shpids/` -- same "the CLI is the only mutation
path" precedent as queue_cli.py/aag_cli.py's own relationship to their
databases.

Commands:
  whoami                          prints this turn's own real OS pid
  log <pid> <message>             appends one timestamped line to this
                                   pid's own running activity file
  check_input <pid>               reads+consumes a pending operator
                                   message for this pid, if any
  cleanup <pid>                   deletes this pid's own activity file
                                   (the turn's last act before exiting)

See CLAUDE_node_template.md's SHPID PROTOCOL section for how a
spawned turn is expected to use these four commands.
"""
import argparse
import json
import os
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
SHPIDS_DIR = REPO_ROOT / "shpids"


def _output_path(pid: int) -> Path:
    return SHPIDS_DIR / f"shpid_{pid}"


def _input_path(pid: int) -> Path:
    return SHPIDS_DIR / f"shpid_{pid}_input"


# ---------------------------------------------------------------------
# whoami -- walk this process's own ancestry to find the real pid of the
# `claude` binary hosting this turn. Needed because a Bash tool call
# spawns a brand-new shell each time (this repo's own tool docs: "shell
# state does not" persist between calls) -- the ONE thing that stays
# constant for the whole turn is the outer `claude` process itself, so
# that's the pid Paul would actually see running tasklist/Get-Process/ps
# on this machine, not this short-lived python.exe's own pid.
# ---------------------------------------------------------------------

def _target_claude_path() -> str:
    target = os.environ.get("SAFEHOUSE_CLAUDE_BIN_RESOLVED")
    if not target:
        raise RuntimeError(
            "SAFEHOUSE_CLAUDE_BIN_RESOLVED is not set in this process's environment -- "
            "whoami only works inside a turn spawned by core/coordinator.py, which sets "
            "it. Running this by hand outside that context has no reliable target to "
            "walk the process tree towards."
        )
    return target


def _win_process_table() -> dict[int, tuple[int, str]]:
    """pid -> (ppid, executable_path_or_empty)."""
    out = subprocess.check_output(
        ["powershell", "-NoProfile", "-Command",
         "Get-CimInstance Win32_Process | "
         "Select-Object ProcessId,ParentProcessId,ExecutablePath | ConvertTo-Json -Compress"],
        text=True,
    )
    data = json.loads(out)
    if isinstance(data, dict):
        data = [data]
    table: dict[int, tuple[int, str]] = {}
    for row in data:
        table[int(row["ProcessId"])] = (int(row["ParentProcessId"] or 0), row.get("ExecutablePath") or "")
    return table


def _find_own_claude_pid_windows(target_path: str) -> int:
    table = _win_process_table()
    target_norm = os.path.normcase(os.path.abspath(target_path))
    cur = os.getpid()
    seen: set[int] = set()
    for _ in range(64):
        if cur in seen or cur not in table:
            break
        seen.add(cur)
        ppid, exe_path = table[cur]
        if exe_path and os.path.normcase(os.path.abspath(exe_path)) == target_norm:
            return cur
        if ppid == 0 or ppid == cur:
            break
        cur = ppid
    raise RuntimeError(
        f"could not find an ancestor process matching {target_path!r} by walking up from "
        f"pid {os.getpid()} -- is this really running inside a coordinator-spawned turn?"
    )


def _find_own_claude_pid_posix(target_path: str) -> int:
    target_real = os.path.realpath(target_path)
    cur = os.getpid()
    seen: set[int] = set()
    for _ in range(64):
        if cur in seen or cur <= 1:
            break
        seen.add(cur)
        try:
            exe_real = os.path.realpath(f"/proc/{cur}/exe")
        except OSError:
            exe_real = ""
        if exe_real == target_real:
            return cur
        try:
            stat_text = Path(f"/proc/{cur}/stat").read_text(encoding="utf-8")
            # comm (field 2) is parenthesized and may itself contain
            # spaces/parens -- split on the LAST ")" to get past it
            # reliably before splitting the rest on whitespace.
            after_comm = stat_text.rsplit(")", 1)[1].split()
            ppid = int(after_comm[1])  # state is after_comm[0], ppid is after_comm[1]
        except (OSError, IndexError, ValueError):
            break
        cur = ppid
    raise RuntimeError(
        f"could not find an ancestor process matching {target_path!r} by walking up from "
        f"pid {os.getpid()} -- is this really running inside a coordinator-spawned turn?"
    )


def cmd_whoami(args) -> int:
    target = _target_claude_path()
    if sys.platform == "win32":
        pid = _find_own_claude_pid_windows(target)
    else:
        pid = _find_own_claude_pid_posix(target)
    print(pid)
    return 0


def cmd_log(args) -> int:
    SHPIDS_DIR.mkdir(parents=True, exist_ok=True)
    line = f"{datetime.now(timezone.utc).isoformat()} pid={args.pid} {args.message}\n"
    with open(_output_path(args.pid), "a", encoding="utf-8") as f:
        f.write(line)
    return 0


def cmd_check_input(args) -> int:
    path = _input_path(args.pid)
    if not path.exists():
        print("null")
        return 0
    raw = path.read_text(encoding="utf-8")
    message = raw
    try:
        parsed = json.loads(raw)
        if isinstance(parsed, dict) and "message" in parsed:
            message = parsed["message"]
        else:
            print(f"WARNING: {path.name} parsed as JSON but had no 'message' key -- "
                  f"using the raw file content instead.", file=sys.stderr)
    except json.JSONDecodeError:
        print(f"WARNING: {path.name} was not valid JSON (expected "
              f"{{\"message\": \"...\"}}) -- using the raw file content instead.", file=sys.stderr)
    # Consumed, one-shot -- deleted immediately so a second check_input
    # call (the next checkpoint) never replays the same operator message.
    path.unlink()
    print(json.dumps({"message": message}))
    return 0


def cmd_cleanup(args) -> int:
    path = _output_path(args.pid)
    if path.exists():
        path.unlink()
        print(f"shpid {args.pid}: activity file removed.")
    else:
        print(f"shpid {args.pid}: activity file already absent, nothing to remove.")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)

    p_whoami = sub.add_parser("whoami")
    p_whoami.set_defaults(func=cmd_whoami)

    p_log = sub.add_parser("log")
    p_log.add_argument("pid", type=int)
    p_log.add_argument("message")
    p_log.set_defaults(func=cmd_log)

    p_check_input = sub.add_parser("check_input")
    p_check_input.add_argument("pid", type=int)
    p_check_input.set_defaults(func=cmd_check_input)

    p_cleanup = sub.add_parser("cleanup")
    p_cleanup.add_argument("pid", type=int)
    p_cleanup.set_defaults(func=cmd_cleanup)

    args = parser.parse_args()
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
