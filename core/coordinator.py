"""The one process that turns queued messages into Claude Code turns.
Ported from Ted's own coordinator.py (its retry/backoff/outage logic is
real, hard-won reliability code -- it exists because multi-day Claude
usage-limit outages genuinely dropped messages silently before it was
written).

**Stay-alive design, ported 2026-12-07 (the base was proven working end
to end, per the original docstring's own "revisit once proven" note).**
This file itself stays genuinely dumb, exactly like Ted's own: claim the
oldest unclaimed message, spawn ONE `claude -p` turn, wait for it to
finish, repeat -- never two running at once. What changed is that a
single spawn is now EXPECTED to stay alive and keep self-claiming
further messages as they arrive (via scripts/queue_cli.py's
has_pending/claim_next/mark_done -- never raw SQL, same single-mutation-
path precedent as scripts/aag_cli.py's relationship to aag.db) for as
long as its own CLAUDE.md-documented stay-alive protocol says to --
bounded by an idle window and a forced-restart ceiling, both passed into
the spawn's own environment below rather than hardcoded in prose that
could drift out of sync with reality. Because a turn can now legitimately
run for hours, SPAWN_TIMEOUT_SECONDS is a true "something is stuck"
tripwire, not a per-message ceiling.

Consequence: continuity within a busy stretch comes entirely from one
process staying alive, never from this file remembering a session_id to
resume later -- `spawn_claude()` never passes `--resume`, same as Ted's
own coordinator.py post-2026-10-30. Once a turn decides to stop, the next
message -- whenever it arrives -- always starts a brand-new, empty-context
session. What a turn actually does (when to keep watching vs. stop) is
NOT this file's concern -- that behavior contract lives in the node's own
CLAUDE.md (CLAUDE_node_template.md's STAY-ALIVE PROTOCOL section),
authored separately, same split Ted's own coordinator.py describes.

Why a per-message reply matters here specifically: the MCP ask() tool
(see transports/mcp_server.py) blocks on THIS message's own queue row
until it's done, then returns the row's `reply` field directly to the
waiting caller -- so mark_done() here (and in queue_cli.py, for a
self-claimed message) always needs real reply text, not just a bare
"done" flag.

Run standalone, long-lived:
    python core/coordinator.py
"""
import calendar
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path

from core import queue_db
from core.config import load_config
from core.logging_setup import get_logger

log = get_logger("core.coordinator")


def _parse_json_object(text: str, context: str) -> dict:
    """Extracts just the first complete JSON object from `text` and
    ignores anything trailing, rather than assuming the whole string is
    exactly one JSON document. Added after Ted found a real case of
    this in core/aag_evaluator.py's own spawn parsing (claude -p's
    stdout held a complete, valid JSON result followed by an unrelated
    trailing line -- looked like an MCP connector logging a diagnostic
    to stdout instead of stderr) and flagged that coordinator.py's own
    spawn parsing "should probably eventually get" the same defensive
    treatment, since it does the identical json.loads(proc.stdout)
    pattern on the same kind of CLI output."""
    decoder = json.JSONDecoder()
    try:
        obj, end_index = decoder.raw_decode(text)
    except json.JSONDecodeError as e:
        raise RuntimeError(f"{context}: could not find a valid JSON object in: {text!r}") from e
    trailing = text[end_index:].strip()
    if trailing:
        log.warning("%s: ignored %d byte(s) of trailing content after the JSON object: %r",
                    context, len(trailing), trailing[:200])
    return obj


# Constrains the spawn's own FINAL conversational output (what
# --output-format json's "result" field holds once the whole process
# exits) to exactly one field -- added 2026-12-11 after a real,
# reproducible failure: trusting the CLI's free-text final message as
# "the reply" let a turn narrate its own internal process/protocol
# mechanics (e.g. "now polling the queue in the background...") as if
# that narration WERE the answer, three different ways in three
# consecutive tries, despite increasingly explicit prose instructions
# telling it not to. A schema closes this structurally rather than by
# asking nicely: there is no "elsewhere" in the output for narration to
# hide, since only the labeled "message" field is ever extracted --
# same technique already proven in this repo by core/aag_evaluator.py's
# EVALUATE_JSON_SCHEMA. This governs the FALLBACK path only (see
# process_one() below) -- a compliant turn marks its own originating
# message done via queue_cli.py (same {"message": ...} shape, enforced
# in scripts/queue_cli.py's cmd_mark_done()) well before this schema's
# "final result" is ever captured.
FINAL_RESULT_JSON_SCHEMA = json.dumps({
    "type": "object",
    "properties": {"message": {"type": "string"}},
    "required": ["message"],
})

# Real, intermittent artifact already found once in this repo
# (core/aag_evaluator.py's own EVALUATE_JSON_SCHEMA spawns, 2026-12-06):
# a --json-schema-constrained field can come back with literal trailing
# "</message>\n</invoke>\n"-shaped text -- a structured-output
# serialization boundary leak, not a display artifact. Same defensive
# strip applied here on the same class of field for the same reason.
_TRAILING_TAG_ARTIFACT_RE = re.compile(r"(</\w+>\s*)+$")


