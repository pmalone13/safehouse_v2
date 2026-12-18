"""AAG (AI Air Gap) entry storage -- the certified-execution lifecycle
for recurring/scheduled logic, mirroring bayhouse's own Pairing model
(pair_description/pair_python draft -> submission snapshot -> Claude
evaluation -> verification_status -> publish freezes an active
snapshot) but authored and approved entirely through the conversational
text interface rather than a web UI.

Lifecycle: draft (description+code written, not yet evaluated) ->
evaluating -> enabled|warn|disabled (deterministic safety check always
runs and can never be skipped; the semantic evaluation judges whether
the code matches its description) -> published (an active snapshot
frozen from the evaluation fields, now the ONLY thing a trigger ever
fires -- never the live draft, so further edits don't affect an
already-running schedule until re-published) -> retired (a published
entry that was explicitly turned off -- added 2026-12-06 after Ted
found there was no way to stop a published cron entry at all short of
hand-editing the sqlite file directly. Kept distinct from 'disabled'
deliberately: 'disabled' means "failed evaluation," 'retired' means "a
human chose to turn this off" -- conflating the two would make a
later `status` read confusing. A retired entry can be re-published
directly (no re-evaluation needed) since its evaluated submission
snapshot is untouched -- retiring only ever stops firing, it never
discards the certified code.

One SQLite file per node (aag.db), same per-node-local convention as
queue.db/store.db.
"""
import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

DB_PATH = Path(__file__).resolve().parent.parent / "aag.db"


def _connect() -> sqlite3.Connection:
    conn = sqlite3.connect(DB_PATH)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS aag_entries (
            name TEXT PRIMARY KEY,
            description TEXT NOT NULL,
            python_code TEXT NOT NULL,
            submission_description TEXT,
            submission_python TEXT,
            evaluation_verdict TEXT,
            evaluation_message TEXT,
            verification_status TEXT NOT NULL DEFAULT 'draft',
            active_description TEXT,
            active_python TEXT,
            trigger_type TEXT,
            trigger_config TEXT,
            created_by TEXT,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            activated_at TEXT,
            last_fired_at TEXT
        )
    """)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS aag_executions (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            entry_name TEXT NOT NULL,
            trigger_type TEXT NOT NULL,
            actor TEXT,
            fired_at TEXT NOT NULL,
            outcome TEXT NOT NULL,
            log_output TEXT
        )
    """)
    # Added 2026-12-18 -- SYSTEM vs LOCAL Pairs (Paul's own naming,
    # matching bayhouse's "Pairing" concept). A 'system' entry is defined
    # as versioned source under safehouse_v2/system_pairs/<name>/ --
    # reviewed and approved once, directly in that repo (by Paul and the
    # bayhouse architect session together), then synced into every
    # node's own aag.db automatically on redeploy (core/aag_system_sync.py)
    # -- no per-node live message-approval needed, since that approval
    # already happened at the source. A 'local' entry (the default, and
    # the ONLY kind that existed before this column) is exactly today's
    # flow: authored live by a spawned conversational turn, LLM-evaluated,
    # and published only on Paul's own explicit approval
    # (config.aag_authorized_approvers) -- completely unchanged.
    # Plain ALTER TABLE ADD COLUMN guarded by a PRAGMA check since
    # SQLite has no "ADD COLUMN IF NOT EXISTS" -- this file's own
    # CREATE TABLE IF NOT EXISTS above never runs again once the table
    # already exists, so a fresh column has to be added this way for
    # every node's already-existing aag.db.
    existing_cols = {row[1] for row in conn.execute("PRAGMA table_info(aag_entries)").fetchall()}
    if "origin" not in existing_cols:
        conn.execute("ALTER TABLE aag_entries ADD COLUMN origin TEXT NOT NULL DEFAULT 'local'")
    conn.commit()
    return conn


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def draft(name: str, description: str, python_code: str, created_by: str,
          trigger_type: str = "", trigger_config: dict | None = None,
          origin: str = "local") -> None:
    """Creates a new entry in 'draft' status, or overwrites an existing
    one's draft fields (re-drafting resets verification_status back to
    'draft' -- a prior evaluation/approval never silently carries over
    onto genuinely different code). `origin` defaults to 'local' (every
    pre-2026-12-18 caller, and every live-authored Pair, is unaffected);
    only core/aag_system_sync.py passes origin='system'."""
    conn = _connect()
    now = _now()
    conn.execute("""
        INSERT INTO aag_entries
            (name, description, python_code, verification_status, trigger_type,
             trigger_config, created_by, created_at, updated_at, origin)
        VALUES (?, ?, ?, 'draft', ?, ?, ?, ?, ?, ?)
        ON CONFLICT(name) DO UPDATE SET
            description = excluded.description,
            python_code = excluded.python_code,
            verification_status = 'draft',
            evaluation_verdict = NULL,
            evaluation_message = NULL,
            trigger_type = excluded.trigger_type,
            trigger_config = excluded.trigger_config,
            updated_at = excluded.updated_at,
            origin = excluded.origin
    """, (name, description, python_code, trigger_type,
          json.dumps(trigger_config or {}), created_by, now, now, origin))
    conn.commit()
    conn.close()


