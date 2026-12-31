"""Restricted Python execution for AAG entries -- ported from bayhouse's
own snippets/engine.py (near-identical shape, same threat model stated
there verbatim: NOT a security sandbox against a hostile author, this
guards against accidents on the assumption every entry's author is
either Paul himself or Claude translating his own words during the
text-authoring flow, not an adversary who already has access).

NO TIMEOUT ENFORCEMENT, same caveat as bayhouse's own engine.py --
Windows has no signal.alarm()-style interrupt mechanism. Keep AAG
entry code short and side-effect-oriented.

Context functions are injected as already-bound callables (never
importable modules) -- the restricted __builtins__ excludes
__import__, so an entry's code literally cannot `import` anything; it
can only use whatever this module hands it directly. This is the exact
same pattern bayhouse uses for notify()/set_device_state()/json.
"""
import base64 as _base64_module
import json as _json_module
import re as _re_module
import subprocess as _subprocess_module
import time
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

from core import config, envelope, outbound, queue_db, shpid, store
from core.logging_setup import get_logger
from transports import mcp_client

log = get_logger("core.aag_sandbox")

SAFE_BUILTINS = {
    "len": len, "range": range, "str": str, "int": int, "float": float,
    "bool": bool, "list": list, "dict": dict, "set": set, "tuple": tuple,
    "min": min, "max": max, "sum": sum, "sorted": sorted, "enumerate": enumerate,
    "zip": zip, "abs": abs, "round": round, "isinstance": isinstance,
    "True": True, "False": False, "None": None,
}

HTTP_GET_TIMEOUT_SECONDS = 15
HTTP_GET_MAX_BYTES = 2_000_000  # 2MB -- plenty for an HTML search-results page, bounds a runaway response


class AagSandboxError(Exception):
    """Raised when an AAG entry's code fails to compile or raises during execution."""


def _http_get(url: str) -> str:
    req = urllib.request.Request(url, headers={"User-Agent": "safehouse_v2-AAG/1.0"})
    with urllib.request.urlopen(req, timeout=HTTP_GET_TIMEOUT_SECONDS) as resp:
        data = resp.read(HTTP_GET_MAX_BYTES)
    return data.decode("utf-8", errors="replace")


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _now_hour_in_timezone(tz_name: str) -> int:
    """Added 2026-12-06 building the real Craigslist pilot entry: the
    scheduler (scripts/aag_scheduler.py) matches cron expressions
    against plain UTC, with no timezone concept at all -- a fixed UTC
    cron expression for "9am/6pm Eastern" would silently drift an hour
    every DST transition (Nov/March), exactly the problem Ted's own
    legacy cron_suv_watch.py explicitly engineered around (hourly cron
    + its own real America/New_York wall-clock check in Python, rather
    than hardcoding UTC hours). Same fix, generalized as a sandbox
    primitive: trigger hourly (`0 * * * *`) and have the entry's own
    code gate on the real local hour via this function."""
    return datetime.now(ZoneInfo(tz_name)).hour


