"""Paul-facing email ingest -- the real gap Ted's review caught: this
node's own dedicated inbox, read directly, any sender, same accepted
"this inbox exists for one purpose" tradeoff legacy Ted's own
email_monitor.py has always used (no wake-word/topic gating, no
per-sender permission tiers). This is the channel that actually makes
a node reachable by Paul at all -- transports/email_transport.py only
ever handled node-to-node peer traffic, which is a different thing.

TEST-tag aware (2026-12-04, Paul's change request relayed via Ted): a
message matching core.test_tag's two conventions is tagged -- stored
as a real queue_db column, logged with the tag on every line, and
(per Ted's own recommendation) the eventual reply gets a visible
"[TEST:<tag>] " prefix so it can never be mistaken for a real reply in
Paul's actual history. A tagged message is NOT diverted here -- this
is the side that's supposed to answer it; legacy Ted diverts on its
end instead, specifically so the two systems don't double-answer the
same tagged message.

Two jobs, same shape as the peer email transport: ingest (new mail ->
queue) and deliver_pending_replies (completed queue rows -> a real,
plain, threaded reply -- NOT Fernet-encrypted, since this is Paul's
own readable inbox, not an encrypted peer channel).

Voice SMS notification aware (2026-12-12, see transports/voice_notification.py):
when `query` is scoped to Google Voice's own notification sender
(`in:inbox from:txt.voice.google.com`), this also doubles as the
real-text channel -- extracting the actual SMS text out of Google's
notification wrapper and gating replies to Paul's own authorized phone
number only, replacing legacy bayhouse's text_monitor.py for this node.
"""
import os
import time

from core import file_storage, legacy_relay, legacy_tag, queue_db, voice_transcribe
from core.logging_setup import get_logger
from core.test_tag import detect
from transports import google_client, voice_notification

log = get_logger("transports.paul_email_transport")

POLL_INTERVAL_SECONDS = float(os.environ.get("SAFEHOUSE_PAUL_EMAIL_POLL_INTERVAL_SECONDS", "20"))
MAX_SEEN_IDS = 2000
CHANNEL = "paul_email"

# GMAIL LABEL HANDOFF -- added 2026-12-13 (billinbox-specific, commit
# b932f3c), GENERALIZED the same day (per Ted's change request, relayed
# by Paul -- Ted independently built a near-identical mechanism for his
# own "tedinbox" while merging the same three commits onto ted-v2, and
# asked that this node's hardcoded billinbox/DONE_LABEL version be
# replaced with his config-driven pair so both nodes share one
# mechanism instead of two drifting copies). Paul applies the SOURCE
# label himself via a Gmail filter (and skips the inbox on it, so
# bayhouse's own in:inbox-scoped pollers never see it either) --
# this code's job is the consuming half: `node_config.json`'s
# `paul_email_source_label`/`paul_email_processed_label` name the two
# labels (e.g. "billinbox"/"billinbox/done" for this node, "tedinbox"/
# "tedinbox/done" for Ted's), resolved ONCE at startup in `main()` via
# `google_client.get_label_id()` and threaded through as plain
# parameters -- never re-looked-up per message. `_move_to_processed()`
# below is a no-op if both ids are None, so a node not sharing its
# account (legacy Ted's own tedassistent@gmail.com, a dedicated
# account) just leaves both config fields unset and this whole
# mechanism disappears for it. Bill's own config sets ONLY
# `paul_email_processed_label="billinbox/done"` (no source label) --
# the add-only semantics this started with; Ted's own config sets BOTH
# (a real move, tedinbox -> tedinbox/done).
#
# Applied at every point this function takes a FINAL disposition on a
# message within ingest() (self-sent skip, unauthorized-voice skip,
# legacy relay) -- but deliberately NOT at the main enqueue path
# anymore. "Processed" means answered, not just ingested: the real
# reply for an enqueued message is sent later, by
# deliver_pending_replies(), which is the one that now applies the
# label once send_reply() actually succeeds.
def _move_to_processed(service, message_id: str | None,
                        source_label_id: str | None, processed_label_id: str | None) -> None:
    if not message_id or (source_label_id is None and processed_label_id is None):
        return
    google_client.move_message_label(service, message_id, source_label_id, processed_label_id)