def _extract_message(raw_result: str | None) -> str:
    """raw_result is the CLI's own final "result" string, which should
    be a JSON object shaped {"message": "..."} per FINAL_RESULT_JSON_SCHEMA
    above. Never raises -- a turn that somehow still produced plain
    prose (schema enforcement failing open, or an older claude binary)
    falls back to that raw text rather than losing the reply outright,
    but logs loudly since this means the structural fix didn't actually
    apply this time."""
    if not raw_result:
        return "(turn completed with no reply text)"
    try:
        parsed = _parse_json_object(raw_result, "spawn's --json-schema result")
        if isinstance(parsed, dict) and "message" in parsed:
            return _TRAILING_TAG_ARTIFACT_RE.sub("", parsed["message"]).rstrip()
    except RuntimeError:
        pass
    log.warning("spawn's final result was not the expected {\"message\": ...} shape -- "
                "using the raw text as-is: %r", raw_result[:300])
    return raw_result


# Real bug, found live 2026-12-12 on Rufus's node (a genuine crash,
# not a theoretical one): subprocess.run(["claude", ...]) with the
# default shell=False does NOT do Windows' usual PATH+PATHEXT
# resolution the way a cmd.exe prompt or shell=True would -- it only
# resolves a literal PE executable. Claude Code installed via npm on
# Windows is a `claude.cmd`/`claude.ps1` wrapper, not a .exe, so this
# failed outright with WinError 2 ("the system cannot find the file
# specified") the first time coordinator.py actually tried to spawn a
# turn on that node. Never reproduced on bill-v2-test purely because
# that machine's own Claude Code install happens to resolve to a real
# .exe on PATH (winget-installed) -- a difference in HOW Claude Code
# was installed, not a Rufus-specific bug. Fixed with shutil.which(),
# which performs the same PATHEXT-aware resolution a real shell would
# (checks .exe/.cmd/.bat/.ps1 in order) without needing shell=True at
# all -- no new shell-injection surface, argv is still passed as a
# real list. Falls back to the bare name unresolved if which() finds
# nothing, so the original (unhelpful on Windows, but at least
# unchanged) error behavior is preserved rather than silently masked.
CLAUDE_BIN = shutil.which(os.environ.get("SAFEHOUSE_CLAUDE_BIN", "claude")) \
    or os.environ.get("SAFEHOUSE_CLAUDE_BIN", "claude")

# Narrowed from blanket `bypassPermissions` 2026-12-18, per Paul's direct
# instruction: a spawn no longer gets raw/unrestricted Bash at all.
# Everything it needs that isn't a plain Read/Write/Edit/WebSearch/
# WebFetch call now has to go through scripts/aag_cli.py -- i.e. a
# published Pair (System or Local), never arbitrary shell. This is the
# same "let python call bash/system and permit through the Pair only"
# principle the AAG system already enforces one layer down (see
# core/aag_sandbox.py's new queue_*/shpid_*/git_commit_and_push
# functions, and safehouse_v2/system_pairs/ for the actual Pairs this
# unlocks -- CommitAllAndPush, QueueClaimNext/MarkDone/MarkFailed/
# HasPending, ShpidWhoami/Log/CheckInput/Cleanup). `aag_cli.py`'s own
# subcommands (draft/publish/unpublish/delete/run/call/list/status) are
# ALL still reachable -- that's deliberate, not an oversight: publish/
# unpublish/delete already enforce Paul's own approval in code
# (config.aag_authorized_approvers), so Bash access to the CLI itself
# doesn't weaken "no Pair gets active without my sayso" one bit, and
# keeping the full surface preserves the existing conversational AAG-
# authoring flow (CLAUDE_node_template.md's own AAG section) unchanged.
# `--permission-mode dontAsk` (not the bare default) is required
# alongside an explicit --allowedTools list for an unattended spawn --
# same proven pattern bayhouse's own text_monitor.py/voice_monitor.py
# reply-agent spawns already use: an unlisted tool call is denied
# outright, never left hanging on a prompt with no human to answer it.
PERMISSION_MODE = os.environ.get("SAFEHOUSE_PERMISSION_MODE", "dontAsk")

# AAG_CLI_PATH must be forward-slash, never Path's native Windows
# backslash form -- found live 2026-12-18: a `Bash(python C:\...\
# aag_cli.py *)` allowlist pattern (and the matching backslash-quoted
# command) silently never matched on this platform/CLI version,
# denying even the exact intended call every time, while the identical
# path with forward slashes matched reliably in repeated live spawns.
# Also: embedding the literal `$SAFEHOUSE_V2_ROOT` env-var text inside
# the Bash(...) pattern itself does NOT work either (tested, denied
# every time, quoted or not) -- the permission check matches on the
# UNEXPANDED command string, so an allowlist pattern needs the real
# resolved path, not a variable reference, and the prompt below must
# tell the spawn to type that exact same resolved path rather than
# `$SAFEHOUSE_V2_ROOT` for this one specific purpose.
AAG_CLI_PATH = (Path(__file__).resolve().parent.parent / "scripts" / "aag_cli.py").as_posix()