def get(name: str) -> dict | None:
    conn = _connect()
    row = conn.execute("SELECT * FROM aag_entries WHERE name = ?", (name,)).fetchone()
    if row is None:
        conn.close()
        return None
    cols = [d[0] for d in conn.execute("SELECT * FROM aag_entries WHERE name = ?", (name,)).description]
    conn.close()
    entry = dict(zip(cols, row))
    entry["trigger_config"] = json.loads(entry["trigger_config"] or "{}")
    return entry


def list_entries() -> list[dict]:
    conn = _connect()
    rows = conn.execute(
        "SELECT name, verification_status, trigger_type, origin FROM aag_entries ORDER BY name"
    ).fetchall()
    conn.close()
    return [{"name": r[0], "verification_status": r[1], "trigger_type": r[2], "origin": r[3]} for r in rows]


def list_by_origin(origin: str) -> list[dict]:
    """Added for core/aag_system_sync.py's reconciliation step -- finds
    every currently-published 'system' entry so one whose source folder
    has since been removed from safehouse_v2/system_pairs/ can be
    retired."""
    conn = _connect()
    rows = conn.execute(
        "SELECT name, verification_status FROM aag_entries WHERE origin = ?", (origin,)
    ).fetchall()
    conn.close()
    return [{"name": r[0], "verification_status": r[1]} for r in rows]


def set_evaluation(name: str, verdict: str, message: str) -> None:
    """verdict is one of 'enabled'/'warn'/'disabled' -- same vocabulary
    as bayhouse's own Pairing verification_status, chosen deliberately
    so the concept transfers directly for anyone already familiar with
    it. Snapshots the current draft into submission_* at the same time
    (mirrors bayhouse's 'Test' click freezing authoring into
    Submission) so a later edit to the live draft can never retroactively
    change what this evaluation actually reviewed."""
    conn = _connect()
    row = conn.execute("SELECT description, python_code FROM aag_entries WHERE name = ?", (name,)).fetchone()
    if row is None:
        conn.close()
        raise KeyError(f"no such AAG entry: {name!r}")
    conn.execute("""
        UPDATE aag_entries SET
            submission_description = ?, submission_python = ?,
            evaluation_verdict = ?, evaluation_message = ?,
            verification_status = ?, updated_at = ?
        WHERE name = ?
    """, (row[0], row[1], verdict, message, verdict, _now(), name))
    conn.commit()
    conn.close()


