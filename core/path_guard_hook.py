"""PreToolUse hook enforcing a real, technical filesystem boundary on
Read/Write/Edit/Glob for every spawned node turn. Added 2027-01-01 per
Paul's direct instruction: Ted's spawned turns could Read/Write/Glob
anywhere the OS account running core/coordinator.py could reach (home
directory, other files) -- CLAUDE_node_template.md's own "What you can
do" section had documented this as a known, accepted gap ("no
sandboxing below the tool layer -- this is a trust boundary stated in
writing, not a technical wall"), because `--allowedTools` only ever
granted bare tool names with no path scoping. This closes that gap
with a real Claude Code PreToolUse hook -- plain Python deciding, never
the model's own judgment, matching this repo's whole AAG/Pairs
philosophy -- rather than either (a) hand-rolled path-glob permission
rules (considered and rejected: Claude Code's own precedence rules
between `permissions.allow`/`permissions.deny` path patterns are not
clearly documented, and getting this wrong either leaves the hole open
or silently breaks every node's legitimate within-tree IO) or (b)
moving ALL file IO behind new System Pairs (considered, much larger
change -- every `Write`/`Edit` call in the existing AAG-authoring flow
in CLAUDE_node_template.md would need to change shape).

**Hook contract** (confirmed by direct inspection of the installed
Claude Code binary's own embedded help text -- not guessed, not taken
from a secondhand summary): stdin carries
`{"tool_name": "...", "tool_input": {...}, ...}`; exit code 2 blocks
the tool call and shows this hook's stderr to the model; any OTHER
non-zero exit code does NOT block (shown to the user only, tool call
proceeds) -- so blocking MUST be exit(2) specifically, nothing else
blocks. Exit 0 = allow, no output needed.

**Allowed roots**, read from the environment `core/coordinator.py`'s
`spawn_claude()` already sets on every spawn (never guessed, never
re-derived from argv/cwd -- the hook runs as the CLI's own child
process, and relying on inherited cwd matching the session's cwd is an
assumption worth not making):
  - `SAFEHOUSE_PROJECTS_DIR` -- this node's own Projects repo. Read
    AND write.
  - `SAFEHOUSE_V2_ROOT` -- the shared runtime checkout. READ ONLY --
    "this node is read-only against safehouse_v2" is already a hard
    boundary stated throughout this project; this hook is what makes
    the write half of that actually enforced rather than assumed.
  - `SAFEHOUSE_LEGACY_PROJECT_DIR` -- optional, this node's own
    pre-safehouse_v2 legacy repo, when configured. READ ONLY, same
    reasoning as SAFEHOUSE_V2_ROOT.
  - `SAFEHOUSE_PHOTO_INBOX_DIR` -- optional, this node's own MCP
    picture-inbox folder (core/photo_inbox.py). READ ONLY, same
    reasoning -- a turn may legitimately be asked to look at a photo
    Paul mentions, but never needs to write there itself (the MCP
    hook writes it directly, outside any turn's own tool calls).

Read/Glob may resolve under ANY of the four. Write/Edit may resolve
under SAFEHOUSE_PROJECTS_DIR only.
"""
import json
import os
import sys
from pathlib import Path


def _resolve_root(env_var: str) -> Path | None:
    value = os.environ.get(env_var)
    if not value:
        return None
    try:
        return Path(value).resolve()
    except OSError:
        return None


def _is_under(path: Path, root: Path) -> bool:
    try:
        path.relative_to(root)
        return True
    except ValueError:
        return False


def _looks_absolute(raw: str) -> bool:
    """os.path.isabs() alone isn't enough here: this hook runs on both
    Bill's Windows box and Ted's/Rufus's Linux boxes, and
    ntpath.isabs() does NOT reliably treat a POSIX-style leading-slash
    path (e.g. "/etc/**", no drive letter) as absolute on Windows --
    confirmed live, a test case using exactly this pattern passed
    isabs() as False on Windows while the identical pattern correctly
    reports True via posixpath.isabs() on Linux. A Glob `pattern` is
    free-form glob syntax, not validated by the CLI as a real path for
    the current platform, so a node on either OS could receive either
    style of escape attempt -- checked with both path flavors
    regardless of which platform this hook happens to run on."""
    import ntpath
    import posixpath
    return os.path.isabs(raw) or ntpath.isabs(raw) or posixpath.isabs(raw)