def _git_commit_and_push(projects_dir: Path, message: str) -> dict:
    """Added 2026-12-18 for the CommitAllAndPush system Pair. `projects_dir`
    is supplied by the TRUSTED caller (core/aag_runner.py, from
    config.projects_dir) and is never a parameter a Pair's own code or
    `args` can override -- this is the one thing standing between "a
    certified Pair can checkpoint its own node's private repo" and "a
    certified Pair can run git anywhere on this machine." Always the
    CURRENT branch, never creates or switches branches -- same
    convention CLAUDE_node_template.md's STAY-ALIVE PROTOCOL already
    documents for a turn doing this by hand."""
    def _run(*args: str) -> "_subprocess_module.CompletedProcess":
        return _subprocess_module.run(
            ["git", *args], cwd=str(projects_dir), capture_output=True, text=True, timeout=60,
        )

    status = _run("status", "--porcelain")
    if status.returncode != 0:
        raise RuntimeError(f"git status failed: {status.stderr}")
    if not status.stdout.strip():
        return {"committed": False, "pushed": False, "branch": None,
                "output": "nothing to commit (working tree clean)"}

    add_result = _run("add", "-A")
    if add_result.returncode != 0:
        raise RuntimeError(f"git add failed: {add_result.stderr}")

    commit_result = _run("commit", "-m", message)
    if commit_result.returncode != 0:
        raise RuntimeError(f"git commit failed: {commit_result.stderr}")

    branch_result = _run("branch", "--show-current")
    branch = branch_result.stdout.strip()
    push_result = _run("push", "origin", branch)
    if push_result.returncode != 0:
        raise RuntimeError(
            f"committed locally but git push failed (branch={branch!r}): {push_result.stderr}"
        )
    return {"committed": True, "pushed": True, "branch": branch,
            "output": (commit_result.stdout + push_result.stdout).strip()}