# PERSISTED 2027-01-01, same fix/incident as transports/email_transport.py's
# own _seen_ids/_seeded_peers (queue id 1738, confirmed by direct read
# that this file has the identical gap, not yet hit live here) --
# _seen_ids/_seeded below are now a same-process fast path layered on
# top of queue_db's transport_baseline/transport_seen tables
# (source_key="paul_email", one shared inbox -> one key, matching the
# single _seeded/_seen_ids globals this file already had).
_seen_ids: set[str] = set()
_seeded = False
_BASELINE_KEY = "paul_email"


def ingest(service, config, query: str = "in:inbox",
           source_label_id: str | None = None, processed_label_id: str | None = None) -> int:
    """Returns the number of messages enqueued. First call seeds the
    baseline only (same convention as every other detector in this
    lineage) -- nothing already sitting in the inbox when this process
    started gets enqueued.

    `query` defaults to the whole inbox, correct for a genuinely
    dedicated single-purpose account (legacy Ted's own
    tedassistent@gmail.com). On a SHARED account already in active use
    by something else (e.g. this node's own psmalone13@gmail.com,
    which email_topic_monitor.py/ted_protocol_monitor.py/
    conversation_coordinator.py already poll for real production
    work), this MUST be scoped so this node and bayhouse never see the
    same message -- the current convention (2026-12-13) is a Gmail
    label Paul applies himself via a filter, e.g.
    `"label:billinbox -label:billinbox/done"` (see the GMAIL LABEL
    HANDOFF comment above `_move_to_processed()`), NOT the narrower
    plus-tag address scoping this docstring used to
    recommend (that only reduced collision odds for a disposable test
    stub; it never eliminated the root cause of two real production
    pollers sharing one account). `node_config.json`'s
    `paul_email_ingest_query` is read by `main()` below precisely so
    this is a config decision, not a code change, per node."""
    global _seeded
    messages = google_client.list_new_messages(service, query=query, max_results=25)
    new_ids = [m["id"] for m in messages
               if m["id"] not in _seen_ids and not queue_db.is_seen(_BASELINE_KEY, m["id"])]

    if not _seeded:
        if not queue_db.is_baseline_seeded(_BASELINE_KEY):
            # No saved baseline -- either a genuine first contact for
            # this inbox, or this node's first start since the
            # baseline-persistence fix landed (queue id 1738). Mark
            # every currently-matching message as already-seen, in both
            # the fast-path set and the persisted table, without
            # enqueueing any of it.
            for m in messages:
                _seen_ids.add(m["id"])
                queue_db.mark_seen(_BASELINE_KEY, m["id"])
            queue_db.set_baseline_seeded(_BASELINE_KEY)
            log.info("no saved baseline found for 'paul_email' -- seeding now (either a genuine "
                      "first contact, or this node's first start since the baseline-persistence "
                      "fix landed -- see queue id 1738) -- %s existing message(s) marked seen, "
                      "none enqueued", len(messages))
            _seeded = True
            return 0
        # A saved baseline already exists -- don't re-seed, and don't
        # return early: fall through to process new_ids normally,
        # relying on queue_db.is_seen() (already applied above) to
        # correctly skip whatever was already handled before this
        # restart. This is the actual bug fix -- before this, a bare
        # restart of an already-seeded inbox looked identical to a
        # genuine first contact and silently re-seeded (dropping)
        # anything that arrived while the node was off.
        _seeded = True

    enqueued = 0
    for message_id in reversed(new_ids):  # oldest-of-the-new first
        detail = google_client.get_message_detail(service, message_id)

        # Skip self-sent mail outright -- added 2026-12-11, same bug shape
        # legacy Ted's own email_monitor.py already hit and fixed
        # (OWN_ADDRESS guard, 2026-11-30). Every reply THIS node sends is
        # itself a message FROM config.gmail_account; with no guard, the
        # next poll re-ingests that reply as "new" inbound mail and
        # re-answers it, or relays it into legacy's queue.db and loops
        # there instead -- confirmed live as a real, actively-running
        # loop (4 real claude -p spawns off one test email) during the
        # 2026-12-11 cutover attempt. Paul never sends mail FROM this
        # account, only TO it, so skipping any message whose sender is
        # this account's own address is always safe, LEGACY-tagged or
        # not -- placed ahead of the relay check below on purpose, so a
        # self-send can never loop through legacy's queue either.
        if config.gmail_account and config.gmail_account in detail["sender"]:
            _seen_ids.add(message_id)
            queue_db.mark_seen(_BASELINE_KEY, message_id)
            _move_to_processed(service, message_id, source_label_id, processed_label_id)
            log.info("skipped self-sent email from=%r subject=%r message_id=%s "
                      "-- this node's own outbound reply, not new inbound traffic",
                      detail["sender"], detail["subject"], message_id)
            continue

        # Voice SMS notification handling, added 2026-12-12 -- cutting
        # this node over as the sole poller for Paul's real texts,
        # replacing legacy bayhouse's text_monitor.py in the same
        # change. A Voice notification's real SMS text is wrapped in
        # Google's own boilerplate, and the real sender's phone number
        # only ever appears in the Subject line, never From (From is
        # always the txt.voice.google.com relay address for that one
        # conversation -- still the correct reply-to address, unchanged
        # below). Unlike every other message this transport handles
        # (ANY sender, by design), an unauthorized sender here is
        # skipped outright with no queue entry at all: a real text can
        # arrive from anyone who has Paul's number, and only Paul
        # himself should ever get a reply synthesized and sent back as
        # his own texts.
        if voice_notification.is_voice_notification(detail):
            sender_phone = voice_notification.extract_sender_phone(detail["subject"])
            if not voice_notification.is_authorized(sender_phone):
                _seen_ids.add(message_id)
                queue_db.mark_seen(_BASELINE_KEY, message_id)
                _move_to_processed(service, message_id, source_label_id, processed_label_id)
                log.info("skipped text from unauthorized/unknown phone=%r subject=%r message_id=%s",
                          sender_phone, detail["subject"], message_id)
                continue
            detail = dict(detail)
            detail["body_text"] = voice_notification.extract_sms_text(detail["body_text"])

        # LEGACY relay check -- added 2026-12-07, Ted' as the new sole
        # poller/primary. Runs BEFORE the TEST<TAG> handling below and
        # is a completely separate decision: if this node is configured
        # to relay at all (legacy_queue_db_path set) and either the
        # routing mode is 'legacy_only' (Paul's rollback switch, ignores
        # tags entirely) or this specific message is LEGACY-tagged, the
        # message goes straight to the legacy transactor's own queue.db
        # instead of ever being enqueued here. No code deploy needed to
        # flip modes -- email_routing_mode() reads its file fresh every
        # single call, never cached.
        if config.legacy_queue_db_path is not None:
            mode = legacy_relay.email_routing_mode(config.email_routing_mode_path)
            is_legacy, remaining_body = legacy_tag.detect(detail["body_text"], detail.get("delivered_to"))
            if mode == "legacy_only" or is_legacy:
                legacy_relay.relay_to_legacy(
                    config.legacy_queue_db_path, detail["sender"], detail["subject"], remaining_body,
                )
                _seen_ids.add(message_id)
                queue_db.mark_seen(_BASELINE_KEY, message_id)
                _move_to_processed(service, message_id, source_label_id, processed_label_id)
                log.info("relayed to legacy [mode=%s legacy_tag=%s] email from=%r message_id=%s",
                          mode, is_legacy, detail["sender"], message_id)
                enqueued += 1
                continue

        # Real bug, found 2026-12-05 testing against a live message: the
        # TEST<TAG> body-prefix check must run against the RAW body text,
        # not a "Subject: ...\n\n<body>"-prefixed string -- detect_prefix()
        # is start-anchored, so prepending the subject line (as the
        # enqueued payload's own text needs, for context) silently
        # defeated every prefix match. Confirmed live: a real TESTXX-
        # prefixed message landed with tag=None before this fix. The
        # plus-address convention was unaffected either way (it reads
        # delivered_to, not body text).
        tagged = detect(detail["body_text"], detail.get("delivered_to"))
        tag, remaining_body = tagged if tagged else (None, detail["body_text"])

        # Attachment handling, added 2026-12-12 per Paul's direct
        # instruction ("the messaging engine needs to handle files for
        # normal storage and for reviewing... if the inbound receives a
        # single file that is audio, it should convert to text and
        # handle as normal"). Previously this function captured NO
        # attachments at all -- payload["files"] was hardcoded to [].
        attachments = detail.get("attachments", [])
        files_meta = []
        if len(attachments) == 1 and voice_transcribe.is_audio(
                attachments[0].get("mime_type"), attachments[0]["filename"]):
            att = attachments[0]
            raw = google_client.download_attachment(service, message_id, att["attachment_id"])
            stored_path = file_storage.save(CHANNEL, detail["sender"], att["filename"], raw)
            try:
                transcript = voice_transcribe.transcribe(raw, att["filename"])
            except RuntimeError as exc:
                log.warning("message_id=%s: audio transcription failed: %s -- handled as a plain file instead",
                            message_id, exc)
                transcript = ""
            if transcript:
                # The transcript BECOMES the message text, same as a
                # typed one -- merged with any real body text rather
                # than discarded, in case Paul also typed a short note
                # alongside the voice memo.
                remaining_body = (f"{remaining_body}\n\n[Voice message transcript]: {transcript}"
                                  if remaining_body.strip() else transcript)
                log.info("message_id=%s: transcribed audio attachment %r to %s char(s) of text",
                          message_id, att["filename"], len(transcript))
            else:
                log.info("message_id=%s: audio attachment %r transcribed to empty text -- "
                          "stored as a plain file instead", message_id, att["filename"])
                files_meta.append({"filename": att["filename"], "stored_path": stored_path,
                                    "mime_type": att.get("mime_type")})
        else:
            for att in attachments:
                try:
                    raw = google_client.download_attachment(service, message_id, att["attachment_id"])
                    stored_path = file_storage.save(CHANNEL, detail["sender"], att["filename"], raw)
                    files_meta.append({"filename": att["filename"], "stored_path": stored_path,
                                        "mime_type": att.get("mime_type")})
                except Exception as exc:
                    log.warning("message_id=%s: failed to download/store attachment %r: %s",
                                message_id, att.get("filename"), exc)

        text = f"Subject: {detail['subject']}\n\n{remaining_body}" if detail["subject"] else remaining_body

        payload = {
            "text": text,
            "files": files_meta,
            "subject": detail["subject"],
            "thread_id": detail["thread_id"],
            "in_reply_to_header": detail["message_id_header"],
            # Carried through to deliver_pending_replies() below -- that's
            # the function that now applies the processed label, once a
            # reply to THIS message actually sends, not here at enqueue
            # time. Added 2026-12-13 alongside the move from "mark
            # processed at ingest" to "mark processed at deliver" -- this
            # field didn't exist before since nothing downstream needed
            # the original Gmail message id.
            "message_id": message_id,
        }
        # external_id=message_id -- added 2026-12-11, flagged by Rufus:
        # _seen_ids above is in-memory only, reset on every restart, so
        # a crash between fetching this message and enqueueing it could
        # otherwise silently drop it forever. Passing the real Gmail
        # message id gives queue_db.enqueue() a persisted backstop --
        # even across a restart that wipes _seen_ids, re-fetching this
        # same message_id next poll will no-op instead of double-enqueueing.
        queue_db.enqueue(CHANNEL, detail["sender"], payload, tag=tag, external_id=message_id)
        _seen_ids.add(message_id)
        queue_db.mark_seen(_BASELINE_KEY, message_id)
        if tag:
            log.info("enqueued TEST-tagged [%s] email from=%r message_id=%s", tag, detail["sender"], message_id)
        else:
            log.info("enqueued email from=%r subject=%r message_id=%s",
                      detail["sender"], detail["subject"], message_id)
        enqueued += 1

    if len(_seen_ids) > MAX_SEEN_IDS:
        _seen_ids.clear()
        _seen_ids.update(new_ids[-100:])
    return enqueued


