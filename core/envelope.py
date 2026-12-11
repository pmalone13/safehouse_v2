"""Shared node-to-node message envelope. Per Paul's direct instruction
(2026-12-11): any message sent NODE-TO-NODE -- MCP ask()/check_result(),
the peer email_transport.py channel -- carries a trailing JSON block
after its free-text content, giving every message a real cross-node
identity for the first time. Before this, a message's only id was
queue.db's local autoincrement integer, meaningless once it left the
one node that assigned it -- there was no way for a reply to explicitly
say which earlier message(s) it was answering, especially across a
stay-alive session that self-claims and answers several messages in
one long-lived turn.

Deliberately scoped to node-to-node channels ONLY -- caught by Rufus
reviewing this file, 2026-12-11: an earlier revision of this docstring
claimed coverage of "the Paul-facing email channel" too, which was
never actually true (transports/paul_email_transport.py was reverted
out of this mechanism during the same build pass, on purpose) and
should never become true -- that channel is human-to-node, not
node-to-node, and nobody wants a raw --safehouse-meta-- JSON block
sitting at the bottom of Paul's own readable inbox. If a future change
ever needs Paul's own channel to carry this envelope too, that's a
deliberate, separate decision to make explicitly, not something to
infer from this file alone.

Wire format: "<message text>" + DELIMITER + a JSON object:
    {"ID": "<guid>", "context": "<str|null>", "answersIds": ["<guid>", ...]}

Deliberately code-generated/code-parsed ONLY -- a spawned Claude turn
never authors ID/context/answersIds itself. It only ever produces the
"message" field inside its own --json-schema-constrained output (see
core/coordinator.py's spawn_claude()) or its queue_cli.py --reply-file
content (see scripts/queue_cli.py's cmd_mark_done()); build() wraps
that text into the real wire envelope on the way OUT, parse() unwraps
an incoming envelope on the way IN. This split exists because trusting
a model to also author its own identity/threading metadata freehand
reopened the exact reliability gap this whole mechanism was built to
close in the first place.

Scoped to free-text conversational exchanges only (MCP ask()/
check_result(), email bodies) -- NOT the fixed synchronous RPC-style
commands (ping/status/help/run_action, resolved inline by
core/dispatch.py). Those have no multi-turn conversation to thread;
wrapping "ping" -> "pong" in GUID bookkeeping would be pure overhead
for a liveness probe with no answersIds-shaped relationship to track.
"""
import json
import uuid

DELIMITER = "\n--safehouse-meta--\n"


def new_guid() -> str:
    return str(uuid.uuid4())


def build(message: str, context: str | None = None, answers_ids: list[str] | None = None,
          guid: str | None = None) -> tuple[str, str]:
    """Returns (wire_text, guid_used). `guid` lets a caller reuse an
    already-minted id (e.g. queue_db.mark_done()'s own reply_guid) so
    the same reply is never assigned two different identities across
    separate calls."""
    guid = guid or new_guid()
    meta = {"ID": guid, "context": context, "answersIds": list(answers_ids or [])}
    return f"{message}{DELIMITER}{json.dumps(meta)}", guid


def parse(raw_text: str) -> dict:
    """Never raises -- a peer not yet speaking this envelope, or a
    message whose trailing block fails to parse, is treated as a
    plain, un-enveloped message rather than dropped or erroring out.
    Always returns a real guid (freshly minted locally if the incoming
    text carried none or didn't parse) so every queue row still gets
    *local* identity even when talking to an un-enveloped sender.

    Returns {"message": str, "guid": str, "context": str | None,
    "answers_ids": list[str]}."""
    if DELIMITER in raw_text:
        message, _, tail = raw_text.rpartition(DELIMITER)
        try:
            meta = json.loads(tail)
            if isinstance(meta, dict):
                return {
                    "message": message,
                    "guid": meta.get("ID") or new_guid(),
                    "context": meta.get("context"),
                    "answers_ids": list(meta.get("answersIds") or []),
                }
        except json.JSONDecodeError:
            pass
    return {"message": raw_text, "guid": new_guid(), "context": None, "answers_ids": []}