def _build_context(entry_name: str, log_buffer: list, notify_fn, trigger_type: str,
                    args: dict | None = None, projects_dir: Path | None = None,
                    legacy_project_dir: Path | None = None) -> dict:
    state_prefix = f"aag:{entry_name}:"

    def get_state(key: str):
        raw = store.get(state_prefix + key)
        return _json_module.loads(raw.decode("utf-8")) if raw is not None else None

    def set_state(key: str, value) -> None:
        store.put(state_prefix + key, _json_module.dumps(value).encode("utf-8"))

    def entry_log(message: str) -> None:
        log_buffer.append(str(message))

    def notify(subject: str, body: str) -> None:
        notify_fn(subject, body)
        log_buffer.append(f"notify() sent: {subject!r}")

    def git_commit_and_push(message: str, target: str = "private") -> dict:
        # `target` is deliberately a closed choice ("private" or
        # "legacy"), never a caller-supplied path -- added 2026-12-18
        # so this one Pair covers BOTH directories CLAUDE_node_template.md's
        # STAY-ALIVE PROTOCOL already documents committing to (this
        # node's own Projects repo, and -- only if configured --
        # $SAFEHOUSE_LEGACY_PROJECT_DIR), without ever letting a Pair's
        # own code or `args` pick an arbitrary directory to run git in.
        if target == "private":
            directory = projects_dir
        elif target == "legacy":
            directory = legacy_project_dir
        else:
            raise RuntimeError(f"git_commit_and_push: target must be 'private' or 'legacy', got {target!r}")
        if directory is None:
            raise RuntimeError(
                f"git_commit_and_push: target={target!r} has no directory configured for this call "
                f"(this node may not have a legacy_project_dir set)"
            )
        return _git_commit_and_push(directory, message)

    # Added 2026-12-19, live with Paul: the "reach another safehouse_v2
    # node directly" capability (core/outbound.py's send() -- Tailscale
    # MCP first, falling back automatically to the Fernet-encrypted
    # peer email channel) already existed as a plain library function
    # but had no turn-callable entry point on ANY node, Bill included --
    # confirmed by grep before writing this, not assumed. peers.json is
    # read fresh on every call (same "never cache, Paul can edit the
    # file with no restart" convention as core/legacy_relay.py's own
    # email_routing_mode()), so adding/removing a peer takes effect
    # immediately. gmail_service is deliberately not threaded through
    # here yet -- the email fallback needs a real authenticated Gmail
    # client this sandbox doesn't have access to, so today this only
    # really works while the peer is reachable over Tailscale MCP (the
    # primary path); a peer that's down on both transports raises a
    # plain RuntimeError rather than silently degrading. Revisit once
    # the email-fallback's own missing-fernet-key gap (system_pairs/
    # AskPeer/description.md references the same issue) is fixed.
    #
    # file_path added same day, found live: transports/mcp_server.py's
    # own ask() tool already accepted a `files` argument end to end
    # (payload threads straight into the receiving node's queue), but
    # NOTHING on the sending side ever exposed a way to attach one --
    # confirmed via `aag_cli.py status AskPeer`/`list`, no published
    # Pair could send a file to a peer at all. file_path is resolved
    # relative to (and must stay within) this node's own projects_dir --
    # same trust boundary already stated for Read/Write/Edit/Glob, just
    # enforced here in code since this runs inside a Pair's restricted
    # sandbox rather than via the turn's own tool layer. Read as raw
    # bytes (not text) so this works for images/zips/anything binary,
    # not just text files.
    # timeout_seconds added same day as check_peer_result below, found
    # live: mcp_server.py's ask() tool already took a timeout_seconds
    # argument (default 180s), but ask_peer() never exposed it, so a
    # slower exchange (e.g. the receiving node having to process a real
    # file attachment) could hit the default window and come back
    # "still processing (queue id N)" with no way for the calling turn
    # to poll for the real answer afterward -- see check_peer_result.
    def ask_peer(peer_name: str, question: str, file_path: str | None = None,
                 timeout_seconds: int = 180) -> str:
        peers = config.load_peers()
        if peer_name not in peers:
            raise RuntimeError(f"ask_peer: no such peer {peer_name!r} (known: {sorted(peers)})")
        files = None
        if file_path:
            root = projects_dir.resolve()
            full_path = (root / file_path).resolve()
            if root not in full_path.parents and full_path != root:
                raise RuntimeError(f"ask_peer: file_path {file_path!r} resolves outside this node's own directory tree")
            if not full_path.is_file():
                raise RuntimeError(f"ask_peer: file_path {file_path!r} does not exist or is not a file")
            content_b64 = _base64_module.b64encode(full_path.read_bytes()).decode("ascii")
            files = [{"filename": full_path.name, "content_bytes_b64": content_b64}]
        return outbound.send(peers[peer_name], "ask", question=question, files=files,
                              timeout_seconds=timeout_seconds)

    # Added same day as the timeout_seconds change above, found live:
    # ask()'s own "still processing (queue id N) -- call check_result(N)"
    # fallback message is real and correct, but nothing wrapped
    # check_result() (also already a real tool on mcp_server.py) for a
    # conversational turn to actually call -- confirmed live, Ted hit
    # exactly this after a file-attached ask() timed out, with "no
    # check_result Pair or tool available anywhere I can call." Deliberately
    # NOT routed through core/outbound.py's send() -- that function's
    # email-fallback branch makes no sense for a result-poll (there's
    # nothing sensible to fall back to if the peer is unreachable; this
    # just raises plainly instead).
    def check_peer_result(peer_name: str, queue_id: int) -> str:
        peers = config.load_peers()
        if peer_name not in peers:
            raise RuntimeError(f"check_peer_result: no such peer {peer_name!r} (known: {sorted(peers)})")
        peer = peers[peer_name]
        if not peer.tailscale_ip:
            raise RuntimeError(f"check_peer_result: peer {peer_name!r} has no tailscale_ip configured")
        raw = mcp_client.call_tool(peer.tailscale_ip, peer.mcp_port, "check_result", queue_id=queue_id)
        return envelope.parse(raw)["message"] if isinstance(raw, str) else raw

    # Added 2026-12-26 per Paul's direct instruction -- outbound email
    # has never actually worked from inside a node: notify() (above,
    # this module's own _build_context, via aag_runner's notify_fn) only
    # ever reaches the one fixed aag_notify_address with no attachment
    # support, and ask_peer()'s own email FALLBACK (see its own comment
    # above) only fires when MCP is down and still has no real Gmail
    # client threaded through it. email_peer() is the first thing in
    # this sandbox that can ALWAYS originate a fresh, attachment-
    # carrying email on request -- a plain readable message straight to
    # Paul, or an encrypted node-to-node one to a registered peer --
    # rather than only as a side effect of notify() or an MCP outage.
    # gmail_service is loaded lazily, the same "only touch Gmail when
    # actually needed" convention aag_runner.py's own notify_fn already
    # uses, not threaded through _build_context's own parameters.
    def email_peer(peer_name: str, message: str, attachment_paths: list | None = None,
                    subject: str | None = None) -> str:
        from core.config import load_config
        from transports import email_transport, google_client

        files = []
        for relative_path in (attachment_paths or []):
            root = projects_dir.resolve()
            full_path = (root / relative_path).resolve()
            if root not in full_path.parents and full_path != root:
                raise RuntimeError(
                    f"email_peer: attachment path {relative_path!r} resolves outside this node's own directory tree"
                )
            if not full_path.is_file():
                raise RuntimeError(f"email_peer: attachment path {relative_path!r} does not exist or is not a file")
            files.append((full_path.name, full_path.read_bytes()))

        node_config = load_config()
        if not node_config.gmail_client_secret_path or not node_config.gmail_token_path:
            raise RuntimeError("email_peer: this node has no Gmail credentials configured")
        service = google_client.get_client(node_config.gmail_client_secret_path, node_config.gmail_token_path)

        if peer_name.lower() == "paul":
            if not node_config.aag_notify_address:
                raise RuntimeError("email_peer: this node has no aag_notify_address configured to reach Paul")
            google_client.send_message(
                service, to=node_config.aag_notify_address,
                subject=subject or f"Message from {node_config.node_name}",
                body_text=message, attachments=files,
            )
            return f"sent plain email to paul ({node_config.aag_notify_address})"

        peers = config.load_peers()
        if peer_name not in peers:
            raise RuntimeError(f"email_peer: no such peer {peer_name!r} (known: {sorted(peers)}, plus 'paul')")
        peer = peers[peer_name]
        email_transport.send_new_message(service, peer, message, attachments=files)
        return f"sent encrypted email to peer {peer_name!r} ({peer.email_address})"

    # Added 2026-12-30 per the design filed at projects/safehouseV2Design/
    # drive_write_pairs_proposal.md (origin: queue id 1727, Ted relaying
    # Paul's ask) -- the two sandbox context functions that ask, `save`
    # and `delete`, wrapping transports/drive_client.py the same lazy-
    # import/closure pattern as email_peer above. Scoped down from the
    # proposal's original four-function draft: Paul confirmed (2026-12-30
    # architect session) only create/overwrite + delete are wanted, no
    # tag/removeTag -- the legacy pre-safehouse_v2 'safehouse' repo's own
    # drive_sync.py/google_client.py never had any tagging concept
    # either, only find_or_create_folder(), confirmed by direct read of
    # that code this same session. content is always text (str), encoded
    # UTF-8 here -- drive_client.py's own binary-safety discipline is for
    # its internal callers moving raw bytes; an AAG entry's code has no
    # way to produce raw bytes in the first place (no file-read
    # primitive in this sandbox), so this is the right layer for the
    # UTF-8 assumption, not a regression of that discipline.
    def save(name: str, content: str, folder: str | None = None) -> str:
        from core.config import load_config
        from transports import drive_client

        node_config = load_config()
        if not node_config.drive_client_secret_path or not node_config.drive_token_path:
            raise RuntimeError("save: this node has no Drive credentials configured")
        service = drive_client.get_client(node_config.drive_client_secret_path, node_config.drive_token_path)

        parent_id = None
        if folder:
            parent_id = drive_client.find_or_create_folder(service, node_config.drive_access, folder)

        existing = drive_client.find_file_by_name(service, name, parent_id=parent_id)
        data = content.encode("utf-8")
        if existing:
            result = drive_client.update_file_content(
                service, node_config.drive_access, existing["id"], data, mime_type="text/plain",
            )
            return f"overwrote {name!r} on Drive (id={result['id']})" + (f" in folder {folder!r}" if folder else "")
        result = drive_client.upload_file(
            service, node_config.drive_access, name, data, mime_type="text/plain", parent_id=parent_id,
        )
        return f"created {name!r} on Drive (id={result['id']})" + (f" in folder {folder!r}" if folder else "")

    def delete(name: str, folder: str | None = None) -> str:
        from core.config import load_config
        from transports import drive_client

        node_config = load_config()
        if not node_config.drive_client_secret_path or not node_config.drive_token_path:
            raise RuntimeError("delete: this node has no Drive credentials configured")
        service = drive_client.get_client(node_config.drive_client_secret_path, node_config.drive_token_path)

        parent_id = None
        if folder:
            # Lookup-only -- auto-creating a folder just to then fail to
            # find anything to delete inside it would be a pointless
            # mutation, unlike save()'s own auto-create.
            found_folder = drive_client.find_folder_by_name(service, folder)
            if not found_folder:
                raise RuntimeError(f"delete: no such folder {folder!r} on Drive")
            parent_id = found_folder["id"]

        existing = drive_client.find_file_by_name(service, name, parent_id=parent_id)
        if not existing:
            raise RuntimeError(f"delete: no file named {name!r} found on Drive" + (f" in folder {folder!r}" if folder else ""))
        drive_client.delete_file(service, node_config.drive_access, existing["id"])
        return f"deleted {name!r} from Drive" + (f" in folder {folder!r}" if folder else "")

    # Added 2026-12-31 per the design filed at projects/safehouseV2Design/
    # drive_read_pairs_proposal.md (origin: queue id 1737, Ted relaying
    # Paul's ask) -- the read-side counterpart to save()/delete() above.
    # No drive_access gate on either function, matching every other
    # read-only call in drive_client.py (only the three mutating calls
    # check _require_write) -- a node with no Drive credentials
    # configured at all already fails closed via the client-secret/
    # token-path check below, with no separate access-level check needed.
    def list_files(folder: str | None = None, query: str | None = None) -> list[dict]:
        from core.config import load_config
        from transports import drive_client

        node_config = load_config()
        if not node_config.drive_client_secret_path or not node_config.drive_token_path:
            raise RuntimeError("list_files: this node has no Drive credentials configured")
        service = drive_client.get_client(node_config.drive_client_secret_path, node_config.drive_token_path)

        if folder:
            found_folder = drive_client.find_folder_by_name(service, folder)
            if not found_folder:
                raise RuntimeError(f"list_files: no such folder {folder!r} on Drive")
            parent_id = found_folder["id"]
        else:
            parent_id = "root"  # Drive API alias for My Drive root -- see list_files_in_folder's own docstring

        files = drive_client.list_files_in_folder(service, parent_id, query=query)
        # name/mimeType only, never the raw Drive file id -- no other
        # sandbox primitive consumes one (save/delete/read_file all
        # resolve id-by-name internally), so exposing it would just be
        # dead surface an entry's code could never use.
        return [{"name": f["name"], "mimeType": f["mimeType"]} for f in files]

    # Added 2026-12-31 per Paul's direct ask (architect session, same day
    # as list_files/read_file above) -- "Shared with me" is a real,
    # already-available Drive feature (Google's own `sharedWithMe` query
    # boolean) with no sandbox primitive exposing it yet: list_files()
    # only ever lists a folder this node's own Drive account owns, so a
    # file someone else shared directly (never filed into a folder this
    # account controls) was invisible to any Pair. Wired the same way as
    # list_files -- no drive_access gate (read-only, same reasoning as
    # every other non-mutating drive_client.py call), name/mimeType only
    # in the return shape (no other primitive here consumes a raw Drive
    # file id).
    def list_shared_with_me(query: str | None = None) -> list[dict]:
        from core.config import load_config
        from transports import drive_client

        node_config = load_config()
        if not node_config.drive_client_secret_path or not node_config.drive_token_path:
            raise RuntimeError("list_shared_with_me: this node has no Drive credentials configured")
        service = drive_client.get_client(node_config.drive_client_secret_path, node_config.drive_token_path)

        files = drive_client.list_shared_with_me(service, query=query)
        return [{"name": f["name"], "mimeType": f["mimeType"]} for f in files]

    # Added 2026-12-31 per Paul's direct ask (architect session, later
    # the same day as list_shared_with_me above) -- that function finds
    # top-level shared items, but a Pair asked to work through the
    # CONTENTS of a particular shared folder had no way to get there:
    # list_files(folder=...) resolves the folder via
    # find_folder_by_name(), which only ever searches folders THIS
    # account owns (root, or a given parent_id's own children) -- a
    # folder someone else shared is invisible to it, same gap
    # list_shared_with_me() closed for individual shared files. Once
    # the shared folder's own id is resolved (via the new
    # find_shared_folder_by_name()), listing its contents is the exact
    # same list_files_in_folder() call list_files() already makes --
    # Drive's API doesn't care who owns a folder when listing its
    # children, only whether this account can read it.
    def list_shared_folder(folder: str, query: str | None = None) -> list[dict]:
        from core.config import load_config
        from transports import drive_client

        node_config = load_config()
        if not node_config.drive_client_secret_path or not node_config.drive_token_path:
            raise RuntimeError("list_shared_folder: this node has no Drive credentials configured")
        service = drive_client.get_client(node_config.drive_client_secret_path, node_config.drive_token_path)

        found_folder = drive_client.find_shared_folder_by_name(service, folder)
        if not found_folder:
            raise RuntimeError(
                f"list_shared_folder: no folder named {folder!r} found among items shared with this account"
            )

        files = drive_client.list_files_in_folder(service, found_folder["id"], query=query)
        return [{"name": f["name"], "mimeType": f["mimeType"]} for f in files]

    def read_file(name: str, folder: str | None = None) -> str:
        from core.config import load_config
        from transports import drive_client

        node_config = load_config()
        if not node_config.drive_client_secret_path or not node_config.drive_token_path:
            raise RuntimeError("read_file: this node has no Drive credentials configured")
        service = drive_client.get_client(node_config.drive_client_secret_path, node_config.drive_token_path)

        parent_id = None
        if folder:
            found_folder = drive_client.find_folder_by_name(service, folder)
            if not found_folder:
                raise RuntimeError(f"read_file: no such folder {folder!r} on Drive")
            parent_id = found_folder["id"]

        existing = drive_client.find_file_by_name(service, name, parent_id=parent_id)
        if not existing:
            raise RuntimeError(f"read_file: no file named {name!r} found on Drive" + (f" in folder {folder!r}" if folder else ""))
        data = drive_client.download_file(service, existing["id"])
        # Raises on a decode failure rather than silently degrading
        # (unlike _http_get's own errors="replace") -- a Drive file's
        # content being silently corrupted on read is exactly the
        # failure class drive_client.py's own module docstring dedicates
        # a whole section to avoiding (the legacy drive_sync.py
        # UTF-8-everything corruption bug). Confirmed with Paul.
        try:
            return data.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise RuntimeError(
                f"read_file: {name!r} is not valid UTF-8 text (binary or non-UTF-8 file) -- "
                f"AAG entries only handle text, same convention save()/delete() already use"
            ) from exc

    return {
        "http_get": _http_get,
        "get_state": get_state,
        "set_state": set_state,
        "log": entry_log,
        "notify": notify,
        "now_iso": _now_iso,
        "now_hour_in_timezone": _now_hour_in_timezone,
        "ask_peer": ask_peer,
        "check_peer_result": check_peer_result,
        "email_peer": email_peer,
        "save": save,
        "delete": delete,
        "list_files": list_files,
        "list_shared_with_me": list_shared_with_me,
        "list_shared_folder": list_shared_folder,
        "read_file": read_file,
        # Added 2026-12-18 for the System Pairs replacing this node's own
        # raw Bash calls to queue_cli.py/shpid_cli.py/git (see
        # safehouse_v2/system_pairs/ and CLAUDE_node_template.md's
        # updated STAY-ALIVE/SHPID PROTOCOL sections) -- plain direct
        # function calls into the already-importable core.queue_db/
        # core.shpid modules, no subprocess needed for those two.
        # git_commit_and_push is the one that DOES shell out (git has no
        # Python API here), always scoped to this node's own
        # projects_dir, never a caller-supplied path.
        "args": args or {},
        "queue_has_pending": queue_db.has_pending,
        "queue_claim_next": queue_db.claim_next,
        "queue_mark_done": queue_db.mark_done,
        "queue_mark_failed": queue_db.mark_failed,
        "shpid_whoami": shpid.whoami,
        "shpid_log": shpid.log,
        "shpid_check_input": shpid.check_input,
        "shpid_cleanup": shpid.cleanup,
        "git_commit_and_push": git_commit_and_push,
        # Added 2026-12-06 building the real Craigslist pilot entry: a
        # wall-clock-gated entry (e.g. "only actually search at 9am/6pm
        # Eastern, even though the cron trigger itself fires hourly")
        # would otherwise ALSO silently no-op on a manual `run` used
        # purely to test it on demand -- the gate lives in the entry's
        # own code, with no other way to distinguish "a real scheduled
        # firing" from "someone asking to test it right now." Exposing
        # trigger_type lets an entry's own code choose to skip its gate
        # specifically for trigger_type == "manual", without weakening
        # the gate for genuine scheduled firings.
        "trigger_type": trigger_type,
        "sleep": lambda seconds: time.sleep(min(seconds, 5)),  # bounded -- see NO TIMEOUT ENFORCEMENT above
        "json": _json_module,
        "re": _re_module,
    }


