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

SCOPES = ["https://www.googleapis.com/auth/gmail.modify"]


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
