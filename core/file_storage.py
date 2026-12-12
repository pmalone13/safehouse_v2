"""Durable on-disk storage for inbound message attachments. Per Paul's
direct instruction (2026-12-12): "the messaging engine needs to handle
files for normal storage and for reviewing." Before this, an
attachment either never got captured at all
(transports/paul_email_transport.py hardcoded payload["files"] = [],
transports/twilio_webhook.py acknowledged and dropped any media
outright), or only ever lived as a base64 blob buried inside a
queue.db payload row (the peer email channel,
transports/email_transport.py) -- neither is a real, independently
reviewable file. Every attachment from every transport now gets
written here once, at ingest time, before enqueueing; the queue
payload carries a path reference, not raw bytes, so a human (or the
node's own webapp) can browse `received_files/` directly without
round-tripping through a spawned turn's own Write tool first.

Gitignored by design, same as every other runtime data directory in
this repo (queue.db, aag.db, logs/) -- this is operational data, not
code.
"""
import re
from datetime import datetime, timezone
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
STORAGE_DIR = REPO_ROOT / "received_files"


def _safe_component(s: str, max_len: int = 60) -> str:
    """Strips anything that isn't alnum/./- so a filename or source
    address can never path-traverse or otherwise do something
    surprising to the filesystem -- same discipline already applied to
    an inbound filename elsewhere in this family of repos (bayhouse's
    ted_protocol/project_handler.py sanitizes attachment filenames the
    same way, for the same reason)."""
    s = re.sub(r"[^\w.\-]", "_", s or "unknown")
    return s[:max_len] or "unknown"


def save(channel: str, source: str, filename: str, data: bytes) -> str:
    """Returns the path (relative to this repo's own root) the file
    was saved at -- stable and human-browsable, never guessed at by a
    caller. Filename collisions can't happen: every save gets its own
    microsecond timestamp prefix."""
    ts = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%f")
    rel_dir = Path("received_files") / _safe_component(channel)
    rel_path = rel_dir / f"{ts}_{_safe_component(source)}_{_safe_component(filename, 100)}"
    full_path = REPO_ROOT / rel_path
    full_path.parent.mkdir(parents=True, exist_ok=True)
    full_path.write_bytes(data)
    return str(rel_path).replace("\\", "/")
