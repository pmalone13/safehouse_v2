"""Gmail OAuth client -- generalized from the pattern already proven in
both Bill's gmail_api/client.py and Ted's google_client.py. One node =
one Gmail account = one token file, paths supplied by this node's own
config rather than hardcoded to a specific address.
"""
import base64
from email.mime.application import MIMEApplication
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from pathlib import Path

from google.auth.transport.requests import Request
from google.oauth2.credentials import Credentials
from google_auth_oauthlib.flow import InstalledAppFlow
from googleapiclient.discovery import build

SCOPES = [
    # Widened from gmail.readonly + gmail.send to the single gmail.modify
    # scope, 2026-12-13 -- add_label()'s messages.modify call (the new
    # billinbox/done marking) needs write access to a message's labels,
    # which neither readonly nor send covers. gmail.modify is a superset
    # of both (all read/write except permanent delete bypassing Trash),
    # so this is a widening, not an addition alongside the old two.
    # An existing token.json does NOT pick up a widened scope on its own
    # -- delete it and re-run the interactive authorize flow (a real
    # browser login, can't be scripted) for any node whose token predates
    # this change.
    "https://www.googleapis.com/auth/gmail.modify",
]

# Added 2026-12-26 per Paul's direct instruction: peer-channel email
# (transports/email_transport.py's _send_reply()/send_new_message(),
# core/outbound.py's send() email fallback) always sent subject="" --
# deliberate, since subject/body are never READ on this channel, only
# the encrypted attachment. That left nothing for Paul to filter on
# except sender address, which doesn't scale (a new rule per peer) and
# breaks down entirely for a peer like Rufus who shares Paul's own
# sending address. A fixed, meaningless-to-a-human subject on every
# peer email lets ONE Gmail filter (subject:safehousepeer -> add label
# "safehousepeer", remove from Inbox) catch all of it on any account,
# regardless of sender -- the subject is never parsed by any code here,
# this exists purely for Gmail-side filtering.
PEER_EMAIL_SUBJECT = "safehousepeer"


def get_client(client_secret_path: Path, token_path: Path):
    creds = None
    if token_path.exists():
        # Deliberately NOT Credentials.from_authorized_user_file(str(token_path), SCOPES)
        # -- found live 2026-12-13 (Ted, redeploying the gmail.modify
        # widening onto ted-v2): passing SCOPES here is a HARD OVERRIDE
        # of what the loaded credentials ask Google for on their NEXT
        # refresh, not just a hint -- so the moment SCOPES widens (as it
        # just did, to add gmail.modify), the very next token refresh
        # asks Google for a scope the existing refresh_token was never
        # actually granted, and fails with a hard invalid_scope
        # RefreshError instead of the soft per-call 403 this was
        # designed around (took down email_poll_loop and
        # paul_email_transport on Ted's first redeploy). Omitting the
        # scopes argument falls back to whatever's actually embedded in
        # the token file -- the real granted scope -- so a SCOPES
        # widening only takes effect through a genuine new consent flow
        # (authorize_once.py), never silently via a refresh.
        creds = Credentials.from_authorized_user_file(str(token_path))
    if not creds or not creds.valid:
        if creds and creds.expired and creds.refresh_token:
            creds.refresh(Request())
        else:
            flow = InstalledAppFlow.from_client_secrets_file(str(client_secret_path), SCOPES)
            creds = flow.run_local_server(port=0)
        token_path.write_text(creds.to_json(), encoding="utf-8")
    return build("gmail", "v1", credentials=creds)


def list_new_messages(service, query: str, max_results: int = 25) -> list:
    resp = service.users().messages().list(userId="me", q=query, maxResults=max_results).execute()
    return resp.get("messages", [])


# Per-process cache: label NAME -> Gmail's own label ID. A label's id
# never changes for the life of the account, so one lookup per name per
# process is enough -- never re-fetched on every single
# move_message_label() call, which would otherwise mean one extra API
# round trip per message handled.
_label_id_cache: dict[str, str] = {}


def get_label_id(service, name: str) -> str | None:
    """Lookup only -- returns None if `name` isn't an existing label,
    rather than creating it. Generalized 2026-12-13 from an earlier
    billinbox-specific create-if-missing version, per Ted's change
    request (his own node needed the identical pair for "tedinbox" and
    built it config-driven rather than hardcoded): every label this
    mechanism references (a node's source label, applied by a Gmail
    filter Paul manages himself; its processed label, which Paul also
    creates by hand ahead of time) is expected to already exist --
    resolving a name that doesn't exist yet should surface as "this
    node's label config is wrong," not silently fabricate a new label
    no filter will ever route mail into."""
    if name in _label_id_cache:
        return _label_id_cache[name]
    resp = service.users().labels().list(userId="me").execute()
    for label in resp.get("labels", []):
        if label["name"] == name:
            _label_id_cache[name] = label["id"]
            return label["id"]
    return None