# LOCAL PAIR MCP TOOL, added 2026-12-18 (later the same day as the Bash
# narrowing above) -- replaces the Bash(python aag_cli.py call ...) path
# for System/Local Pair CALLS specifically (QueueMarkDone, ShpidLog,
# WaitForQueueOrTimeout, CommitAllAndPush, etc. -- the high-frequency
# mechanics STAY-ALIVE/SHPID PROTOCOL hammer every message and every
# ~240s idle cycle). Root cause, confirmed by direct reproduction: the
# Bash(...) allowlist above does a literal-PREFIX STRING match on the
# raw command with zero tolerance for quoting, backslashes, or
# `cd`-chaining -- a quoted path, a `cd X && python ...` chain, and a
# Windows-backslash path were all silently DENIED despite being
# functionally identical to the one bare phrasing that worked. That
# fragility was breaking the stay-alive loop's own continuity (a denied
# call meant a turn couldn't self-claim the next message and just
# exited) -- this is what Paul saw as "the session is not working."
# An MCP tool call is matched on tool NAME only (`mcp__pair__call_pair`),
# never a raw command string, so there's no formatting surface left to
# trip on. Deliberately scoped narrow, per Paul's own framing ("give
# pair access available to LOCAL session, not exposed out yet"): this
# is a stdio server, launched as the SPAWNED TURN'S OWN child process
# via --mcp-config/--strict-mcp-config below, never bound to any
# network interface -- a different thing entirely from
# transports/mcp_server.py (the Tailscale-bound server peers reach for
# ask()/ping/status). The AAG AUTHORING commands (draft/publish/
# unpublish/delete/run/list/status) are UNCHANGED and still reached via
# the Bash allowlist above -- those are low-frequency, human-approved,
# conversational actions where an occasional "try again" is a minor
# annoyance, not a continuity-breaking failure, so there was no reason
# to move them.
LOCAL_PAIR_MCP_SERVER_PATH = (
    Path(__file__).resolve().parent.parent / "transports" / "local_pair_mcp_server.py"
).as_posix()
# sys.executable, not a hardcoded venv path -- this process (coordinator.py)
# is itself always launched via this node's own venv interpreter (see
# scripts/run_node.py), so sys.executable IS the one guaranteed-correct
# interpreter with the `mcp` package installed, on ANY node/platform
# (Bill's Windows venv, Ted's/Rufus's own Linux venv) with no per-node
# path to hardcode or keep in sync.
#
# Deliberately NO .resolve() here -- real bug, found live 2026-12-19
# debugging Ted's own node: a Linux venv's bin/python3 is typically just
# a SYMLINK to the base system interpreter (confirmed on ted-v2:
# venv/bin/python3 -> /usr/bin/python3), unlike a Windows venv, which
# copies the real exe -- this is exactly why the bug never surfaced on
# Bill's own Windows box. sys.executable itself is already the correct,
# full venv-prefixed path (confirmed directly: running venv/bin/python3
# and printing sys.executable reports the venv path, unresolved) --
# calling .resolve() on it follows the symlink straight to the system
# interpreter, which has no idea the venv's site-packages (and therefore
# `mcp`) exist. That made every real coordinator-spawned turn's MCP
# "pair" server crash immediately with "ModuleNotFoundError: No module
# named 'mcp'" (CONNECTION_CLOSED from the client's point of view, with
# no indication of the real cause unless caught via `claude --debug=mcp`'s
# stderr capture) -- while a manual test hardcoding the venv path
# directly in --mcp-config worked fine, which is what made this so
# confusing to track down.
LOCAL_PAIR_MCP_PYTHON = Path(sys.executable).as_posix()

# PATH GUARD HOOK, added 2027-01-01 per Paul's direct instruction: a
# spawned turn's Read/Write/Edit/Glob had no real path restriction at
# all -- `ALLOWED_TOOLS` below only ever granted bare tool names, which
# CLAUDE_node_template.md's own "What you can do" section already
# documented honestly as "no sandboxing below the tool layer -- a trust
# boundary stated in writing, not a technical wall." Confirmed live,
# exactly as found on Ted: a turn could Read/Write anywhere the OS
# account running this process could reach (home directory, anything).
#
# Fixed with a real Claude Code PreToolUse hook (core/path_guard_hook.py),
# not a hand-rolled `Read(<pattern>)` permission rule -- confirmed by
# direct inspection of the installed CLI binary's own embedded help text
# that path-scoped permission rules exist, but their precedence against
# a broad deny-everything counterpart is not clearly documented, and
# getting that wrong either leaves the hole open or silently breaks
# every node's legitimate within-tree IO. A PreToolUse hook is plain
# Python deciding allow/deny, matching this repo's whole AAG/Pairs
# philosophy of "deterministic code decides, never the model's own
# judgment" -- and was verified LIVE before being wired in here: a real
# `claude -p` spawn with this hook configured was confirmed (via the
# CLI's own `permission_denials` field, not just the model's self-report)
# to allow a Read/Write inside the allowed root and block an identical
# call outside it, on both the Read+Glob root set and the
# stricter Write+Edit-only root set.
PATH_GUARD_HOOK_PATH = (Path(__file__).resolve().parent / "path_guard_hook.py").as_posix()
PATH_GUARD_HOOK_SETTINGS = json.dumps({
    "hooks": {
        "PreToolUse": [{
            "matcher": "Read|Write|Edit|Glob",
            "hooks": [{
                "type": "command",
                "command": f'"{LOCAL_PAIR_MCP_PYTHON}" "{PATH_GUARD_HOOK_PATH}"',
            }],
        }],
    },
})

