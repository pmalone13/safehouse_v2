"""Picture-only MCP ask() hook. Added 2027-01-01 per Paul's direct
instruction (relayed by Rufus, queue id 1741/1742; reviewed in
projects/safehouseV2Design/photo_inbox_proposal.md): when an inbound
ask() call carries no real text and every attached file is a picture,
the picture(s) are saved straight to this node's own photo_inbox_dir
and the call returns immediately -- no queue row ever sits
'unclaimed', no Claude turn is spawned.

Deliberately scoped to the MCP ask() tool ONLY, on Paul's own explicit
instruction -- "the camera is really an extension of my comms with
Ted," and text/Twilio should NOT get this short-circuit; a picture
arriving over those channels keeps going through a real turn exactly
as it does today. transports/twilio_webhook.py and
transports/paul_email_transport.py are unaffected by this module's
existence -- only transports/mcp_server.py's ask() imports it.

Image detection is a magic-byte header check, not MIME/extension alone
-- per the design review's own point 5, a transport-supplied MIME type
isn't always trustworthy (the same reasoning core/voice_transcribe.py's
is_audio() already documents for audio), and this repo's own "plain
Python over managed platforms" philosophy rules out pulling in Pillow
for a check this narrow.
"""
import re
from datetime import datetime, timezone
from pathlib import Path

# JPEG/PNG/GIF are simple fixed-byte signatures; WEBP needs two
# separately-positioned checks (a RIFF container with "WEBP" at offset
# 8), so it's handled as its own branch below rather than forced into
# this tuple's single-prefix shape.
_IMAGE_SIGNATURES = (
    b"\xff\xd8\xff",          # JPEG
    b"\x89PNG\r\n\x1a\n",     # PNG
    b"GIF87a",                # GIF
    b"GIF89a",                # GIF
)


def is_image(data: bytes) -> bool:
    """Content-only check -- no filename/MIME consulted here. Every
    caller of this module already has the raw bytes in hand, so there's
    no reason to trust a transport's own (sometimes wrong) label."""
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return True
    return any(data.startswith(sig) for sig in _IMAGE_SIGNATURES)


def _safe_component(s: str, max_len: int = 100) -> str:
    # Same name-cleaning rule as core/file_storage.py's own
    # _safe_component() -- kept as a separate copy (not imported)
    # because this folder's write needs atomic temp-name-then-rename
    # hardening file_storage.save() doesn't have: unlike received_files/
    # (an internal audit store nothing tails live), this folder is meant
    # to be read/browsed live by Paul or Ted while a save may be in
    # progress, so a reader must never see a half-written file.
    s = re.sub(r"[^\w.\-]", "_", s or "unknown")
    return s[:max_len] or "unknown"


def save_photos(photo_inbox_dir: Path, files: list[tuple[str, bytes]]) -> list[str]:
    """files: [(original_filename, raw_bytes), ...]. Returns the
    absolute path each file was actually saved at, in the same order.
    Every save gets its own microsecond timestamp prefix (collisions
    can't happen, same convention as file_storage.save()) and is
    written to a temp name first, then renamed into place, so a file
    being read live is never observed half-written."""
    photo_inbox_dir.mkdir(parents=True, exist_ok=True)
    saved_paths = []
    for filename, data in files:
        ts = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%f")
        final_path = photo_inbox_dir / f"{ts}_{_safe_component(filename)}"
        tmp_path = final_path.with_name(f".{final_path.name}.tmp")
        tmp_path.write_bytes(data)
        tmp_path.rename(final_path)
        saved_paths.append(str(final_path))
    return saved_paths


def maybe_handle_photo_only(text: str, files: list[tuple[str, bytes]]) -> bool:
    """Returns True if this message qualifies as picture-only: no real
    text (empty/whitespace-only) AND at least one file AND every file
    is a real image by content. False means "handle this the normal
    way" -- the caller's own job, not this function's; it never raises
    and never touches disk itself."""
    if text and text.strip():
        return False
    if not files:
        return False
    return all(is_image(data) for _, data in files)