def run(code: str, entry_name: str, notify_fn, trigger_type: str = "manual",
        args: dict | None = None, projects_dir: Path | None = None,
        legacy_project_dir: Path | None = None) -> tuple[dict, list[str]]:
    """Executes `code` under a restricted __builtins__ with the context
    above. Returns (namespace, log_lines) -- log_lines is whatever the
    entry's own log()/notify() calls recorded, for the caller to persist
    as this firing's audit-log output. Raises AagSandboxError on any
    compile or runtime failure.

    `args` (added 2026-12-18, for core/aag_runner.py's new call_entry())
    is the caller-supplied argument dict for a parameterized Pair --
    read inside the entry's own code as the `args` context dict (e.g.
    `args["message"]`). A plain `run` (scheduled/manual, no caller
    arguments) leaves this `{}`. `projects_dir` is likewise only needed
    by Pairs that call `git_commit_and_push` -- see its own docstring
    for why it's a trusted parameter, never something `args` can
    override.

    CONVENTION for returning a value from a `call`: assign a module-
    level variable named `result` in the entry's own code -- `exec()`
    already leaves every top-level assignment sitting in the returned
    namespace, so core/aag_runner.py's call_entry() just reads
    `namespace.get("result")` back out; no special "return" primitive
    is needed."""
    log_buffer: list[str] = []
    namespace = _build_context(entry_name, log_buffer, notify_fn, trigger_type,
                                args=args, projects_dir=projects_dir,
                                legacy_project_dir=legacy_project_dir)
    namespace["__builtins__"] = SAFE_BUILTINS
    try:
        compiled = compile(code, f"<aag:{entry_name}>", "exec")
        exec(compiled, namespace)
    except Exception as exc:
        log.warning("AAG entry %r execution failed: %s", entry_name, exc)
        raise AagSandboxError(str(exc)) from exc
    return namespace, log_buffer
