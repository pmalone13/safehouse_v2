"""send() -- the one function a node calls to reach a peer, regardless
of transport. Tries MCP over Tailscale first (synchronous, richer);
falls back to email automatically if the peer's unreachable (asleep,
off-tailnet, Tailscale down). This is what makes email's store-and-
forward property a free fallback instead of a separately-built retry
queue: a failed MCP call just degrades to the slower, older path.
"""
from core import envelope
from core.config import Peer
from core.logging_setup import get_logger
from transports import crypto, mcp_client

log = get_logger("core.outbound")


def send(peer: Peer, tool_name: str, gmail_service=None, **kwargs) -> str:
    # Real bug, found live 2026-12-19: ask()'s own reply is wrapped in
    # core/envelope.py's wire format (a trailing "--safehouse-meta--"
    # JSON block) for the THREADING side's benefit -- the receiving
    # node's ask()/check_result() implementation needs it. But nothing
    # on THIS side (the caller that just placed the call and is about to
    # hand the reply on to a human, e.g. via AskPeer) ever stripped it
    # back off, so a raw envelope leaked straight into a human-facing
    # reply. envelope.parse() never raises and passes an un-enveloped
    # string through unchanged (ping/status replies, which are
    # deliberately never wrapped per envelope.py's own docstring), so
    # applying it unconditionally here is safe for every tool_name, not
    # just ask().
    if peer.tailscale_ip:
        try:
            raw = mcp_client.call_tool(peer.tailscale_ip, peer.mcp_port, tool_name, **kwargs)
            return envelope.parse(raw)["message"] if isinstance(raw, str) else raw
        except Exception as exc:
            log.warning("MCP call to peer '%s' failed (%s) -- falling back to email", peer.name, exc)

    if not peer.email_address or not peer.fernet_key_path or gmail_service is None:
        raise RuntimeError(
            f"peer '{peer.name}' is unreachable over MCP and has no usable email fallback configured"
        )

    # Real gap, found live 2026-12-19 building file-send support: the
    # email fallback below only ever encrypts a short text command, it
    # has no attachment path at all. Silently sending a file-less
    # message when MCP fails would lose the file without any sign
    # anything went wrong -- raise instead, so a caller finds out now.
    if kwargs.get("files"):
        raise RuntimeError(
            f"peer '{peer.name}' is unreachable over MCP and the email fallback has no file-attachment "
            "support -- the file was NOT sent, not silently dropped"
        )

    from transports import google_client

    key = peer.fernet_key_path.read_text().strip().encode("utf-8")
    text = tool_name if not kwargs else f"{tool_name} {kwargs.get('name') or kwargs.get('question', '')}"
    encrypted = crypto.encrypt_text(text, key)
    google_client.send_message_with_attachment(
        gmail_service, peer.email_address, subject=google_client.PEER_EMAIL_SUBJECT, body_text="",
        attachment_bytes=encrypted, filename="command.bin",
    )
    return "sent via email fallback (async -- no immediate reply)"