ALLOWED_TOOLS = os.environ.get(
    "SAFEHOUSE_ALLOWED_TOOLS",
    # Real bug, found live 2026-12-19 on Ted's node: this used to
    # hardcode the bare word "python" -- works by accident on Bill's own
    # Windows venv (bare `python` resolves there) and on any Linux box
    # that happens to have a python->python3 symlink, but a stock Ubuntu
    # install has NO `python` on PATH at all, only `python3`. The spawn's
    # own Bash allowlist does a literal-PREFIX STRING match (see
    # AAG_CLI_PATH's docstring above), so a turn correctly using the real
    # interpreter (`python3`) got silently denied, and the literal,
    # allowlisted word `python` just failed outright with "command not
    # found" -- AAG authoring (draft/publish/unpublish/delete/run/list/
    # status) was unreachable via Bash on this node either way. Reusing
    # LOCAL_PAIR_MCP_PYTHON (the same already-correct, already-resolved
    # venv interpreter path used for the MCP server) fixes this the same
    # way the sys.executable fix did -- one real path, no per-node guess.
    #
    # Glob added 2026-12-19, live with Paul: found via a real confused
    # answer on Ted's node -- asked to list projects/, it had no tool
    # capable of a live directory listing at all (Read needs a known
    # file path; Bash is locked to the one aag_cli.py command family),
    # so it fell back to a hand-maintained reference index that can
    # drift from the real filesystem over time. Glob carries the exact
    # same boundary as Read/Write/Edit already do -- at the time this
    # was added, that boundary was prose-only (stated in CLAUDE.md, not
    # technically enforced); PATH_GUARD_HOOK_SETTINGS above (added
    # 2027-01-01) is what made it a real technical wall for all four
    # tools at once, not just Glob specifically.
    f"Read,Write,Edit,Glob,WebSearch,WebFetch,Bash({LOCAL_PAIR_MCP_PYTHON} {AAG_CLI_PATH} *),mcp__pair__call_pair",
)
POLL_INTERVAL_SECONDS = float(os.environ.get("SAFEHOUSE_POLL_INTERVAL_SECONDS", "5"))

# These two govern the IN-TURN stay-alive protocol documented in
# CLAUDE_node_template.md's STAY-ALIVE PROTOCOL section, not anything
# this file branches on directly -- defined here so there's one
# canonical place for the numbers (matching Ted's own coordinator.py),
# then inherited into the spawned `claude` subprocess's environment
# (see spawn_claude() below) so the turn reads them back rather than a
# hardcoded number in CLAUDE.md prose that could drift out of sync.
IDLE_WINDOW_SECONDS = float(os.environ.get("SAFEHOUSE_IDLE_WINDOW_SECONDS", "3600"))  # 1 hour
FORCED_RESTART_SECONDS = float(os.environ.get("SAFEHOUSE_FORCED_RESTART_SECONDS", "14400"))  # 4 hours

# A single spawn can now legitimately stay alive for hours (see the
# stay-alive protocol above), so this is a true "something is stuck"
# tripwire, not a per-message ceiling -- matches Ted's own ~25h value,
# set comfortably above the worst case (idle window + forced-restart
# ceiling, plus real working time).
SPAWN_TIMEOUT_SECONDS = float(os.environ.get("SAFEHOUSE_SPAWN_TIMEOUT_SECONDS", "90000"))  # ~25h
STALE_CLAIM_SECONDS = SPAWN_TIMEOUT_SECONDS + 300

MAX_RETRIES_OTHER = int(os.environ.get("SAFEHOUSE_MAX_RETRIES_OTHER", "5"))
MAX_RETRIES_USAGE_LIMIT = int(os.environ.get("SAFEHOUSE_MAX_RETRIES_USAGE_LIMIT", "15"))
RESET_BUFFER_SECONDS = 180
PROMPT_TOO_LONG_RETRY_SECONDS = 300
OTHER_BACKOFF_SECONDS = [120, 600, 1800, 3600, 3600]
USAGE_LIMIT_FALLBACK_BACKOFF_SECONDS = [1800, 3600, 7200, 14400, 28800]

_RESET_TIME_RE = re.compile(
    r"resets\s+(?:([A-Za-z]{3,9})\s+(\d{1,2}),\s*)?(\d{1,2})(?::(\d{2}))?\s*(am|pm)\s*\(UTC\)",
    re.IGNORECASE,
)
_MONTH_NUMBER = {}
for _i in range(1, 13):
    _MONTH_NUMBER[calendar.month_abbr[_i].lower()] = _i
    _MONTH_NUMBER[calendar.month_name[_i].lower()] = _i


@dataclass
class SpawnResult:
    session_id: str
    result_text: str | None
    raw: dict


def _now() -> datetime:
    return datetime.now(timezone.utc)


def classify_error(error: str) -> str:
    low = error.lower()
    if "session limit" in low or "weekly limit" in low:
        return "usage_limit"
    if "prompt is too long" in low:
        return "prompt_too_long"
    return "other"


def _parse_reset_time(error: str, now: datetime) -> datetime | None:
    m = _RESET_TIME_RE.search(error)
    if not m:
        return None
    month_name, day_str, hour_str, minute_str, ampm = m.groups()
    hour = int(hour_str) % 12
    if ampm.lower() == "pm":
        hour += 12
    minute = int(minute_str) if minute_str else 0

    if month_name is None:
        candidate = now.replace(hour=hour, minute=minute, second=0, microsecond=0)
        if candidate <= now:
            candidate += timedelta(days=1)
        return candidate

    month = _MONTH_NUMBER.get(month_name.lower())
    if month is None:
        return None
    day = int(day_str)
    try:
        candidate = now.replace(month=month, day=day, hour=hour, minute=minute,
                                 second=0, microsecond=0)
    except ValueError:
        return None
    if candidate <= now:
        try:
            candidate = candidate.replace(year=candidate.year + 1)
        except ValueError:
            return None
    return candidate


