"""Relay from Ted' (now the sole Gmail poller for tedassistent@gmail.com,
and -- as of 2026-12-11 -- the sole Twilio SMS webhook too) into the
LEGACY Ted transactor's own queue.db -- the reverse direction of
bayhouse's own stub_handoff.py (which hands production mail DOWN into a
stub/test node's queue). Here Ted' is upstream and legacy Ted is the
downstream receiver, same-machine, local sqlite write, no network
round-trip.

Deliberately does NOT import legacy Ted's own queue_db.py -- that's a
separate repo/venv on the same box, not a dependency this repo should
ever take on. Raw sqlite INSERT matching legacy's own schema exactly
(messages: channel, source, body, received_at -- see that repo's own
queue_db.py for the authoritative definition; mirrored here by direct
inspection, not guessed).

**Known, accepted gap**: legacy Ted's email_monitor.py/twilio_webhook.py
both transcribe audio attachments (voice_transcribe.py) before
enqueueing; this relay does not -- Ted' has no equivalent transcription
step today. A relayed message with an audio attachment arrives at
legacy Ted as text only, missing any voice content. Flagged, not
silently handled -- revisit if this actually comes up in practice.

**Routing mode** (core/config.py's NodeConfig has no field for this on
purpose -- see email_routing_mode() below): read fresh from a small
local file EVERY call, never cached, so Paul can flip it via a single
SSH'd `echo` with no process restart and no code deploy -- the whole
point of "fast and reliable in both directions" from his own ask.
Fails CLOSED to 'legacy_only' if the file is missing, empty, or
contains anything unrecognized -- a deployment glitch should never
silently leave live traffic routing to the new, less-proven path.
Despite the name, this one file/switch now gates BOTH channels
(email and, as of 2026-12-11, SMS) -- not renamed, since the file path
and the "Paul can flip it with one SSH'd echo" muscle memory already
exist; the name is a little dated but the mechanism is shared on
purpose rather than inventing a second switch for the second channel.
"""
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

VALID_MODES = ("new_primary", "legacy_only")
DEFAULT_MODE = "legacy_only"  # fail-closed


def email_routing_mode(mode_path: Path) -> str:
    try:
        raw = mode_path.read_text(encoding="utf-8").strip()
    except OSError:
        return DEFAULT_MODE
    return raw if raw in VALID_MODES else DEFAULT_MODE


def relay_to_legacy(legacy_queue_db_path: Path, source: str, subject: str, body_text: str,
                     channel: str = "email") -> None:
    """One raw INSERT into legacy Ted's own queue.db. `channel` defaults
    to 'email' (the original caller, transports/paul_email_transport.py)
    but is now a real parameter -- added 2026-12-11 so
    transports/twilio_webhook.py can relay with channel='text' instead,
    matching what legacy's own twilio_webhook.py would have written for
    this message had it received it itself. `subject` is email-only;
    pass "" for a channel with no subject concept (e.g. SMS) -- the
    Subject: prefix below is only applied when subject is truthy."""
    body = f"Subject: {subject}\n\n{body_text}" if subject else body_text
    conn = sqlite3.connect(str(legacy_queue_db_path), timeout=30)
    try:
        conn.execute("""
            CREATE TABLE IF NOT EXISTS messages (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                channel TEXT NOT NULL,
                source TEXT NOT NULL,
                body TEXT NOT NULL,
                received_at TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'unclaimed',
                claimed_at TEXT,
                error TEXT,
                retry_count INTEGER NOT NULL DEFAULT 0,
                next_retry_at TEXT
            )
        """)
        conn.execute(
            "INSERT INTO messages (channel, source, body, received_at) VALUES (?, ?, ?, ?)",
            (channel, source, body, datetime.now(timezone.utc).isoformat()),
        )
        conn.commit()
    finally:
        conn.close()
