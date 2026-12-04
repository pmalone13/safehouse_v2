"""Email inbound/outbound transport -- the store-and-forward fallback.
For any REGISTERED peer, subject/body are never read, only the
encrypted attachment (same discipline as the legacy Ted Protocol).
Fixed commands (ping/status/help/run_action) resolve immediately
inside poll_once() and never touch the queue; anything else -- a
free-form message, a real file -- is enqueued for the coordinator.

Two jobs per poll, since email can't block-and-wait the way the MCP
ask() tool does:
  1. ingest: find new encrypted attachments from registered peers,
     decrypt, dispatch fixed commands inline or enqueue everything else.
  2. deliver: find this node's own completed queue rows that arrived
     via 'email' and haven't been replied to yet, and send the reply.
"""
from pathlib import Path

from core import queue_db
from core.commands import parse
from core.config import load_peers
from core.dispatch import handle as handle_fixed_command
from core.logging_setup import get_logger
from transports import crypto, google_client

log = get_logger("transports.email_transport")


def _load_key(path: Path) -> bytes:
    return path.read_text().strip().encode("utf-8")


def ingest(service, node_name: str) -> int:
    """Returns the number of attachments processed."""
    processed = 0
    for peer_name, peer in load_peers().items():
        if not peer.email_address or not peer.fernet_key_path:
            continue
        key = _load_key(peer.fernet_key_path)
        messages = google_client.list_new_messages(
            service, query=f"from:{peer.email_address} has:attachment", max_results=10
        )
        for m in messages:
            detail = google_client.get_message_detail(service, m["id"])
            for att in detail["attachments"]:
                raw = google_client.download_attachment(service, m["id"], att["attachment_id"])
                try:
                    decrypted = crypto.decrypt_bytes(raw, key)
                except ValueError:
                    continue  # not decryptable with this peer's key -- not for us

                try:
                    text = decrypted.decode("utf-8")
                except UnicodeDecodeError:
                    text = None  # a real file, not text

                processed += 1
                if text is not None:
                    parsed = parse(text)
                    if parsed is not None:
                        command, arg = parsed
                        reply = handle_fixed_command(command, arg, node_name)
                        _send_reply(service, peer, key, reply)
                        continue
                    payload = {"peer": peer_name, "text": text, "files": []}
                else:
                    payload = {
                        "peer": peer_name, "text": f"File received: {att['filename']}",
                        "files": [{"filename": att["filename"], "content_bytes_b64": None}],
                    }
                    # The raw decrypted bytes are the real file content --
                    # stored in the queue payload as base64 so the
                    # coordinator's spawn can see the filename; actually
                    # writing it to disk is left to the handling turn via
                    # its own Write tool, same "parent never touches the
                    # bytes itself beyond this point" posture as the file
                    # size cap below implies.
                    import base64
                    payload["files"][0]["content_bytes_b64"] = base64.b64encode(decrypted).decode("ascii")
                queue_db.enqueue("email", peer_name, payload)
    return processed


def _send_reply(service, peer, key: bytes, reply_text: str) -> None:
    encrypted = crypto.encrypt_text(reply_text, key)
    google_client.send_message_with_attachment(
        service, peer.email_address, subject="", body_text="",
        attachment_bytes=encrypted, filename="reply.bin",
    )


def deliver_pending_replies(service) -> int:
    """Sends the reply for every completed 'email' message that hasn't
    been delivered yet. Separate from ingest() because a message's
    source (which peer to reply to) and encryption key were only known
    at ingest time -- re-derive them the same way here."""
    peers = load_peers()
    delivered = 0
    for row in queue_db.get_unreplied_done("email"):
        peer = peers.get(row["source"])
        if peer is None or not peer.email_address or not peer.fernet_key_path:
            log.warning("message id=%s has no resolvable peer '%s' to reply to", row["id"], row["source"])
            queue_db.mark_replied(row["id"])  # don't retry forever on a config error
            continue
        key = _load_key(peer.fernet_key_path)
        _send_reply(service, peer, key, row["reply"] or "(no reply text)")
        queue_db.mark_replied(row["id"])
        delivered += 1
    return delivered