def compute_retry(error: str, retry_count: int) -> datetime | None:
    """Returns None once retries for this error's class are exhausted --
    caller should then treat the message as terminally failed."""
    now = _now()
    kind = classify_error(error)

    if kind == "usage_limit":
        if retry_count >= MAX_RETRIES_USAGE_LIMIT:
            return None
        reset_at = _parse_reset_time(error, now)
        if reset_at is not None:
            return reset_at + timedelta(seconds=RESET_BUFFER_SECONDS)
        delay = USAGE_LIMIT_FALLBACK_BACKOFF_SECONDS[
            min(retry_count, len(USAGE_LIMIT_FALLBACK_BACKOFF_SECONDS) - 1)
        ]
        return now + timedelta(seconds=delay)

    if kind == "prompt_too_long":
        if retry_count >= MAX_RETRIES_OTHER:
            return None
        return now + timedelta(seconds=PROMPT_TOO_LONG_RETRY_SECONDS)

    if retry_count >= MAX_RETRIES_OTHER:
        return None
    delay = OTHER_BACKOFF_SECONDS[min(retry_count, len(OTHER_BACKOFF_SECONDS) - 1)]
    return now + timedelta(seconds=delay)


def notify_outage(message_id: int, error: str, retry_count: int, next_retry_at: datetime) -> None:
    """Best-effort outage notice. No SMS/email wired up in this initial
    version (Twilio wasn't part of this build pass) -- just logs loudly
    so it's visible in the dashboard's log view. Replace with a real
    notify() call once a node has a channel worth notifying over."""
    log.warning(
        "OUTAGE: message id=%s attempt=%s error=%s next_retry=%s",
        message_id, retry_count + 1, error[:200], next_retry_at.isoformat(),
    )


def notify_terminal_failure(message_id: int, error: str, retry_count: int) -> None:
    log.error("TERMINAL FAILURE: message id=%s after %s attempts: %s",
              message_id, retry_count, error[:300])


