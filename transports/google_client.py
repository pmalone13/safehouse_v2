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


def get_client(client_secret_path: Path, token_path: Path):
    creds = None
    if token_path.exists():
        creds = Credentials.from_authorized_user_file(str(token_path), SCOPES)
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
# never changes for the life of the account, so one lookup/create per
# name per process is enough -- never re-fetched on every single
# add_label() call, which would otherwise mean one extra API round
# trip per message handled.
_label_id_cache: dict[str, str] = {}


def _get_or_create_label_id(service, name: str) -> str:
    if name in _label_id_cache:
        return _label_id_cache[name]
    resp = service.users().labels().list(userId="me").execute()
    for label in resp.get("labels", []):
        if label["name"] == name:
            _label_id_cache[name] = label["id"]
            return label["id"]
    # Not found -- create it. Gmail's own UI renders a "/" in a label
    # name as nested (e.g. "billinbox/done" shows nested under
    # "billinbox"), but the API treats it as a perfectly ordinary flat
    # label name underneath -- no separate "create the parent first"
    # step needed, and this never tries to create "billinbox" itself
    # (that one's expected to already exist, applied by a Gmail filter
    # Paul manages himself, never by this code).
    created = service.users().labels().create(
        userId="me",
        body={"name": name, "labelListVisibility": "labelShow", "messageListVisibility": "show"},
    ).execute()
    _label_id_cache[name] = created["id"]
    return created["id"]


def add_label(service, message_id: str, label_name: str) -> None:
    label_id = _get_or_create_label_id(service, label_name)
    service.users().messages().modify(
        userId="me", id=message_id, body={"addLabelIds": [label_id]}
    ).execute()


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
