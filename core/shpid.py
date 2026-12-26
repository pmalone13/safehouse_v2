"""SHPID PROTOCOL mechanics -- extracted from scripts/shpid_cli.py 2026-12-18
so core/aag_sandbox.py can call these directly (as a ShpidWhoami/ShpidLog/
ShpidCheckInput/ShpidCleanup system Pair) without shelling out to a second
CLI subprocess on top of the one aag_cli.py's own `call` command already
is. scripts/shpid_cli.py itself is now a thin wrapper over these same
functions -- its own CLI interface/behavior is unchanged, this is a pure
extraction, not a behavior change.

See CLAUDE_node_template.md's SHPID PROTOCOL section for how a spawned
turn is expected to use these.
"""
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


# Found live on Rufus's node, 2026-12-26 (Claude Code installed via
# npm there, unlike Bill's own winget install): a .cmd/.ps1 wrapper is
# never anyone's own Win32_Process ExecutablePath -- Windows runs it
# via cmd.exe/powershell.exe, which then launches the npm package's own
# bundled claude.exe, so an exact-path match against the wrapper's path
# can never succeed on that kind of install. Confirmed this doesn't
# affect Bill's own node at all (resolves to a real .exe via winget,
# exact-path matching already works there, unchanged below).
_WRAPPER_EXTENSIONS = {".cmd", ".ps1", ".bat"}


def _is_match(exe_path: str, target_norm: str, target_is_wrapper: bool) -> bool:
    if not exe_path:
        return False
    exe_norm = os.path.normcase(os.path.abspath(exe_path))
    if exe_norm == target_norm:
        return True
    # Fallback ONLY when the resolved target itself is a wrapper script
    # -- matches the real compiled binary the wrapper ultimately
    # launches, by name rather than by exact path (the exact install
    # location inside node_modules isn't known ahead of time). Never
    # applies on a winget/native .exe install, so it can't accidentally
    # match an unrelated process there.
    return target_is_wrapper and os.path.basename(exe_norm) == "claude.exe"


def _find_own_claude_pid_windows(target_path: str) -> int:
    table = _win_process_table()
    target_norm = os.path.normcase(os.path.abspath(target_path))
    target_is_wrapper = os.path.splitext(target_norm)[1] in _WRAPPER_EXTENSIONS
    cur = os.getpid()
    seen: set[int] = set()
    for _ in range(64):
        if cur in seen or cur not in table:
            break
        seen.add(cur)
        ppid, exe_path = table[cur]
        if _is_match(exe_path, target_norm, target_is_wrapper):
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
            after_comm = stat_text.rsplit(")", 1)[1].split()
            ppid = int(after_comm[1])
        except (OSError, IndexError, ValueError):
            break
        cur = ppid
    raise RuntimeError(
        f"could not find an ancestor process matching {target_path!r} by walking up from "
        f"pid {os.getpid()} -- is this really running inside a coordinator-spawned turn?"
    )


def whoami() -> int:
    target = _target_claude_path()
    if sys.platform == "win32":
        return _find_own_claude_pid_windows(target)
    return _find_own_claude_pid_posix(target)


def log(pid: int, message: str) -> None:
    SHPIDS_DIR.mkdir(parents=True, exist_ok=True)
    line = f"{datetime.now(timezone.utc).isoformat()} pid={pid} {message}\n"
    with open(_output_path(pid), "a", encoding="utf-8") as f:
        f.write(line)


def check_input(pid: int) -> str | None:
    """Returns the pending message (if any), consuming it (one-shot,
    deleted immediately so a later check never replays it) -- or None
    if nothing was waiting."""
    path = _input_path(pid)
    if not path.exists():
        return None
    raw = path.read_text(encoding="utf-8")
    message = raw
    try:
        parsed = json.loads(raw)
        if isinstance(parsed, dict) and "message" in parsed:
            message = parsed["message"]
    except json.JSONDecodeError:
        pass
    path.unlink()
    return message


def cleanup(pid: int) -> bool:
    """Returns True if an activity file was actually removed, False if
    it was already absent."""
    path = _output_path(pid)
    if path.exists():
        path.unlink()
        return True
    return False