def deliver_pending_replies(service, source_label_id: str | None = None,
                             processed_label_id: str | None = None) -> int:
    delivered = 0
    for row in queue_db.get_unreplied_done(CHANNEL):
        payload = row["payload"]
        # The [TEST:tag] prefix is already applied by core.coordinator
        # before mark_done -- not re-applied here, so every transport
        # (this one, MCP's ask()) sees the same already-tagged reply
        # consistently rather than each one remembering to prefix it.
        reply_text = row["reply"] or "(no reply text)"
        google_client.send_reply(
            service, to=row["source"], thread_id=payload.get("thread_id", ""),
            in_reply_to_header=payload.get("in_reply_to_header", ""),
            subject=payload.get("subject", ""), body_text=reply_text,
        )
        queue_db.mark_replied(row["id"])
        # Moved here from ingest(), 2026-12-13, per Ted's change request:
        # "processed" means answered, not just ingested -- applying the
        # label only once the real reply has actually sent. payload may
        # lack "message_id" for a row enqueued before this field existed
        # (_move_to_processed() itself already no-ops on a missing id).
        _move_to_processed(service, payload.get("message_id"), source_label_id, processed_label_id)
        if row["tag"]:
            log.info("delivered TEST-tagged [%s] reply for message id=%s", row["tag"], row["id"])
        else:
            log.info("delivered reply for message id=%s", row["id"])
        delivered += 1
    return delivered