def build_prompt(msg: dict, node_name: str, legacy_project_dir: Path | None = None) -> str:
    payload = msg["payload"]
    tag_note = (
        f"\nThis is a CONTROLLED TEST message (tag '{msg['tag']}', per Paul's "
        "TEST-tag convention) -- treat it like any other message, your reply "
        "will be visibly marked as a test reply automatically, you don't need "
        "to do that yourself.\n"
        if msg.get("tag") else ""
    )
    # Third cold-start file, added 2026-12-12 per Paul's direct
    # instruction (generalized from a hand-written per-node CLAUDE.md
    # directive into real config, via core.config.NodeConfig's own
    # legacy_project_dir field) -- a node's pre-safehouse_v2 legacy
    # repo, if one still exists on this machine. None/absent (the
    # default) keeps the original two-file instruction verbatim --
    # fully backward compatible, no behavior change for an
    # already-migrated node with nothing left to point at.
    if legacy_project_dir is not None:
        cold_start_instructions = (
            "Read THREE files before doing anything else: (1) the "
            "root CLAUDE.md in this directory (your own Projects repo -- who "
            "you're helping, your node-specific instructions), THEN (2) "
            "$SAFEHOUSE_V2_ROOT/CLAUDE.md (the shared safehouse_v2 runtime's "
            "own orientation doc -- architecture, mechanisms, known issues "
            f"across the whole system, not just this node), THEN (3) "
            f"{legacy_project_dir}/CLAUDE.md (this node's own pre-safehouse_v2 "
            "legacy repo -- still-relevant project/data context from before "
            "the migration, not yet ported into your own Projects repo). "
            "Wherever (1) and (3) disagree, (1) -- your own Projects repo -- "
            "is authoritative. Unlike (2), which is read-only background on "
            "the shared runtime you must NEVER write to or commit, (3) IS a "
            "real second read/write/commit target, same as (1) -- per Paul's "
            "direct instruction, this legacy repo (readable/writable at "
            "$SAFEHOUSE_LEGACY_PROJECT_DIR via Read/Write/Edit) gets the "
            "EXACT SAME commit-and-push treatment as your own Projects repo "
            "-- via CommitAllAndPush's own target='legacy' argument, see "
            "STAY-ALIVE PROTOCOL Step 0 below for exactly when/how. All three files, in that "
            "order, every cold start -- not just the first one, and not "
            "something to skip because it seems familiar."
        )
    else:
        cold_start_instructions = (
            "Read TWO files before doing anything else: (1) the "
            "root CLAUDE.md in this directory (your own Projects repo -- who "
            "you're helping, your node-specific instructions), THEN (2) "
            "$SAFEHOUSE_V2_ROOT/CLAUDE.md (the shared safehouse_v2 runtime's "
            "own orientation doc -- architecture, mechanisms, known issues "
            "across the whole system, not just this node). (2) is read-only "
            "background -- you must NEVER write to or commit anything under "
            "$SAFEHOUSE_V2_ROOT, that's the shared runtime every node runs, "
            "not yours to change. Both files, in that order, every cold "
            "start -- not just the first one, and not something to skip "
            "because it seems familiar."
        )
    return (
        f"A new message has arrived on channel '{msg['channel']}' from "
        f"'{msg['source']}' (queue id {msg['id']}) for node '{node_name}'.{tag_note}\n\n"
        f"Message:\n{payload.get('text', '')}\n\n"
        # Real bug, found live 2026-12-19/20: this only ever listed
        # filenames, never the actual stored_path core/file_storage.py's
        # save() returns (every transport -- email, Twilio, now MCP too
        # -- writes attachments there and puts {filename, stored_path}
        # in the payload). A turn had no reliable way to know WHERE to
        # Read a file it was told about by name only -- confirmed live,
        # a real file-send round-tripped with the filename visible but
        # no path to actually open it. Surfacing stored_path directly
        # fixes this for every channel, not just the one that happened
        # to surface it.
        f"Files attached this message: "
        f"{[{'filename': f.get('filename'), 'path': f.get('stored_path')} for f in payload.get('files', [])] or 'none'} "
        "-- 'path' (when present) is relative to $SAFEHOUSE_V2_ROOT (the shared runtime "
        "directory, NOT your own Projects repo here) -- found live 2026-12-20: a real test "
        "had to Glob its way to the right location after this said \"this repo's own root,\" "
        "which was wrong. Join it onto $SAFEHOUSE_V2_ROOT and use your Read tool on that.\n\n"
        "This is a cold start -- a brand-new session with no prior context "
        "(coordinator.py never resumes a session; every spawn starts cold "
        f"by design). {cold_start_instructions}\n\n"
        "PERMISSIONS, changed 2026-12-18 (twice), then again 2026-12-19 -- "
        "read this before using Bash OR the call_pair tool: Bash in this "
        "turn is restricted to EXACTLY one command family, for AAG "
        "AUTHORING only (draft/publish/unpublish/delete/run/list/status): "
        f"`{LOCAL_PAIR_MCP_PYTHON} {AAG_CLI_PATH} <subcommand> ...` -- "
        "nothing else will run (no raw git, no queue_cli.py/shpid_cli.py, "
        "no arbitrary shell). **Use these EXACT literal paths, both of "
        f"them** -- `{LOCAL_PAIR_MCP_PYTHON}` as the interpreter, "
        f"`{AAG_CLI_PATH}` as the script -- never the bare word `python` "
        "(found live 2026-12-19: a stock Ubuntu box has no `python` on "
        "PATH at all, only `python3`, and even `python3` would be denied "
        "since Bash permission matching needs the exact resolved "
        "interpreter path, not a generic command name) and never "
        "$SAFEHOUSE_V2_ROOT for the script path. Do NOT quote either path "
        "or chain the command with `cd`/`&&`/`;` -- Bash permission "
        "matching needs the exact resolved command as its own standalone "
        "invocation, with no formatting of any kind around it, or the "
        "call is silently denied.\n\n"
        "For every Pair CALL (the mechanics behind QueueMarkDone, "
        "QueueClaimNext, QueueHasPending, QueueMarkFailed, ShpidWhoami, "
        "ShpidLog, ShpidCheckInput, ShpidCleanup, CommitAllAndPush, "
        "WaitForQueueOrTimeout -- see CLAUDE.md's STAY-ALIVE/SHPID PROTOCOL "
        "sections for when to use each) -- changed AGAIN, later the same "
        "day, away from Bash entirely: use the `call_pair` MCP tool "
        "instead, e.g. `call_pair(name=\"QueueMarkDone\", args={\"id\": 123, "
        "\"reply\": \"...\"})`. It returns `{\"outcome\", \"log_output\", "
        "\"result\"}` directly -- no temp file, no --args-file, no Bash at "
        "all for this. (The first version of this instruction routed Pair "
        "calls through Bash too -- that turned out to be unreliable in "
        "production: the Bash allowlist's literal-prefix matching silently "
        "denied a quoted path or a `cd`-chained command, breaking the "
        "stay-alive loop's own continuity. `call_pair` is matched on tool "
        "name only, so there's nothing left to get the formatting of.) "
        "Read/Write/Edit/WebSearch/WebFetch are otherwise unrestricted "
        "within this directory tree (plus read-only access to "
        "$SAFEHOUSE_V2_ROOT and, if configured, "
        "$SAFEHOUSE_LEGACY_PROJECT_DIR/$SAFEHOUSE_PHOTO_INBOX_DIR) -- "
        "enforced by a real tool-layer hook now, not just a rule stated "
        "in prose, so there is no reason to attempt a path outside these "
        "roots.\n\n"
        "Once oriented, handle this message and produce a direct reply.\n\n"
        "IMPORTANT, read before replying: your reply is NOT whatever you say "
        "last in this conversation -- that old behavior proved unreliable. "
        "You must explicitly mark this message (queue id above) done "
        "yourself, per CLAUDE.md's STAY-ALIVE PROTOCOL Step 0, by calling "
        "`call_pair(name=\"QueueMarkDone\", args={\"id\": <id>, \"reply\": "
        "\"<your answer>\"})` -- nothing else in `reply`, no narration about "
        "this process, the queue, or what you're about to do next. A "
        "raw-text fallback exists if you forget, but it only fires because "
        "you forgot, and is logged as non-compliance -- never rely on it.\n\n"
        "After that, see CLAUDE.md's STAY-ALIVE PROTOCOL section for "
        "whether to keep watching for further messages before this turn "
        "actually ends."
    )