def publish(name: str) -> None:
    """Freezes the evaluation snapshot into the active snapshot --
    callers MUST have already verified verification_status is
    'enabled' or 'warn' AND that the requester is an authorized
    approver BEFORE calling this; this function itself does not
    re-check either (see scripts/aag_cli.py's publish command, the
    only intended caller, for where both checks actually happen)."""
    conn = _connect()
    row = conn.execute(
        "SELECT submission_description, submission_python FROM aag_entries WHERE name = ?", (name,)
    ).fetchone()
    if row is None or row[0] is None:
        conn.close()
        raise ValueError(f"entry {name!r} has no evaluated submission to publish")
    conn.execute("""
        UPDATE aag_entries SET
            active_description = ?, active_python = ?,
            verification_status = 'published', updated_at = ?, activated_at = ?
        WHERE name = ?
    """, (row[0], row[1], _now(), _now(), name))
    conn.commit()
    conn.close()


def get_active(name: str) -> dict | None:
    """Returns the CURRENTLY PUBLISHED, certified snapshot only -- never
    the live draft. This is the one function a scheduler/firing path
    is allowed to read from. Requires verification_status == 'published'
    specifically (not just a non-empty active_python) -- a retired entry
    keeps its active_* snapshot on file for a cheap re-publish later, but
    must NOT still be runnable (manually or otherwise) while retired, or
    "turn this off" wouldn't actually stop it."""
    entry = get(name)
    if entry is None or entry["verification_status"] != "published" or not entry.get("active_python"):
        return None
    return {"name": name, "description": entry["active_description"], "python_code": entry["active_python"],
            "trigger_type": entry["trigger_type"], "trigger_config": entry["trigger_config"]}


def retire(name: str) -> None:
    """Stops a published entry from firing (scheduled or manual) --
    callers MUST have already verified the requester is an authorized
    approver BEFORE calling this, same split of responsibility as
    publish() itself. Does NOT clear active_description/active_python --
    the certified snapshot stays on file so a later publish() can
    re-activate it directly, no re-evaluation needed."""
    conn = _connect()
    conn.execute(
        "UPDATE aag_entries SET verification_status = 'retired', updated_at = ? WHERE name = ?",
        (_now(), name),
    )
    conn.commit()
    conn.close()


def delete(name: str) -> None:
    """Fully removes an entry and its execution history -- callers MUST
    have already verified the requester is an authorized approver
    BEFORE calling this. Unlike retire(), this is not reversible."""
    conn = _connect()
    conn.execute("DELETE FROM aag_entries WHERE name = ?", (name,))
    conn.execute("DELETE FROM aag_executions WHERE entry_name = ?", (name,))
    conn.commit()
    conn.close()


def list_published_with_trigger(trigger_type: str) -> list[dict]:
    conn = _connect()
    rows = conn.execute(
        "SELECT name, active_description, active_python, trigger_config, last_fired_at FROM aag_entries "
        "WHERE verification_status = 'published' AND trigger_type = ?",
        (trigger_type,),
    ).fetchall()
    conn.close()
    return [
        {"name": r[0], "description": r[1], "python_code": r[2],
         "trigger_config": json.loads(r[3] or "{}"), "last_fired_at": r[4]}
        for r in rows
    ]


def mark_fired(name: str, fired_at_iso: str) -> None:
    conn = _connect()
    conn.execute("UPDATE aag_entries SET last_fired_at = ? WHERE name = ?", (fired_at_iso, name))
    conn.commit()
    conn.close()


def record_execution(entry_name: str, trigger_type: str, actor: str, outcome: str, log_output: str = "") -> None:
    conn = _connect()
    conn.execute(
        "INSERT INTO aag_executions (entry_name, trigger_type, actor, fired_at, outcome, log_output) "
        "VALUES (?, ?, ?, ?, ?, ?)",
        (entry_name, trigger_type, actor, _now(), outcome, log_output),
    )
    conn.commit()
    conn.close()


def get_executions(entry_name: str, limit: int = 20) -> list[dict]:
    conn = _connect()
    rows = conn.execute(
        "SELECT trigger_type, actor, fired_at, outcome, log_output FROM aag_executions "
        "WHERE entry_name = ? ORDER BY id DESC LIMIT ?",
        (entry_name, limit),
    ).fetchall()
    conn.close()
    return [
        {"trigger_type": r[0], "actor": r[1], "fired_at": r[2], "outcome": r[3], "log_output": r[4]}
        for r in rows
    ]
