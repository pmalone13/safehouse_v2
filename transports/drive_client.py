"""Google Drive client -- generalized from the read-only drive_client.py
Ted built and proved live on their own node (authenticated as
tedassistent@gmail.com, listed a real shared folder, downloaded a real
61MB file) into safehouse_v2's shared schema, per the design proposal
filed at projects/safehouseV2Design/drive_access_proposal.md (origin:
queue id 1603, Ted relaying Paul's ask, 2026-12-27).

Same shape as transports/google_client.py -- one node = one Google
account = one token file, paths supplied by this node's own config --
but deliberately NOT importing google_client.py or sharing its
get_client(): mixing Gmail and Drive scopes/credentials into one
function is exactly the invalid_scope bug class already hit once on
the Gmail side (see CLAUDE.md's GMAIL LABEL HANDOFF section) when a
scope widened out from under an existing token.

WRITE GATING: every mutating call (upload_file/update_file_content/
delete_file) takes this node's own `drive_access` value as a required
argument and checks it AT THE POINT OF THE CALL, not once at config
load -- same discipline scripts/aag_cli.py's publish() uses for its own
capability checks (re-verify at the enforcement point, never trust a
cached decision). A granted OAuth scope is not, by itself, the
authorization boundary here: the live token this module uses is
commonly issued under the full "https://www.googleapis.com/auth/drive"
scope (Paul's own choice in the Google Cloud Console, since Drive has
no separate "modify but don't delete" scope granularity worth the
extra consent friction), so the real read/read_write boundary is
enforced here in code, not by what Google itself would technically
allow the token to do.

BINARY SAFETY: every function in this module moves bytes only -- never
decodes/encodes file content internally. This is a deliberate fix for
a real, already-confirmed corruption bug: the legacy archive's own
drive_sync.py read every file as UTF-8 text, silently corrupting a real
.docx and, separately, a real SSN/passport-scan image. A caller that
needs text decides that for itself; this module never assumes it.
"""
import io
from pathlib import Path

from google.auth.transport.requests import Request
from google.oauth2.credentials import Credentials
from google_auth_oauthlib.flow import InstalledAppFlow
from googleapiclient.discovery import build
from googleapiclient.http import MediaIoBaseDownload, MediaInMemoryUpload

SCOPES = ["https://www.googleapis.com/auth/drive"]


def get_client(client_secret_path: Path, token_path: Path):
    creds = None
    if token_path.exists():
        # Deliberately omits the `scopes` argument, same reasoning as
        # google_client.get_client()'s own identical choice: passing
        # SCOPES here is a hard override of what the loaded credentials
        # ask Google for on their NEXT refresh, not just a hint, so a
        # future SCOPES widening would otherwise fail with a hard
        # invalid_scope RefreshError on first refresh instead of a soft
        # per-call 403. Omitting it falls back to whatever's actually
        # embedded in the token file -- the real granted scope.
        creds = Credentials.from_authorized_user_file(str(token_path))
    if not creds or not creds.valid:
        if creds and creds.expired and creds.refresh_token:
            creds.refresh(Request())
        else:
            flow = InstalledAppFlow.from_client_secrets_file(str(client_secret_path), SCOPES)
            creds = flow.run_local_server(port=0)
        token_path.write_text(creds.to_json(), encoding="utf-8")
    return build("drive", "v3", credentials=creds)


def _require_write(drive_access: str, action: str) -> None:
    if drive_access != "read_write":
        raise PermissionError(
            f"drive_client.{action}: this node's drive_access is {drive_access!r}, "
            f"not 'read_write' -- write operations are not permitted"
        )


def find_file_by_name(service, name: str, parent_id: str | None = None) -> dict | None:
    """Lookup by exact name, optionally scoped to one folder. Returns
    the first match's {id, name, mimeType} or None if nothing matches --
    mirrors google_client.get_label_id()'s own "lookup only, never
    creates/assumes" convention. Drive allows multiple files with the
    same name in the same folder; this returns whichever Drive's API
    lists first, not a deliberate tiebreak -- callers needing a specific
    file among duplicates should use the file's own id instead."""
    query = f"name = '{name}' and trashed = false"
    if parent_id:
        query += f" and '{parent_id}' in parents"
    resp = service.files().list(
        q=query, fields="files(id, name, mimeType)", pageSize=1,
    ).execute()
    files = resp.get("files", [])
    return files[0] if files else None


def list_files_in_folder(service, parent_id: str) -> list[dict]:
    """Returns every non-trashed file directly inside one folder as
    {id, name, mimeType} dicts -- not recursive."""
    files = []
    page_token = None
    while True:
        resp = service.files().list(
            q=f"'{parent_id}' in parents and trashed = false",
            fields="nextPageToken, files(id, name, mimeType)",
            pageSize=100, pageToken=page_token,
        ).execute()
        files.extend(resp.get("files", []))
        page_token = resp.get("nextPageToken")
        if not page_token:
            return files


def download_file(service, file_id: str) -> bytes:
    """Binary-safe download -- raw bytes out, no decode. Works for a
    real Drive-native binary file; a Google Docs/Sheets/Slides file has
    no raw bytes at all and must be exported instead (not handled by
    this function -- raises via the API's own error if attempted, since
    no caller has needed that conversion yet)."""
    request = service.files().get_media(fileId=file_id)
    buf = io.BytesIO()
    downloader = MediaIoBaseDownload(buf, request)
    done = False
    while not done:
        _, done = downloader.next_chunk()
    return buf.getvalue()


def upload_file(service, drive_access: str, name: str, data: bytes,
                 mime_type: str = "application/octet-stream",
                 parent_id: str | None = None) -> dict:
    """Creates a brand-new file -- never overwrites an existing one with
    the same name (Drive itself allows duplicate names; this function
    doesn't check for or collapse them, same as find_file_by_name's own
    "first match wins, no dedup" note -- a caller wanting
    create-or-update semantics should look up the file first via
    find_file_by_name and call update_file_content for an existing id).
    `data` is moved as raw bytes via MediaInMemoryUpload, never decoded/
    re-encoded -- the binary-safety discipline this whole module exists
    to enforce. Returns the new file's {id, name, mimeType}."""
    _require_write(drive_access, "upload_file")
    metadata = {"name": name}
    if parent_id:
        metadata["parents"] = [parent_id]
    media = MediaInMemoryUpload(data, mimetype=mime_type, resumable=False)
    return service.files().create(
        body=metadata, media_body=media, fields="id, name, mimeType",
    ).execute()


def update_file_content(service, drive_access: str, file_id: str, data: bytes,
                         mime_type: str = "application/octet-stream") -> dict:
    """Overwrites an EXISTING file's content in place (same file id,
    same name/location) -- the update counterpart to upload_file's
    create. Same binary-safety/write-gating discipline."""
    _require_write(drive_access, "update_file_content")
    media = MediaInMemoryUpload(data, mimetype=mime_type, resumable=False)
    return service.files().update(
        fileId=file_id, media_body=media, fields="id, name, mimeType",
    ).execute()


def delete_file(service, drive_access: str, file_id: str) -> None:
    """Permanently deletes a file (bypasses Trash, same as Drive API's
    own files().delete() default -- there is no Trash-first option
    exposed here since nothing has asked for one yet). Gated exactly
    like every other mutating call in this module."""
    _require_write(drive_access, "delete_file")
    service.files().delete(fileId=file_id).execute()
