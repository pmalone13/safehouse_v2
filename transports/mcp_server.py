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
import base64
import time

from mcp.server.mcpserver import MCPServer

from core import envelope, file_storage, photo_inbox, queue_db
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


def _wire_reply(row: dict) -> str:
    """Wraps a done/failed queue row's reply text into the node-to-node
    envelope before it ever crosses back out to a caller -- added
    2026-12-11 per Paul's direct instruction that ANY message, ask() or
    otherwise, carries a trailing {"ID", "context", "answersIds"} JSON
    block. answersIds is always [this row's own guid] -- a reply
    unambiguously answers the specific message that spawned it; context
    is inherited so a whole exchange keeps one label across replies."""
    text, _ = envelope.build(
        row["reply"] or "", context=row.get("context"),
        answers_ids=[row["guid"]] if row.get("guid") else [],
        guid=row.get("reply_guid"),
    )
    return text


@mcp.tool()
def ask(question: str, files: list[dict] | None = None, timeout_seconds: int = 180) -> str:
    """files, if given: [{"filename": str, "content_bytes_b64": str}, ...].
    Blocks up to timeout_seconds waiting for the coordinator to finish;
    past that, tells the caller to poll check_result() instead of
    hanging indefinitely (a slow retry/backoff cycle can legitimately
    take far longer than any caller should block on).

    `question` is expected to carry the node-to-node envelope (a
    trailing {"ID", "context", "answersIds"} JSON block, per
    core/envelope.py) -- gracefully degrades to a plain un-enveloped
    question if the caller doesn't send one yet, so an older peer isn't
    broken by this requirement."""
    # Real bug, found live 2026-12-19/20: this used to enqueue `files`
    # exactly as received -- raw content_bytes_b64 sitting in the queue
    # payload -- unlike every other transport (paul_email_transport.py,
    # twilio_webhook.py), which calls core/file_storage.py's save() at
    # ingest time and enqueues a {filename, stored_path} reference
    # instead. core/coordinator.py's build_prompt() only ever tells a
    # spawned turn the filename list, never raw base64 or a path -- so
    # a file sent via AskPeer's own file_path arg landed in the queue
    # correctly, but the receiving turn had no way to find its actual
    # content anywhere. Confirmed live: a real file-send round-tripped
    # with the filename visible but the content unreachable. Fixed by
    # materializing to received_files/ here too, matching every other
    # transport's own convention exactly.
    parsed = envelope.parse(question)
    decoded = [(f["filename"], base64.b64decode(f["content_bytes_b64"])) for f in (files or [])]

    # Picture-only short-circuit, added 2027-01-01 (queue id 1741/1742)
    # -- MCP ask() ONLY, per Paul's direct instruction: text/Twilio keep
    # handling a picture attachment through a real spawned turn,
    # unchanged. Checked BEFORE anything is written to received_files/
    # or enqueued as 'unclaimed' -- a live stay-alive session
    # self-claims via queue_db.claim_next() faster than this process
    # could otherwise intervene, so the gate has to run before the row
    # is ever visible as claimable, not after.
    if photo_inbox.maybe_handle_photo_only(parsed["message"], decoded):
        saved_paths = photo_inbox.save_photos(CONFIG.photo_inbox_dir, decoded)
        log.info("picture-only ask() -- saved %s file(s) to %s, no session spawned: %s",
                  len(saved_paths), CONFIG.photo_inbox_dir, [f for f, _ in decoded])
        noun = "picture" if len(saved_paths) == 1 else "pictures"
        reply = f"Saved {len(saved_paths)} {noun} to {CONFIG.node_name}'s photo inbox -- no reply needed."
        msg_id = queue_db.enqueue_done(
            "mcp", "peer", {"text": parsed["message"], "files": []}, reply,
            guid=parsed["guid"], context=parsed["context"], answers_ids=parsed["answers_ids"],
        )
        return _wire_reply(queue_db.get(msg_id))

    files_meta = []
    for filename, raw in decoded:
        stored_path = file_storage.save("mcp", "peer", filename, raw)
        files_meta.append({"filename": filename, "stored_path": stored_path})
    payload = {"text": parsed["message"], "files": files_meta}
    msg_id = queue_db.enqueue("mcp", "peer", payload, guid=parsed["guid"],
                              context=parsed["context"], answers_ids=parsed["answers_ids"])
    deadline = time.time() + timeout_seconds
    while time.time() < deadline:
        row = queue_db.get(msg_id)
        if row["status"] in ("done", "failed"):
            return _wire_reply(row)
        time.sleep(1)
    return f"still processing (queue id {msg_id}) -- call check_result({msg_id}) to poll for it"


@mcp.tool()
def check_result(queue_id: int) -> str:
    row = queue_db.get(queue_id)
    if row is None:
        return f"no such queue id: {queue_id}"
    if row["status"] in ("done", "failed"):
        return _wire_reply(row)
    return f"still {row['status']}"


if __name__ == "__main__":
    log.info("mcp_server starting for node '%s' on %s:%s",
              CONFIG.node_name, CONFIG.tailscale_ip, CONFIG.mcp_port)
    mcp.run(transport="streamable-http", host=CONFIG.tailscale_ip, port=CONFIG.mcp_port)
