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
import re
from pathlib import Path

from core import envelope, file_storage, queue_db, voice_transcribe
from core.commands import parse
from core.config import load_peers
from core.dispatch import handle as handle_fixed_command
from core.logging_setup import get_logger
from transports import crypto, google_client

log = get_logger("transports.email_transport")

# Real, costly incident, 2026-12-27/28: a stay-alive turn handling a
# queued peer message is structurally required to produce a non-empty
# reply (core/queue_db.py's mark_done() raises otherwise -- deliberate,
# for audit reasons unrelated to this). That's fine for a real message,
# but a reply as thin as "Got it, no reply needed" is STILL a reply --
# and the receiving peer's own node treats ANY inbound message as
# something to acknowledge, so it replies with its own bare "Ack.",
# which this node then (before this fix) dutifully enqueued and
# answered again, forever. Ran from queue id ~1609 through 1719+ over
# ~36 hours (accelerating toward the end, one exchange every ~2 min)
# before being caught and killed here. Flagged to Paul at qid 1612,
# unresolved for days since no single turn's reply phrasing could fix
# a loop that's actually a property of the transport, not of what any
# one turn says.
#
# Fix: recognize a bare acknowledgment-and-nothing-else deterministically,
# in the transport, BEFORE it ever reaches the queue/a spawned turn --
# same "never enqueue this, handle it inline" treatment already given to
# fixed commands below, except the correct action here is to send
# NOTHING back. Silence can't be Acked.
#
# Split on sentence-ending punctuation and require EVERY resulting
# clause to be one of a small set of pure-acknowledgment phrases, rather
# than one fixed regex over the whole string -- a real reply observed
# in this exact incident ("Got it. No reply needed to this one.") is
# two clauses, both content-free; a message that merely OPENS with
# "Ack" but goes on to ask a real question, or a longer closing message
# that still states real content (e.g. "Acknowledged -- consensus
# noted, nothing further needed from this side either"), has a clause
# that fails this match and is correctly left to enqueue normally.
_ACK_CLAUSE_RE = re.compile(
    r"^("
    r"ack|ack received|acknowledged|confirmed|understood|noted|got it"
    r"|closed out( on (this|my) end( too)?)?"
    r"|no (further )?reply (is )?needed( to this one)?"
    r")$",
    re.IGNORECASE,
)


def _is_bare_ack(text: str) -> bool:
    clauses = [c.strip() for c in re.split(r"[.\n!]+", text) if c.strip()]
    return bool(clauses) and all(_ACK_CLAUSE_RE.match(c) for c in clauses)

# Real, costly incident, 2026-12-11/12, TWO layers deep:
#
# Layer 1 (fixed first): this function had ZERO deduplication of any
# kind -- no _seen_ids, no external_id, nothing. Its own query
# (`from:<peer> has:attachment`, no time bound) matches the SAME
# already-processed email again on every single poll cycle forever,
# since nothing about sending/reading the email changes it. The moment
# a real peer key got configured for Ted, this re-decrypted and
# re-enqueued his one cover-note email roughly every 30s for over an
# hour -- 1399 duplicate queue rows, 5 of which actually completed and
# sent 5 duplicate encrypted replies to Ted's real inbox before it was
# caught and killed. Fixed with _seen_ids (cheap same-process skip)
# plus external_id (persisted backstop surviving a restart) -- same
# two-layer fix paul_email_transport.py's own self-send-loop/dedup
# fixes already used, applied here for the first time since this
# transport had never been live-tested against a real configured peer
# key before.
#
# Layer 2 (found testing layer 1's own fix, same incident): fixing
# per-message dedup was NOT enough on its own. The very next restart
# re-enqueued a FRESH batch of ~30 more messages -- not the same cover
# note repeating, but genuinely distinct, OLDER emails from Ted's real
# multi-week history with psmalone13@gmail.com, all now decrypting
# successfully for the first time now that the key exists. This
# function had no concept of "ignore whatever already existed before
# this node started" at all -- paul_email_transport.py's own _seeded
# baseline-capture step (added at its very first build) is exactly the
# missing piece; this transport simply never got it, because every
# previous poll against a real peer key either failed outright (no key
# configured) or, during the live incident, only ever re-matched the
# SAME one recent email, never surfacing how large the real backlog
# problem was. Fixed per-PEER (not once globally) so a peer whose key
# gets configured later, while this process keeps running -- exactly
# what happened here -- gets its own backlog seeded on first encounter,
# not just at process startup.
#
# PERSISTED 2027-01-01 -- real incident on Rufus (queue id 1738): both
# _seen_ids and _seeded_peers below lived ONLY in memory, so every
# process restart was indistinguishable from "this peer's true first
# contact" -- a peer email that arrived while the node was off got
# silently seeded away (not enqueued) on the very next start, with no
# warning to Paul or the sender. _seen_ids/_seeded_peers are now a
# same-process fast path layered on top of queue_db's transport_baseline/
# transport_seen tables (source_key=f"email_peer:{peer_name}"), which
# survive a restart -- see core/queue_db.py's own comment for why this
# is two tables, not one.
_seen_ids: set[str] = set()
_seeded_peers: set[str] = set()

