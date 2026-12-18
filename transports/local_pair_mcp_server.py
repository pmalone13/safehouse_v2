"""Local-only MCP server (stdio transport, launched as a child process of
the spawned `claude -p` turn itself via --mcp-config/--strict-mcp-config)
exposing exactly one tool: call_pair(name, args).

Built 2026-12-18 to replace the `Bash(python aag_cli.py call ...)` path
for System Pairs (QueueMarkDone, ShpidLog, WaitForQueueOrTimeout,
CommitAllAndPush, etc.) in core/coordinator.py's spawn. That Bash
allowlist does a literal-prefix string match on the raw command with
ZERO tolerance for quoting/backslashes/`cd`-chaining -- confirmed live
via direct reproduction: a quoted path, a `cd X && python ...` chain,
and a Windows-backslash path were ALL silently denied despite being
functionally identical to the one exact phrasing that worked. That
fragility was breaking the STAY-ALIVE PROTOCOL's own continuity loop
mid-session (a denied call meant the turn couldn't self-claim the next
message and just exited). An MCP tool call is matched on tool NAME only
(`mcp__pair__call_pair`), never a raw command string, so there is no
formatting surface left for a turn to trip on.

NOT bound to any network interface -- stdio only, spawned as this turn's
own child process via --mcp-config and torn down with it. This is a
DIFFERENT thing from transports/mcp_server.py (the Tailscale-bound
server reachable by peer nodes for ask()/ping/status/run_action) -- per
Paul's explicit instruction, this one is reachable only by the local
spawn that launched it, not exposed to any peer.

Scope, deliberately narrow: only the high-frequency `call` path (what
STAY-ALIVE/SHPID protocols hammer every message and every ~240s idle
cycle) moved here. The AAG authoring commands (draft/publish/unpublish/
delete/run/list/status) are UNCHANGED and still reached via the existing
Bash allowlist -- those are low-frequency, conversational, human-
approved actions where an occasional "try again" is a minor annoyance,
not a continuity-breaking failure, so there was no reason to touch them.
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from mcp.server.mcpserver import MCPServer

from core import aag_runner
from core.config import load_config
from core.logging_setup import get_logger

log = get_logger("transports.local_pair_mcp_server")

CONFIG = load_config()
mcp = MCPServer("pair")


@mcp.tool()
def call_pair(name: str, args: dict) -> dict:
    """Calls the CURRENTLY PUBLISHED, certified snapshot of System/Local
    Pair `name` with `args` -- the exact same path scripts/aag_cli.py's
    own `call` subcommand uses (core.aag_runner.call_entry), just reached
    as an MCP tool call instead of a Bash subprocess invocation. Returns
    {"outcome": "done"|"blocked"|"error", "log_output": str,
    "result": <JSON-serializable or None>} -- identical shape to the CLI's
    own JSON output, so nothing about how a turn reads the result changes."""
    result = aag_runner.call_entry(
        name, "mcp-local", args, CONFIG.projects_dir,
        legacy_project_dir=CONFIG.legacy_project_dir,
        notify_address=CONFIG.aag_notify_address,
    )
    log.info("call_pair name=%s outcome=%s", name, result["outcome"])
    return result


if __name__ == "__main__":
    log.info("local_pair_mcp_server starting (stdio, local-only) for node '%s'", CONFIG.node_name)
    mcp.run(transport="stdio")
