"""MCP server -- the primary transport, bound to this node's Tailscale
IP. Fixed commands (ping/status/help/run_action) resolve synchronously
inside the tool call itself: no Claude spawn, no queue, logged via
core.dispatch exactly like the email transport's inline path. ask()
is the one tool that touches the queue and spawns a disposable
session, since it's the only path slow enough to need it -- it
enqueues, then blocks reading the SAME queue row back until the
coordinator marks it done (or a bounded wait elapses, in which case it
tells the caller to poll check_result() instead of hanging forever).

Encryption is inherited from Tailscale's own WireGuard transport --
no extra app-level layer here (Paul's explicit call, 2026-12; the email
transport keeps Fernet since it crosses the open internet, this
doesn't).

Verified against the installed `mcp` package (v2.x) via direct
introspection before writing this -- that SDK's transport API has
changed across major versions (FastMCP -> MCPServer, module/function
renames), so re-check this against whatever version is actually
installed if this ever breaks on another node's setup.
"""
import time

from mcp.server.mcpserver import MCPServer

from core import queue_db
from core.config import load_config
from core.dispatch import handle as handle_fixed_command
from core.logging_setup import get_logger

log = get_logger("transports.mcp_server")

CONFIG = load_config()
mcp = MCPServer(CONFIG.node_name)


@mcp.tool()
def ping() -> str:
    return handle_fixed_command("ping", None, CONFIG.node_name)


@mcp.tool()
def status() -> str:
    return handle_fixed_command("status", None, CONFIG.node_name)


@mcp.tool()
def help() -> str:
    return handle_fixed_command("help", None, CONFIG.node_name)


@mcp.tool()
def run_action(name: str) -> str:
    return handle_fixed_command("run_action", name, CONFIG.node_name)


@mcp.tool()
def ask(question: str, files: list[dict] | None = None, timeout_seconds: int = 180) -> str:
    """files, if given: [{"filename": str, "content_bytes_b64": str}, ...].
    Blocks up to timeout_seconds waiting for the coordinator to finish;
    past that, tells the caller to poll check_result() instead of
    hanging indefinitely (a slow retry/backoff cycle can legitimately
    take far longer than any caller should block on)."""
    payload = {"text": question, "files": files or []}
    msg_id = queue_db.enqueue("mcp", "peer", payload)
    deadline = time.time() + timeout_seconds
    while time.time() < deadline:
        row = queue_db.get(msg_id)
        if row["status"] in ("done", "failed"):
            return row["reply"] or ""
        time.sleep(1)
    return f"still processing (queue id {msg_id}) -- call check_result({msg_id}) to poll for it"


@mcp.tool()
def check_result(queue_id: int) -> str:
    row = queue_db.get(queue_id)
    if row is None:
        return f"no such queue id: {queue_id}"
    if row["status"] in ("done", "failed"):
        return row["reply"] or ""
    return f"still {row['status']}"


if __name__ == "__main__":
    log.info("mcp_server starting for node '%s' on %s:%s",
              CONFIG.node_name, CONFIG.tailscale_ip, CONFIG.mcp_port)
    mcp.run(transport="streamable-http", host=CONFIG.tailscale_ip, port=CONFIG.mcp_port)