def move_message_label(service, message_id: str, remove_label_id: str | None,
                        add_label_id: str | None) -> None:
    """Issues removeLabelIds/addLabelIds for whichever of the two ids
    is actually passed -- addLabelIds alone if remove_label_id is None
    (a node with no source label, just an add-only "processed" marker,
    e.g. Bill's own billinbox/done), both together for a real move
    (e.g. Ted's tedinbox -> tedinbox/done). No-ops (no API call at all)
    if both are None."""
    body = {}
    if remove_label_id:
        body["removeLabelIds"] = [remove_label_id]
    if add_label_id:
        body["addLabelIds"] = [add_label_id]
    if not body:
        return
    service.users().messages().modify(userId="me", id=message_id, body=body).execute()


def get_message_detail(service, message_id: str) -> dict:
    msg = service.users().messages().get(userId="me", id=message_id, format="full").execute()
    headers = {h["name"].lower(): h["value"] for h in msg["payload"].get("headers", [])}
    attachments = []
    body_text = ""

    def walk(part):
        nonlocal body_text
        if part.get("filename"):
            attachments.append({
                "filename": part["filename"],
                "attachment_id": part["body"].get("attachmentId"),
                "mime_type": part.get("mimeType"),
            })
        elif part.get("mimeType") == "text/plain" and "data" in part.get("body", {}):
            body_text += base64.urlsafe_b64decode(part["body"]["data"]).decode("utf-8", errors="replace")
        for sub in part.get("parts", []):
            walk(sub)

    walk(msg["payload"])
    return {
        "message_id": message_id,
        "thread_id": msg["threadId"],
        "sender": headers.get("from", ""),
        "subject": headers.get("subject", ""),
        "date": headers.get("date", ""),
        "body_text": body_text,
        "attachments": attachments,
        # delivered_to: the actual address mail was sent TO, including
        # any +tag -- Gmail preserves this even though plus-addressing
        # all lands in the same inbox, which is exactly what lets a
        # test tag be detected from the header alone (core/test_tag.py)
        # without opening the body. message_id_header is the RFC
        # Message-ID, needed alongside thread_id for a reply to thread
        # correctly (Gmail requires both together, confirmed against
        # this exact pattern in bayhouse's own gmail_api/client.py).
        "delivered_to": headers.get("delivered-to", headers.get("to", "")),
        "message_id_header": headers.get("message-id", ""),
    }


def download_attachment(service, message_id: str, attachment_id: str) -> bytes:
    att = service.users().messages().attachments().get(
        userId="me", messageId=message_id, id=attachment_id
    ).execute()
    return base64.urlsafe_b64decode(att["data"])


def send_message_with_attachment(service, to: str, subject: str, body_text: str,
                                   attachment_bytes: bytes, filename: str) -> str:
    msg = MIMEMultipart()
    msg["to"] = to
    msg["subject"] = subject
    msg.attach(MIMEText(body_text))
    part = MIMEApplication(attachment_bytes, Name=filename)
    part["Content-Disposition"] = f'attachment; filename="{filename}"'
    msg.attach(part)
    raw = base64.urlsafe_b64encode(msg.as_bytes()).decode("utf-8")
    sent = service.users().messages().send(userId="me", body={"raw": raw}).execute()
    return sent["id"]


def send_message(service, to: str, subject: str, body_text: str,
                  attachments: list[tuple[str, bytes]] | None = None) -> str:
    """Originates a brand-new message -- no thread_id, not a reply
    (send_reply() below is the threaded counterpart for that case).
    Added for core/aag_sandbox.py's email_peer() Pair, the first thing
    in this codebase that needed to both start a fresh conversation AND
    carry zero or more real attachments in one send -- send_reply() has
    no attachment support at all, and send_message_with_attachment()
    above is locked to exactly one. `attachments` entries are
    (filename, raw_bytes) pairs; filename travels in the clear as the
    MIME part name, same convention send_message_with_attachment()
    already uses for its own single attachment."""
    attachments = attachments or []
    msg = MIMEMultipart() if attachments else MIMEText(body_text)
    if attachments:
        msg.attach(MIMEText(body_text))
    msg["to"] = to
    msg["subject"] = subject
    for filename, data in attachments:
        part = MIMEApplication(data, Name=filename)
        part["Content-Disposition"] = f'attachment; filename="{filename}"'
        msg.attach(part)
    raw = base64.urlsafe_b64encode(msg.as_bytes()).decode("utf-8")
    sent = service.users().messages().send(userId="me", body={"raw": raw}).execute()
    return sent["id"]


def send_reply(service, to: str, thread_id: str, in_reply_to_header: str,
               subject: str, body_text: str) -> str:
    """A plain, unencrypted threaded reply -- used for the Paul-facing
    channel, unlike send_message_with_attachment's encrypted-blob peer
    traffic. Both the RFC In-Reply-To/References headers AND the
    Gmail API's own threadId must be set together, or Gmail won't
    thread it as a real reply (same requirement already proven in
    bayhouse's own gmail_api/client.py)."""
    msg = MIMEText(body_text)
    msg["to"] = to
    msg["subject"] = subject if subject.lower().startswith("re:") else f"Re: {subject}"
    if in_reply_to_header:
        msg["In-Reply-To"] = in_reply_to_header
        msg["References"] = in_reply_to_header
    raw = base64.urlsafe_b64encode(msg.as_bytes()).decode("utf-8")
    sent = service.users().messages().send(
        userId="me", body={"raw": raw, "threadId": thread_id}
    ).execute()
    return sent["id"]