# Gmail's own system label id for Inbox -- stable, documented by Google,
# never looked up via google_client.get_label_id() (that lookup is for
# user-created labels only, e.g. "safehousepeer" below).
_INBOX_LABEL_ID = "INBOX"


def _load_key(path: Path) -> bytes:
    return path.read_text().strip().encode("utf-8")


def _move_to_processed(service, message_id: str, processed_label_id: str | None) -> None:
    """Added 2026-12-26 per Paul's direct instruction: every encrypted
    peer message ingest() ever handled just stayed sitting in Inbox
    forever -- unlike transports/paul_email_transport.py's own
    _move_to_processed(), nothing here ever archived a processed
    message. Paul is adding one shared label ("safehousepeer") to every
    node's Gmail account by hand; this removes the message from Inbox
    and applies that label once it's actually been handled. A no-op if
    the label hasn't been resolved (not yet created in this account, or
    peer_email_processed_label unset) -- same "feature absent until the
    label actually exists" posture paul_email_transport.py already uses."""
    if processed_label_id is None:
        return
    google_client.move_message_label(service, message_id, _INBOX_LABEL_ID, processed_label_id)


def ingest(service, node_name: str, processed_label_id: str | None = None) -> int:
    """Returns the number of attachments processed."""
    processed = 0
    for peer_name, peer in load_peers().items():
        if not peer.email_address or not peer.fernet_key_path:
            continue
        try:
            key = _load_key(peer.fernet_key_path)
        except OSError as exc:
            # A missing/unreadable key file for ONE peer (e.g. not yet
            # generated/shared) must not kill ingest for every other
            # peer -- found live on ted-v2: fernet_bill.txt/fernet_rufus.txt
            # don't exist yet, which was failing this whole function with
            # no try/except at all. Skip just this peer, retry next poll
            # once the key actually exists.
            log.warning("skipping peer %r this cycle -- can't read key file %s: %s",
                        peer_name, peer.fernet_key_path, exc)
            continue
        # subject:{PEER_EMAIL_SUBJECT} added 2026-12-26, replacing an
        # earlier peer.can_send-based "skip this peer's scan entirely"
        # gate that turned out to be actively wrong: Rufus (can_send=False,
        # shares Paul's own sending address) still correctly REPLIES
        # when Bill messages him first -- confirmed live, a real
        # Fernet-decryptable reply from Rufus's own node got misrouted
        # into the Paul-facing channel instead, because the old gate
        # skipped looking for it at all. Tightening the query itself
        # (every peer email now carries this fixed subject, see
        # google_client.PEER_EMAIL_SUBJECT's own docstring) correctly
        # excludes Paul's own real mail from this scan WITHOUT also
        # excluding a receive-only peer's genuine replies -- the actual
        # goal the removed gate was trying (and failing) to serve.
        messages = google_client.list_new_messages(
            service, query=f"from:{peer.email_address} has:attachment subject:{google_client.PEER_EMAIL_SUBJECT}",
            max_results=10,
        )

        source_key = f"email_peer:{peer_name}"
        if peer_name not in _seeded_peers:
            if not queue_db.is_baseline_seeded(source_key):
                # Genuinely no saved baseline for this peer -- either a
                # real first contact, or this node's first start since
                # the baseline-persistence fix landed (queue id 1738).
                # Mark every currently-matching message+attachment as
                # already-seen, in BOTH the fast-path set and the
                # persisted table, WITHOUT decrypting or enqueueing any
                # of it, so this poll never replays a peer's entire
                # pre-existing mailbox history as if it were brand new.
                seeded_count = 0
                for m in messages:
                    detail = google_client.get_message_detail(service, m["id"])
                    for idx in range(len(detail["attachments"])):
                        dedup_id = f"{m['id']}:{idx}"
                        _seen_ids.add(dedup_id)
                        queue_db.mark_seen(source_key, dedup_id)
                        seeded_count += 1
                queue_db.set_baseline_seeded(source_key)
                log.info("no saved baseline found for peer %r -- seeding now (either a genuine "
                          "first contact, or this node's first start since the baseline-persistence "
                          "fix landed -- see queue id 1738) -- %s existing attachment(s) marked "
                          "seen, none enqueued", peer_name, seeded_count)
                _seeded_peers.add(peer_name)
                continue
            # A saved baseline already exists (this peer was seeded by
            # an earlier process run) -- don't re-seed, and don't skip
            # this poll: fall through to the main loop below, which
            # relies on queue_db.is_seen() to correctly skip whatever
            # was already handled before this restart.
            _seeded_peers.add(peer_name)

        for m in messages:
            detail = google_client.get_message_detail(service, m["id"])
            # Tracks whether THIS poll actually handled something new on
            # this message, as opposed to re-matching an already-fully-
            # processed message that still shows up forever in the
            # from:+has:attachment search (that query has no time bound,
            # see the module-level incident comment above) -- without
            # this, every already-archived message would get a wasted
            # move_message_label() API call on every single poll, forever.
            handled_something_new = False
            for idx, att in enumerate(detail["attachments"]):
                # One Gmail message can carry multiple attachments
                # (confirmed real: Ted's own cover-note email had two),
                # so the dedup key must be per-ATTACHMENT, not just
                # per-message, or a second real attachment on the same
                # email would be wrongly skipped as "already seen."
                #
                # Real bug, found live 2026-12-11/12 testing THIS SAME
                # fix: Gmail's own attachmentId is NOT stable across
                # repeated messages.get() calls for the identical
                # message -- confirmed empirically (two consecutive
                # calls for the same message returned two completely
                # different attachmentId strings each time). The
                # original version of this dedup key included
                # attachment_id directly, which meant it was never
                # actually the same value twice -- every "dedup" check
                # silently failed, and the entire fix above (both the
                # per-message _seen_ids/external_id layer AND the
                # per-peer baseline-seeding layer) was ineffective
                # despite passing an isolated unit test, because that
                # test mocked attachment_id as a fixed string and never
                # exercised the real API's actual instability. Fixed by
                # keying on the attachment's INDEX within this message
                # instead (stable -- MIME part ordering doesn't change
                # between fetches of the same message), used ONLY for
                # dedup; the real, freshly-fetched attachment_id is
                # still what's passed to download_attachment() below.
                dedup_id = f"{m['id']}:{idx}"
                if dedup_id in _seen_ids or queue_db.is_seen(source_key, dedup_id):
                    continue
                handled_something_new = True
                _seen_ids.add(dedup_id)
                # Persisted immediately, before the decrypt attempt --
                # so an undecryptable attachment, a fixed-command reply,
                # and a dropped bare ack are all recorded here exactly
                # the same as a real enqueue (queue_db.enqueue()'s own
                # external_id dedup below is a belt-and-suspenders
                # backstop for the real-enqueue path specifically, not
                # a substitute for this).
                queue_db.mark_seen(source_key, dedup_id)
                raw = google_client.download_attachment(service, m["id"], att["attachment_id"])
                try:
                    decrypted = crypto.decrypt_bytes(raw, key)
                except ValueError:
                    continue  # not decryptable with this peer's key -- not for us

                try:
                    text = decrypted.decode("utf-8")
                except UnicodeDecodeError:
                    text = None  # a real file, not text

                # Single-audio-file handling, added 2026-12-12 per
                # Paul's direct instruction ("port to the general
                # system... if the inbound receives a single file that
                # is audio, it should convert to text and handle as
                # normal"). "Single" here means this message's ONLY
                # attachment -- a message with several attachments
                # still enqueues each one separately below, unchanged,
                # since there's no one message to merge a transcript
                # into in that case. stored_path is captured once here
                # (file_storage.save() never runs twice for the same
                # attachment) and reused below if transcription doesn't
                # pan out.
                stored_path = None
                if text is None:
                    stored_path = file_storage.save("email", peer_name, att["filename"], decrypted)
                    if len(detail["attachments"]) == 1 and \
                            voice_transcribe.is_audio(att.get("mime_type"), att["filename"]):
                        try:
                            transcript = voice_transcribe.transcribe(decrypted, att["filename"])
                        except RuntimeError as exc:
                            log.warning("peer %r attachment %r: audio transcription failed: %s -- "
                                        "handled as a plain file instead", peer_name, att["filename"], exc)
                            transcript = ""
                        if transcript:
                            text = transcript
                            log.info("peer %r: transcribed audio attachment %r to %s char(s) of text",
                                      peer_name, att["filename"], len(transcript))

                processed += 1
                env = None
                if text is not None:
                    # Node-to-node envelope, added 2026-12-11 per Paul's
                    # direct instruction -- parsed first so fixed-command
                    # detection below still works even if the sending
                    # peer envelopes EVERY message, "ping" included.
                    # Gracefully degrades (a fresh local guid, empty
                    # context/answersIds) against an older peer that
                    # doesn't speak this convention yet.
                    env = envelope.parse(text)
                    message_text = env["message"]
                    parsed = parse(message_text)
                    if parsed is not None:
                        command, arg = parsed
                        # Fixed commands stay UNENVELOPED on the way out,
                        # same scoping as MCP's own ping/status/help/
                        # run_action -- a synchronous liveness/RPC-style
                        # reply has no multi-turn conversation to thread,
                        # so wrapping it in GUID bookkeeping is pure
                        # overhead with nothing to track.
                        reply = handle_fixed_command(command, arg, node_name)
                        _send_reply(service, peer, key, reply)
                        continue
                    if _is_bare_ack(message_text):
                        # See module-level incident comment above --
                        # break the Ack/Ack loop by sending nothing back
                        # at all, never enqueuing this for a turn to
                        # (mandatorily) reply to.
                        log.info("peer %r: dropping bare acknowledgment %r -- no reply sent "
                                  "(breaking an Ack/Ack loop)", peer_name, message_text)
                        continue
                    payload = {"peer": peer_name, "text": message_text, "files": []}
                else:
                    # Durable storage, changed 2026-12-12 per Paul's
                    # direct instruction ("the messaging engine needs to
                    # handle files for normal storage and for
                    # reviewing") -- previously the raw bytes only ever
                    # lived as base64 buried in this queue row's own
                    # payload, never a real independently-reviewable
                    # file. stored_path was already captured above
                    # (file_storage.save() runs once per attachment,
                    # audio or not); the handling turn can Read it
                    # directly from disk instead of needing to decode
                    # base64 itself.
                    payload = {
                        "peer": peer_name, "text": f"File received: {att['filename']}",
                        "files": [{"filename": att["filename"], "stored_path": stored_path,
                                    "mime_type": att.get("mime_type")}],
                    }
                # external_id=dedup_id -- the persisted backstop:
                # _seen_ids above is in-memory only and resets on every
                # restart, which is exactly the gap that let this bug
                # cause real damage (email_poll_loop getting killed and
                # restarted during the incident would have started
                # re-enqueueing from scratch even with _seen_ids fixed
                # alone). queue_db.enqueue() already no-ops a repeat
                # external_id, same mechanism paul_email_transport.py
                # already relies on.
                if env is not None:
                    queue_db.enqueue("email", peer_name, payload, guid=env["guid"],
                                      context=env["context"], answers_ids=env["answers_ids"],
                                      external_id=dedup_id)
                else:
                    queue_db.enqueue("email", peer_name, payload, external_id=dedup_id)
            if handled_something_new:
                _move_to_processed(service, m["id"], processed_label_id)
    return processed


