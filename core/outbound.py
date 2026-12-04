"""send() -- the one function a node calls to reach a peer, regardless
of transport. Tries MCP over Tailscale first (synchronous, richer);
falls back to email automatically if the peer's unreachable (asleep,
off-tailnet, Tailscale down). This is what makes email's store-and-
forward property a free fallback instead of a separately-built retry
queue: a failed MCP call just degrades to the slower, older path.
"""
from core.config import Peer
from core.logging_setup import get_logger
from transports import crypto, mcp_client

log = get_logger("core.outbound")


def send(peer: Peer, tool_name: str, gmail_service=None, **kwargs) -> str:
    if peer.tailscale_ip:
        try:
            return mcp_client.call_tool(peer.tailscale_ip, peer.mcp_port, tool_name, **kwargs)
        except Exception as exc:
            log.warning("MCP call to peer '%s' failed (%s) -- falling back to email", peer.name, exc)

    if not peer.email_address or not peer.fernet_key_path or gmail_service is None:
        raise RuntimeError(
            f"peer '{peer.name}' is unreachable over MCP and has no usable email fallback configured"
        )

    from transports import google_client

    key = peer.fernet_key_path.read_text().strip().encode("utf-8")
    text = tool_name if not kwargs else f"{tool_name} {kwargs.get('name') or kwargs.get('question', '')}"
    encrypted = crypto.encrypt_text(text, key)
    google_client.send_message_with_attachment(
        gmail_service, peer.email_address, subject="", body_text="",
        attachment_bytes=encrypted, filename="command.bin",
    )
    return "sent via email fallback (async -- no immediate reply)"