def spawn_claude(prompt: str, cwd: Path, legacy_project_dir: Path | None = None,
                  photo_inbox_dir: Path | None = None) -> SpawnResult:
    """Raises RuntimeError on any failure. Prompt goes through a real
    temp file, never a CLI arg or subprocess input= pipe -- a large
    prompt piped via input= can lose the race against the CLI's own
    short stdin-wait window.

    Real mojibake bug, found and root-caused 2026-12-05 (Ted first
    flagged it testing bill-v2-test; reproduced directly here):
    `claude -p --output-format json` always emits genuine UTF-8 on its
    stdout (confirmed via raw hex inspection -- an em-dash came back as
    the real 3-byte UTF-8 sequence e2 80 94), but `text=True` with no
    explicit `encoding=` decodes using `locale.getpreferredencoding()`,
    which on this Windows machine is cp1252, not UTF-8. cp1252 can
    decode any byte value without raising, so the mismatch never
    errors -- it just silently corrupts every non-ASCII character
    (confirmed: the same em-dash bytes decode as cp1252 into the
    classic "â€”" mojibake pattern instead of "—"). Explicit
    `encoding="utf-8"` closes this for good, matching how the stdin
    temp file above is already explicitly opened as UTF-8 -- this was
    the one remaining implicit/locale-dependent step in the whole spawn
    path."""
    # Generated fresh each spawn, not a committed file -- mirrors
    # AAG_CLI_PATH's own "compute the real path, never hardcode a
    # per-machine value" reasoning above. Written to its own temp file
    # (same cleanup discipline as the prompt temp file below) since
    # --mcp-config takes a file path, not inline JSON.
    mcp_config = {
        "mcpServers": {
            "pair": {
                "type": "stdio",
                "command": LOCAL_PAIR_MCP_PYTHON,
                "args": [LOCAL_PAIR_MCP_SERVER_PATH],
            }
        }
    }
    mcp_fd, mcp_config_path = tempfile.mkstemp(suffix=".mcp_config.json")
    with os.fdopen(mcp_fd, "w", encoding="utf-8") as f:
        json.dump(mcp_config, f)

    argv = [CLAUDE_BIN, "-p", "--output-format", "json", "--permission-mode", PERMISSION_MODE,
            "--allowedTools", ALLOWED_TOOLS, "--json-schema", FINAL_RESULT_JSON_SCHEMA,
            "--mcp-config", mcp_config_path, "--strict-mcp-config",
            "--settings", PATH_GUARD_HOOK_SETTINGS]
    fd, tmp_path = tempfile.mkstemp(suffix=".prompt.txt")
    # SAFEHOUSE_V2_ROOT: this repo's own absolute path, passed into the
    # spawned turn's environment so its prompt (CLAUDE_node_template.md's
    # AAG and STAY-ALIVE PROTOCOL sections) can reliably reference
    # scripts/aag_cli.py / scripts/queue_cli.py regardless of what each
    # node happens to name its sibling Projects directory (bill-v2-test
    # uses "projects", Ted uses "ted_projects", etc.).
    #
    # SAFEHOUSE_IDLE_WINDOW_SECONDS / SAFEHOUSE_FORCED_RESTART_SECONDS:
    # the two numbers governing the stay-alive protocol, read back by
    # the turn itself rather than trusting a hardcoded value in prose.
    #
    # SAFEHOUSE_SESSION_STARTED_AT: a real wall-clock timestamp set ONCE
    # here at spawn time -- a deliberate improvement over Ted's own "the
    # turn tracks elapsed time itself" approach, since a value passed via
    # the environment can't drift the way a model noting-and-recalling a
    # timestamp across many self-claimed messages might.
    env = {
        **os.environ,
        "SAFEHOUSE_V2_ROOT": str(Path(__file__).resolve().parent.parent),
        # Read by core/path_guard_hook.py -- the hook runs as the CLI's
        # own child process, so relying on it inheriting a cwd that
        # happens to match this spawn's `cwd=str(cwd)` below is an
        # assumption not worth making; pass it explicitly instead, same
        # reasoning as every other SAFEHOUSE_* value here.
        "SAFEHOUSE_PROJECTS_DIR": str(cwd),
        "SAFEHOUSE_IDLE_WINDOW_SECONDS": str(IDLE_WINDOW_SECONDS),
        "SAFEHOUSE_FORCED_RESTART_SECONDS": str(FORCED_RESTART_SECONDS),
        "SAFEHOUSE_SESSION_STARTED_AT": _now().isoformat(),
        # scripts/shpid_cli.py's `whoami` walks this process's own
        # ancestry looking for the real OS process running CLAUDE_BIN --
        # it needs the exact resolved path we ourselves launched (not a
        # bare "claude" name to re-search PATH for), since that's the
        # one value guaranteed to match the actual running executable's
        # path as the OS reports it.
        "SAFEHOUSE_CLAUDE_BIN_RESOLVED": str(Path(CLAUDE_BIN).resolve()) if os.path.exists(CLAUDE_BIN) else CLAUDE_BIN,
    }
    # SAFEHOUSE_LEGACY_PROJECT_DIR: same reasoning as SAFEHOUSE_V2_ROOT
    # above -- a real env var the turn can reliably reference via $VAR
    # in a bash command across a long stay-alive session, rather than
    # only ever appearing once in the original spawn prompt. Only set
    # when this node actually has a legacy repo configured; absent
    # entirely otherwise (no empty-string placeholder to misinterpret).
    if legacy_project_dir is not None:
        env["SAFEHOUSE_LEGACY_PROJECT_DIR"] = str(legacy_project_dir)
    # Read by core/path_guard_hook.py as a fourth allowed READ root --
    # added 2027-01-01 alongside the path-guard hook itself, so a turn
    # asked to look at something in its own node's picture inbox
    # (core/photo_inbox.py, MCP-only picture-only drops) isn't hard-
    # blocked by the same boundary this hook now enforces everywhere
    # else. Every node gets a real photo_inbox_dir by default (see
    # core/config.py), so this is set unconditionally whenever the
    # caller passes one, same as SAFEHOUSE_V2_ROOT above.
    if photo_inbox_dir is not None:
        env["SAFEHOUSE_PHOTO_INBOX_DIR"] = str(photo_inbox_dir)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(prompt)
        with open(tmp_path, "r", encoding="utf-8") as stdin_fh:
            proc = subprocess.run(
                argv, stdin=stdin_fh, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                cwd=str(cwd), text=True, encoding="utf-8", timeout=SPAWN_TIMEOUT_SECONDS, env=env,
            )
    finally:
        os.unlink(tmp_path)
        os.unlink(mcp_config_path)

    try:
        parsed = _parse_json_object(proc.stdout, "claude spawn's own CLI output")
    except RuntimeError as e:
        raise RuntimeError(f"{e} (returncode={proc.returncode}, stderr={proc.stderr!r})") from e

    if parsed.get("is_error"):
        raise RuntimeError(f"claude spawn returned is_error=True: {parsed.get('result')!r}")

    session_id = parsed.get("session_id")
    if not session_id:
        raise RuntimeError(f"claude spawn produced no session_id: {parsed!r}")

    return SpawnResult(session_id=session_id, result_text=_extract_message(parsed.get("result")), raw=parsed)