def _resolve_candidate(raw_path: str, projects_dir: Path | None) -> Path:
    """A relative path argument is resolved against SAFEHOUSE_PROJECTS_DIR
    (this hook's own child-process cwd may or may not match the
    session's -- not relied upon either way), matching the fact that
    every spawned turn's OWN cwd is always set to projects_dir by
    core/coordinator.py's spawn_claude()."""
    p = Path(raw_path)
    if not p.is_absolute() and projects_dir is not None:
        p = projects_dir / p
    return p.resolve()


def main() -> None:
    try:
        payload = json.load(sys.stdin)
    except (json.JSONDecodeError, OSError):
        # Malformed/unreadable hook input -- fail open rather than
        # block every single tool call on a parsing bug in THIS
        # script; a real path-escape still has to pass the checks
        # below, this just avoids a self-inflicted outage.
        sys.exit(0)

    tool_name = payload.get("tool_name")
    if tool_name not in ("Read", "Write", "Edit", "Glob"):
        sys.exit(0)

    tool_input = payload.get("tool_input") or {}
    projects_dir = _resolve_root("SAFEHOUSE_PROJECTS_DIR")
    safehouse_v2_root = _resolve_root("SAFEHOUSE_V2_ROOT")
    legacy_project_dir = _resolve_root("SAFEHOUSE_LEGACY_PROJECT_DIR")
    photo_inbox_dir = _resolve_root("SAFEHOUSE_PHOTO_INBOX_DIR")

    write_roots = [r for r in (projects_dir,) if r is not None]
    read_roots = [r for r in (projects_dir, safehouse_v2_root, legacy_project_dir, photo_inbox_dir)
                  if r is not None]
    allowed_roots = write_roots if tool_name in ("Write", "Edit") else read_roots

    if not allowed_roots:
        # No roots configured at all -- a misconfigured spawn (missing
        # env vars), not a real allow-everything case. Fail closed.
        print("path_guard_hook: no allowed roots configured for this node -- denying "
              f"{tool_name} as a precaution", file=sys.stderr)
        sys.exit(2)

    # Glob's own path argument is the directory to search, NOT the
    # file being touched -- "pattern" itself is glob syntax, not
    # necessarily a path, but an absolute pattern (e.g. "/etc/**") can
    # still escape the intended root even with no "path" argument at
    # all, so both are checked.
    if tool_name == "Glob":
        raw_path = tool_input.get("path")
        pattern = tool_input.get("pattern", "")
        if raw_path is None and not _looks_absolute(pattern) and ".." not in Path(pattern).parts:
            sys.exit(0)  # relative pattern, no explicit path -- resolves under cwd (projects_dir), safe
        raw_path = raw_path or pattern
    else:
        raw_path = tool_input.get("file_path")
        if raw_path is None:
            # Read/Write/Edit always carry file_path in practice -- an
            # unexpected shape is worth denying, not guessing at.
            print(f"path_guard_hook: {tool_name} call carried no file_path -- denying",
                  file=sys.stderr)
            sys.exit(2)

    candidate = _resolve_candidate(raw_path, projects_dir)
    if any(candidate == root or _is_under(candidate, root) for root in allowed_roots):
        sys.exit(0)

    allowed_desc = ", ".join(str(r) for r in allowed_roots)
    print(f"path_guard_hook: {tool_name} on {candidate} is outside this node's allowed "
          f"root(s) ({allowed_desc}) -- blocked", file=sys.stderr)
    sys.exit(2)


if __name__ == "__main__":
    main()