def _send_reply(service, peer, key: bytes, reply_text: str) -> None:
    encrypted = crypto.encrypt_text(reply_text, key)
    google_client.send_message_with_attachment(
        service, peer.email_address, subject=google_client.PEER_EMAIL_SUBJECT, body_text="",
        attachment_bytes=encrypted, filename="reply.bin",
    )


def send_new_message(service, peer, text: str, attachments: list[tuple[str, bytes]] | None = None) -> None:
    """Originates a brand-new encrypted message to `peer` -- NOT a reply
    to anything already in the queue. This is the gap Ted's RFC audit
    flagged 2026-12-19 (see core/outbound.py's own docstring and
    system_pairs/AskPeer/description.md): ingest()/deliver_pending_replies()
    above only ever handle inbound mail and replies to a row already
    sitting in the queue, so nothing let a node proactively start a
    fresh node-to-node email exchange (a status update, a file neither
    side asked for). Wraps `text` in the same envelope convention as
    every other node-to-node message (fresh guid, no context/answersIds
    -- there's nothing prior to thread this under). Each attachment
    ships as its own Fernet-encrypted MIME part alongside the encrypted
    text -- ingest() above already walks every attachment on a message
    independently (proven live handling Ted's own two-attachment cover
    note), so no receiving-side change was needed for this to round-trip.

    `attachments` entries are (filename, raw_bytes) pairs -- the
    filename travels in the clear as the Gmail MIME attachment name
    (same convention the MCP ask_peer() file-attach path already uses),
    the bytes underneath are gzip-then-Fernet-encrypted like everything
    else on this channel."""
    if not peer.email_address or not peer.fernet_key_path:
        raise RuntimeError(f"peer {peer.name!r} has no email_address/fernet_key_path configured")
    key = _load_key(peer.fernet_key_path)
    wire_text, _ = envelope.build(text)
    parts = [("message.bin", crypto.encrypt_text(wire_text, key))]
    for filename, raw in attachments or []:
        parts.append((filename, crypto.encrypt_bytes(raw, key)))
    google_client.send_message(service, peer.email_address, subject=google_client.PEER_EMAIL_SUBJECT,
                                 body_text="", attachments=parts)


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
        try:
            key = _load_key(peer.fernet_key_path)
        except OSError as exc:
            # Same fix as ingest() above -- a missing/unreadable key file
            # is a config problem that may get fixed later (key shared,
            # file added), so don't mark_replied here; leave the row
            # pending and retry next poll instead of either crashing the
            # whole delivery loop or discarding this reply permanently.
            log.warning("message id=%s: can't deliver to peer %r, can't read key file %s: %s",
                        row["id"], row["source"], peer.fernet_key_path, exc)
            continue
        # Node-to-node envelope on the way out -- answersIds=[this row's
        # own guid], context inherited, same pattern as MCP's ask().
        wire_text, _ = envelope.build(
            row["reply"] or "(no reply text)", context=row.get("context"),
            answers_ids=[row["guid"]] if row.get("guid") else [],
            guid=row.get("reply_guid"),
        )
        _send_reply(service, peer, key, wire_text)
        queue_db.mark_replied(row["id"])
        delivered += 1
    return delivered