def process_one(msg: dict, node_name: str, projects_dir: Path,
                 legacy_project_dir: Path | None = None,
                 photo_inbox_dir: Path | None = None) -> None:
    prior_retries = msg.get("retry_count", 0) or 0
    tag = msg.get("tag")
    tag_prefix = f"[tag={tag}] " if tag else ""
    log.info("%sprocessing message id=%s channel=%s source=%s prior_retries=%s",
              tag_prefix, msg["id"], msg["channel"], msg["source"], prior_retries)
    try:
        result = spawn_claude(build_prompt(msg, node_name, legacy_project_dir), cwd=projects_dir,
                               legacy_project_dir=legacy_project_dir, photo_inbox_dir=photo_inbox_dir)
    except (subprocess.TimeoutExpired, RuntimeError) as e:
        # Real bug, found live 2026-12-11 (Rufus's own feedback message,
        # id=18, on bill-v2-test): a turn can correctly mark_done its
        # OWN originating message via queue_cli.py (Step 0), then
        # continue into the STAY-ALIVE PROTOCOL's own wait/self-claim
        # loop, and ONLY THEN hit an unrelated failure (confirmed here:
        # a genuine Claude usage-limit cutoff mid-session) -- at which
        # point spawn_claude() raises, and this except block used to
        # unconditionally overwrite an ALREADY-GOOD reply with
        # 'retry_pending', guaranteeing the message gets reprocessed
        # from scratch (a real second spawn, real cost) despite already
        # having a correct answer sitting in the row. Same "did the turn
        # already handle this" check as the success path below, just
        # needed here too -- a message already done/failed by the time
        # of a LATER failure must never be touched by that failure.
        row = queue_db.get(msg["id"])
        if row is not None and row["status"] in ("done", "failed"):
            log.info("%smessage id=%s already marked %s by the turn itself before a later "
                      "failure (%s) -- leaving it alone, not retrying an already-answered message",
                      tag_prefix, msg["id"], row["status"], str(e)[:200])
            return
        error = str(e)
        retry_count = prior_retries + 1
        log.warning("%smessage id=%s failed (attempt %s): %s", tag_prefix, msg["id"], retry_count, error)
        next_retry_at = compute_retry(error, prior_retries)
        if next_retry_at is None:
            queue_db.mark_failed(msg["id"], error)
            notify_terminal_failure(msg["id"], error, retry_count)
            return
        queue_db.mark_retry_pending(msg["id"], error, retry_count, next_retry_at.isoformat())
        notify_outage(msg["id"], error, retry_count, next_retry_at)
        return

    # Real bug, found 2026-12-11 testing bill-v2-test's first genuine
    # cross-node ask(): trusting the CLI's own free-text final message
    # as "the reply" is unreliable -- a turn narrated its stay-alive
    # intentions ("now polling in the background...") as if that
    # narration were the answer, then exited immediately, making the
    # claim false. The CLAUDE_node_template.md STAY-ALIVE PROTOCOL now
    # requires every turn to mark ITS OWN originating message done via
    # queue_cli.py's mark_done, same mechanism already used for a
    # self-claimed message -- a real, mechanical action, not a trusted
    # last-words guess. This raw-result fallback only fires if the
    # turn never did that (an older/non-compliant node CLAUDE.md, or a
    # turn that genuinely forgot) -- logged loudly since silent
    # non-compliance is exactly what this fallback exists to catch.
    row = queue_db.get(msg["id"])
    if row is not None and row["status"] in ("done", "failed"):
        log.info("%smessage id=%s already marked %s by the turn itself, session=%s",
                  tag_prefix, msg["id"], row["status"], result.session_id)
        queue_db.clear_outage_notice()
        return
    log.warning("%smessage id=%s: turn never mark_done'd its own originating message "
                "(session=%s) -- falling back to the CLI's raw final result text",
                tag_prefix, msg["id"], result.session_id)
    reply = result.result_text or "(turn completed with no reply text)"
    queue_db.mark_done(msg["id"], reply)
    log.info("%smessage id=%s done (fallback path), session=%s", tag_prefix, msg["id"], result.session_id)
    queue_db.clear_outage_notice()


def main() -> None:
    config = load_config()
    log.info("coordinator starting for node '%s' (poll=%ss, spawn_timeout=%ss, projects_dir=%s, "
              "legacy_project_dir=%s)",
              config.node_name, POLL_INTERVAL_SECONDS, SPAWN_TIMEOUT_SECONDS, config.projects_dir,
              config.legacy_project_dir)

    while True:
        requeued = queue_db.requeue_due_retries()
        if requeued:
            log.info("requeued %s message(s) whose retry delay elapsed", requeued)

        recovered = queue_db.requeue_stale_claimed(int(STALE_CLAIM_SECONDS // 60) or 1)
        if recovered:
            log.warning("recovered %s message(s) stuck in 'claimed'", recovered)

        msg = queue_db.claim_next(config.node_name)
        if msg is not None:
            process_one(msg, config.node_name, config.projects_dir, config.legacy_project_dir,
                        config.photo_inbox_dir)
            continue

        time.sleep(POLL_INTERVAL_SECONDS)


if __name__ == "__main__":
    main()