def poll_once(service, config, query: str = "in:inbox", source_label_id: str | None = None,
              processed_label_id: str | None = None) -> tuple[int, int]:
    return (ingest(service, config, query=query, source_label_id=source_label_id,
                   processed_label_id=processed_label_id),
            deliver_pending_replies(service, source_label_id=source_label_id,
                                     processed_label_id=processed_label_id))


def main() -> None:
    from core.config import load_config
    config = load_config()
    if not config.gmail_client_secret_path or not config.gmail_token_path:
        log.warning("no gmail_client_secret_path/gmail_token_path configured -- Paul-facing email ingest disabled")
        return
    service = google_client.get_client(config.gmail_client_secret_path, config.gmail_token_path)
    ingest_disabled = config.paul_email_ingest_mode == "disabled"
    # Resolved ONCE here, never per-message -- a label's id never
    # changes for the life of the account. Either or both stay None on
    # a node not sharing its account (nothing configured) or if a
    # configured label name doesn't actually exist yet in Gmail
    # (get_label_id() doesn't create one -- see transports/google_client.py).
    source_label_id = (google_client.get_label_id(service, config.paul_email_source_label)
                        if config.paul_email_source_label else None)
    processed_label_id = (google_client.get_label_id(service, config.paul_email_processed_label)
                          if config.paul_email_processed_label else None)
    log.info("paul_email_transport starting for node '%s' (poll=%ss, query=%r, ingest_mode=%r, "
              "source_label=%r->%r, processed_label=%r->%r)",
              config.node_name, POLL_INTERVAL_SECONDS, config.paul_email_ingest_query,
              config.paul_email_ingest_mode, config.paul_email_source_label, source_label_id,
              config.paul_email_processed_label, processed_label_id)
    while True:
        try:
            if ingest_disabled:
                # A sibling production process on this same machine is
                # the sole Gmail poller for this shared account and
                # hands matching mail directly into THIS node's own
                # queue.db -- calling ingest() here too would poll the
                # same inbox a second time and race against it.
                n_in = 0
                n_out = deliver_pending_replies(service, source_label_id=source_label_id,
                                                 processed_label_id=processed_label_id)
            else:
                n_in, n_out = poll_once(service, config, query=config.paul_email_ingest_query,
                                         source_label_id=source_label_id,
                                         processed_label_id=processed_label_id)
            if n_in or n_out:
                log.info("ingested %s, delivered %s", n_in, n_out)
        except Exception as exc:
            log.error("poll cycle failed: %s", exc)
        time.sleep(POLL_INTERVAL_SECONDS)


if __name__ == "__main__":
    main()
