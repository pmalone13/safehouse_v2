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


def find_folder_by_name(service, name: str, parent_id: str | None = None) -> dict | None:
    """Lookup-only counterpart to find_or_create_folder -- used by a
    caller that should error on a missing folder rather than create
    one (e.g. deleting a file scoped to a folder that doesn't exist
    makes no sense to silently create). Filters on mimeType, unlike
    find_file_by_name, so a plain file sharing the folder's name can
    never be mistaken for it."""
    query = (
        f"name = '{name}' and mimeType = 'application/vnd.google-apps.folder' and trashed = false"
    )
    query += f" and '{parent_id}' in parents" if parent_id else " and 'root' in parents"
    resp = service.files().list(q=query, fields="files(id, name)").execute()
    files = resp.get("files", [])
    return files[0] if files else None


def find_shared_folder_by_name(service, name: str) -> dict | None:
    """Lookup-only, scoped to a folder someone else has shared DIRECTLY
    with this account (Drive's own `sharedWithMe` boolean) -- the
    counterpart to find_folder_by_name() above, which only ever
    searches a folder THIS account owns (root, or a given parent_id's
    own children). A shared folder isn't necessarily filed anywhere
    under this account's own My Drive hierarchy at all, so there's no
    parent_id to scope under here -- same reasoning already stated on
    list_shared_with_me()'s own docstring. Filters on mimeType, same as
    find_folder_by_name, so a plain shared file can never be mistaken
    for a shared folder of the same name."""
    query = (
        f"name = '{name}' and mimeType = 'application/vnd.google-apps.folder' "
        "and trashed = false and sharedWithMe = true"
    )
    resp = service.files().list(q=query, fields="files(id, name)").execute()
    files = resp.get("files", [])
    return files[0] if files else None


def find_or_create_folder(service, drive_access: str, name: str, parent_id: str | None = None) -> str:
    """Returns the folder's id, creating it (under parent_id, or Drive
    root if None) if it doesn't already exist -- same precedented
    pattern confirmed directly against the legacy pre-safehouse_v2
    'safehouse' repo's own google_client.find_or_create_folder() (asked
    Ted to check his own legacy code, queue id 1731): a folder is just a
    file with mimeType='application/vnd.google-apps.folder', looked up
    first via find_folder_by_name and only created if nothing matched.
    Write-gated the same as every other mutating call in this module --
    but only at the actual create, never at the lookup, since finding an
    existing folder isn't a mutation."""
    existing = find_folder_by_name(service, name, parent_id=parent_id)
    if existing:
        return existing["id"]
    _require_write(drive_access, "find_or_create_folder")
    metadata = {"name": name, "mimeType": "application/vnd.google-apps.folder"}
    if parent_id:
        metadata["parents"] = [parent_id]
    folder = service.files().create(body=metadata, fields="id").execute()
    return folder["id"]


def list_files_in_folder(service, parent_id: str, query: str | None = None) -> list[dict]:
    """Returns every non-trashed file directly inside one folder as
    {id, name, mimeType} dicts -- not recursive. `parent_id` accepts the
    literal string "root" as a standing Drive API alias for the signed-in
    user's My Drive root -- confirmed against Google's current docs, same
    fact find_folder_by_name already relies on for its own no-parent_id
    case -- so listing Drive root needs no separate code path here.

    `query` (added 2026-12-31 for the Drive-read Pairs round, origin
    queue id 1737 relaying Paul's ask), when given, ANDs a name/content
    search clause into the same folder-scoped query: `name contains`
    matches a substring of the filename, `fullText contains` additionally
    matches indexed document content (Google Docs/Sheets/Slides) and some
    file metadata -- combined with `or` so this is a genuine name-or-
    content search, not filename-only. Escaping backslash first, then
    quote, per Drive's query-string grammar (confirmed against Google's
    current search-query docs) -- escaping quote first would double-
    escape a literal backslash in the input."""
    q = f"'{parent_id}' in parents and trashed = false"
    if query:
        escaped = query.replace("\\", "\\\\").replace("'", "\\'")
        q += f" and (name contains '{escaped}' or fullText contains '{escaped}')"
    files = []
    page_token = None
    while True:
        resp = service.files().list(
            q=q,
            fields="nextPageToken, files(id, name, mimeType)",
            pageSize=100, pageToken=page_token,
        ).execute()
        files.extend(resp.get("files", []))
        page_token = resp.get("nextPageToken")
        if not page_token:
            return files


def list_shared_with_me(service, query: str | None = None) -> list[dict]:
    """Returns every non-trashed file the signed-in user can see via a
    Drive SHARE from someone else -- Google's own `sharedWithMe` query
    boolean (confirmed against Drive API's current search-query docs),
    not a folder-scoped listing the way list_files_in_folder() is. A
    shared item isn't necessarily filed anywhere under the signed-in
    user's own My Drive hierarchy -- it can sit directly in "Shared with
    me" with no parent folder this user owns at all -- so there's no
    single parent_id to scope under here, unlike list_files_in_folder().
    `query`, when given, ANDs the identical name-or-content search
    clause list_files_in_folder() already uses, same escaping rule."""
    q = "sharedWithMe = true and trashed = false"
    if query:
        escaped = query.replace("\\", "\\\\").replace("'", "\\'")
        q += f" and (name contains '{escaped}' or fullText contains '{escaped}')"
    files = []
    page_token = None
    while True:
        resp = service.files().list(
            q=q,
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
