"""The message queue every inbound transport (email, MCP's ask() tool)
feeds into, and the coordinator drains. Same BEGIN IMMEDIATE
claim-oldest-unclaimed pattern already proven safe across concurrent
processes in every prior Safehouse-family instance (Ted's queue_db.py,
Rufus's own copy, bayhouse's analyzeBirdClips.py) -- claim_next() is
the one function that may run concurrently from multiple processes;
every other function here assumes a single caller.
"""
import json
import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path

from core import envelope

DB_PATH = Path(__file__).resolve().parent.parent / "queue.db"


def _connect() -> sqlite3.Connection:
    conn = sqlite3.connect(DB_PATH)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS messages (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            channel TEXT NOT NULL,
            source TEXT NOT NULL,
            payload TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'unclaimed',
            reply TEXT,
            replied_at TEXT,
            claimed_by TEXT,
            claimed_at TEXT,
            created_at TEXT NOT NULL,
            completed_at TEXT,
            retry_count INTEGER NOT NULL DEFAULT 0,
            last_error TEXT,
            next_retry_at TEXT,
            tag TEXT,
            guid TEXT,
            context TEXT,
            answers_ids TEXT,
            reply_guid TEXT,
            external_id TEXT
        )
    """)
    # guid/context/answers_ids/reply_guid/external_id added 2026-12-11
    # onto an already-shipped table -- a plain CREATE TABLE IF NOT
    # EXISTS above does nothing for an existing on-disk queue.db, so
    # each column needs its own idempotent best-effort add. SQLite has
    # no ADD COLUMN IF NOT EXISTS, hence the try/except-ignore per
    # column rather than a fresh-install-only path.
    for _col in ("guid", "context", "answers_ids", "reply_guid", "external_id"):
        try:
            conn.execute(f"ALTER TABLE messages ADD COLUMN {_col} TEXT")
        except sqlite3.OperationalError:
            pass
    conn.execute("""
        CREATE TABLE IF NOT EXISTS outage_notice (
            id INTEGER PRIMARY KEY CHECK (id = 1),
            last_notified_at TEXT
        )
    """)
    # Added 2027-01-01 per the email-backlog fix (queue id 1738, Rufus/
    # Paul) -- every transport's own "have I seeded/handled this
    # already" tracking used to live ONLY in a module-level in-memory
    # set (email_transport.py's _seeded_peers/_seen_ids,
    # paul_email_transport.py's _seeded/_seen_ids), so a node restart
    # could never tell "this peer's backlog was already legitimately
    # seeded/handled before" from "this is this peer's true first
    # contact" -- a real incident on Rufus lost a genuine peer email
    # this way. Two tables, not one, because they answer two different
    # questions: transport_baseline is "has this source ever been
    # seeded" (presence of a row = yes); transport_seen is "has this
    # specific item already been handled" (one row per peer-attachment
    # or per-message, same granularity the old in-memory sets already
    # used). A single combined table would make a genuine 0-count seed
    # indistinguishable from "nothing seen yet."
    conn.execute("""
        CREATE TABLE IF NOT EXISTS transport_baseline (
            source_key TEXT PRIMARY KEY,
            seeded_at TEXT NOT NULL
        )
    """)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS transport_seen (
            source_key TEXT NOT NULL,
            item_id TEXT NOT NULL,
            seen_at TEXT NOT NULL,
            PRIMARY KEY (source_key, item_id)
        )
    """)
    conn.commit()
    return conn


def enqueue(channel: str, source: str, payload: dict, tag: str | None = None,
            guid: str | None = None, context: str | None = None,
            answers_ids: list[str] | None = None, external_id: str | None = None) -> int:
    """tag, if given, marks this a controlled-test message (Paul's
    TEST<TAG>/+TEST<TAG>@ convention, see core/test_tag.py) -- kept as
    a real column rather than buried in payload JSON specifically so
    it's SQL-filterable when reviewing a test run afterward, per Ted's
    own recommendation when this convention was agreed cross-system.

    guid/context/answers_ids come from core/envelope.py's parse() of
    the inbound message -- same "real column, not buried in JSON"
    reasoning as tag, applied to the node-to-node envelope added
    2026-12-11. guid is never left null: a caller that didn't parse an
    envelope (or got an un-enveloped message) should still pass
    envelope.new_guid() rather than None, so every row has at least
    local identity -- enforced here as a backstop in case a call site
    forgets.

    external_id, if given, is a stable id from the SOURCE system
    (e.g. a Gmail message id) -- flagged by Rufus, 2026-12-11:
    transports/paul_email_transport.py's own dedup (_seen_ids) is
    in-memory only, reset on every restart, so a crash between
    fetching a message and enqueueing it could silently drop that
    message forever with no persisted backstop, unlike legacy v1's
    external_id UNIQUE constraint. Rather than a real UNIQUE constraint
    (would need rebuilding the already-shipped table, riskier than
    this warrants), this is a plain check-before-insert: if a row with
    this exact (channel, external_id) already exists, its id is
    returned unchanged and nothing new is inserted. Safe without a
    transactional guard here because every external_id-passing caller
    today is a single-threaded poll loop, not a concurrent claimer --
    unlike claim_next(), which genuinely needs BEGIN IMMEDIATE."""
    conn = _connect()
    if external_id is not None:
        existing = conn.execute(
            "SELECT id FROM messages WHERE channel = ? AND external_id = ?",
            (channel, external_id),
        ).fetchone()
        if existing is not None:
            conn.close()
            return existing[0]
    cur = conn.execute(
        "INSERT INTO messages (channel, source, payload, created_at, tag, guid, context, "
        "answers_ids, external_id) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (channel, source, json.dumps(payload), datetime.now(timezone.utc).isoformat(), tag,
         guid or envelope.new_guid(), context, json.dumps(list(answers_ids or [])), external_id),
    )
    conn.commit()
    row_id = cur.lastrowid
    conn.close()
    return row_id


def is_baseline_seeded(source_key: str) -> bool:
    """Has this source (a peer, or the Paul-facing inbox) ever had its
    pre-existing backlog seeded-away on a prior start of ANY process
    (this one or an earlier one) -- unlike the old in-memory
    _seeded/_seeded_peers flags, this survives a restart, which is the
    entire point of this table's existence."""
    conn = _connect()
    row = conn.execute(
        "SELECT 1 FROM transport_baseline WHERE source_key = ?", (source_key,)
    ).fetchone()
    conn.close()
    return row is not None


def set_baseline_seeded(source_key: str) -> None:
    conn = _connect()
    conn.execute(
        "INSERT INTO transport_baseline (source_key, seeded_at) VALUES (?, ?) "
        "ON CONFLICT(source_key) DO NOTHING",
        (source_key, datetime.now(timezone.utc).isoformat()),
    )
    conn.commit()
    conn.close()


def is_seen(source_key: str, item_id: str) -> bool:
    conn = _connect()
    row = conn.execute(
        "SELECT 1 FROM transport_seen WHERE source_key = ? AND item_id = ?",
        (source_key, item_id),
    ).fetchone()
    conn.close()
    return row is not None


def mark_seen(source_key: str, item_id: str) -> None:
    """Idempotent -- safe to call more than once for the same
    (source_key, item_id), which happens in practice (a transport's own
    in-memory set is checked first as a same-process fast path, so this
    is only ever a true no-op write on a cache hit, never a correctness
    issue)."""
    conn = _connect()
    conn.execute(
        "INSERT INTO transport_seen (source_key, item_id, seen_at) VALUES (?, ?, ?) "
        "ON CONFLICT(source_key, item_id) DO NOTHING",
        (source_key, item_id, datetime.now(timezone.utc).isoformat()),
    )
    conn.commit()
    conn.close()


def enqueue_done(channel: str, source: str, payload: dict, reply: str,
                  guid: str | None = None, context: str | None = None,
                  answers_ids: list[str] | None = None, external_id: str | None = None) -> int:
    """Records a message that was fully handled INLINE -- no spawned
    turn, nothing ever visible to claim_next() as 'unclaimed'. Added
    2027-01-01 for the MCP photo-inbox hook (a picture-only ask() call
    is saved to disk and answered synchronously, see
    core/photo_inbox.py) -- NOT a shortcut built from enqueue() +
    mark_done(): those two calls in sequence would briefly leave the
    row sitting 'unclaimed' and genuinely claimable by a live
    stay-alive session in between, which is exactly the race this
    feature has to avoid (a photo-only message must never reach a
    spawned turn at all). This does the whole thing -- insert,
    'done' status, reply, a freshly minted reply_guid, completed_at --
    in ONE statement, so the 'unclaimed' state never exists.

    Same external_id pre-existing-row dedup as enqueue() (return the
    existing row's id unchanged rather than inserting again) -- kept
    for interface symmetry even though today's one caller (MCP's
    ask(), a synchronous request/response call with nothing to dedup
    across restarts) doesn't pass one."""
    if not reply:
        raise ValueError("enqueue_done requires a non-empty reply -- use enqueue otherwise")
    conn = _connect()
    if external_id is not None:
        existing = conn.execute(
            "SELECT id FROM messages WHERE channel = ? AND external_id = ?",
            (channel, external_id),
        ).fetchone()
        if existing is not None:
            conn.close()
            return existing[0]
    now = datetime.now(timezone.utc).isoformat()
    cur = conn.execute(
        "INSERT INTO messages (channel, source, payload, status, reply, reply_guid, created_at, "
        "completed_at, guid, context, answers_ids, external_id) "
        "VALUES (?, ?, ?, 'done', ?, ?, ?, ?, ?, ?, ?, ?)",
        (channel, source, json.dumps(payload), reply, envelope.new_guid(), now, now,
         guid or envelope.new_guid(), context, json.dumps(list(answers_ids or [])), external_id),
    )
    conn.commit()
    row_id = cur.lastrowid
    conn.close()
    return row_id


def claim_next(claimed_by: str) -> dict | None:
    conn = _connect()
    conn.execute("BEGIN IMMEDIATE")
    row = conn.execute(
        "SELECT id, channel, source, payload, tag, guid, context, answers_ids FROM messages "
        "WHERE status = 'unclaimed' ORDER BY id ASC LIMIT 1"
    ).fetchone()
    if row is None:
        conn.commit()
        conn.close()
        return None
    msg_id = row[0]
    conn.execute(
        "UPDATE messages SET status = 'claimed', claimed_by = ?, claimed_at = ? WHERE id = ?",
        (claimed_by, datetime.now(timezone.utc).isoformat(), msg_id),
    )
    conn.commit()
    conn.close()
    return {"id": msg_id, "channel": row[1], "source": row[2], "payload": json.loads(row[3]), "tag": row[4],
            "guid": row[5], "context": row[6], "answers_ids": json.loads(row[7] or "[]")}


def mark_done(msg_id: int, reply: str) -> None:
    """reply is required (even if an empty-feeling string like "ok") --
    a turn that produced literally nothing worth recording should call
    mark_failed instead. This is a deliberate choice: the legacy Ted
    coordinator has a known, unfixed bug where a session can exit
    `done` having silently done nothing visible (no reply, no commit) --
    requiring a real reply string here closes that off at the one
    place it can be enforced mechanically.

    TEST-tag prefixing lives HERE, not in coordinator.py/queue_cli.py's
    own call sites, added 2026-12-11 -- this is the one place EVERY
    mark_done call passes through (the coordinator's own fallback for
    an originating message, or a stay-alive turn self-marking ANY
    message, including its own originating one, via queue_cli.py), so
    it's the only place a TEST-tagged reply can be guaranteed to carry
    the visible prefix regardless of which path produced it. Before
    this, only the coordinator's own originating-message path applied
    it -- a self-claimed message marked done via queue_cli.py never got
    the prefix at all.

    Also mints this reply's own `reply_guid` here, same single-mutation-
    point reasoning -- the actual node-to-node envelope (context
    inherited from the message being answered, answersIds=[this
    message's own guid]) is built by the TRANSPORT at send time
    (core/envelope.py's build()), but the reply's identity is assigned
    once, here, so it's stable no matter how many times a transport
    reads this row before actually shipping it out."""
    if not reply:
        raise ValueError("mark_done requires a non-empty reply -- use mark_failed otherwise")
    conn = _connect()
    row = conn.execute("SELECT tag FROM messages WHERE id = ?", (msg_id,)).fetchone()
    tag = row[0] if row else None
    if tag and not reply.startswith(f"[TEST:{tag}] "):
        reply = f"[TEST:{tag}] {reply}"
    conn.execute(
        "UPDATE messages SET status = 'done', reply = ?, reply_guid = ?, completed_at = ? WHERE id = ?",
        (reply, envelope.new_guid(), datetime.now(timezone.utc).isoformat(), msg_id),
    )
    conn.commit()
    conn.close()


def mark_failed(msg_id: int, reason: str = "") -> None:
    conn = _connect()
    conn.execute(
        "UPDATE messages SET status = 'failed', reply = ?, completed_at = ? WHERE id = ?",
        (reason, datetime.now(timezone.utc).isoformat(), msg_id),
    )
    conn.commit()
    conn.close()


def get(msg_id: int) -> dict | None:
    conn = _connect()
    row = conn.execute(
        "SELECT id, channel, source, payload, status, reply, tag, guid, context, answers_ids, reply_guid "
        "FROM messages WHERE id = ?",
        (msg_id,),
    ).fetchone()
    conn.close()
    if row is None:
        return None
    return {
        "id": row[0], "channel": row[1], "source": row[2],
        "payload": json.loads(row[3]), "status": row[4], "reply": row[5], "tag": row[6],
        "guid": row[7], "context": row[8], "answers_ids": json.loads(row[9] or "[]"), "reply_guid": row[10],
    }


def has_pending() -> bool:
    conn = _connect()
    row = conn.execute("SELECT 1 FROM messages WHERE status = 'unclaimed' LIMIT 1").fetchone()
    conn.close()
    return row is not None


def requeue_stale_claimed(older_than_minutes: int = 60) -> int:
    """Recovers a message stuck in 'claimed' if whatever claimed it died
    without marking it done/failed."""
    cutoff = (datetime.now(timezone.utc) - timedelta(minutes=older_than_minutes)).isoformat()
    conn = _connect()
    cur = conn.execute(
        "UPDATE messages SET status = 'unclaimed', claimed_by = NULL, claimed_at = NULL "
        "WHERE status = 'claimed' AND claimed_at < ?",
        (cutoff,),
    )
    conn.commit()
    n = cur.rowcount
    conn.close()
    return n


def mark_retry_pending(msg_id: int, error: str, retry_count: int, next_retry_at: str) -> None:
    """A failed spawn that's still worth retrying -- ported from Ted's
    coordinator: a flat 'failed, give up' on the first error is what let
    real multi-day Claude usage-limit outages silently drop messages for
    hours before this existed."""
    conn = _connect()
    conn.execute(
        "UPDATE messages SET status = 'retry_pending', last_error = ?, "
        "retry_count = ?, next_retry_at = ?, claimed_by = NULL, claimed_at = NULL WHERE id = ?",
        (error, retry_count, next_retry_at, msg_id),
    )
    conn.commit()
    conn.close()


def requeue_due_retries() -> int:
    """Moves any 'retry_pending' message whose next_retry_at has passed
    back to 'unclaimed' so claim_next() picks it up again."""
    now = datetime.now(timezone.utc).isoformat()
    conn = _connect()
    cur = conn.execute(
        "UPDATE messages SET status = 'unclaimed' "
        "WHERE status = 'retry_pending' AND next_retry_at <= ?",
        (now,),
    )
    conn.commit()
    n = cur.rowcount
    conn.close()
    return n


def mark_replied(msg_id: int) -> None:
    conn = _connect()
    conn.execute(
        "UPDATE messages SET replied_at = ? WHERE id = ?",
        (datetime.now(timezone.utc).isoformat(), msg_id),
    )
    conn.commit()
    conn.close()


def get_unreplied_done(channel: str) -> list[dict]:
    """Messages that finished (done or failed) but haven't had their
    reply delivered back out over their own transport yet -- used by an
    async transport like email, which can't just block waiting the way
    an MCP tool call does."""
    conn = _connect()
    rows = conn.execute(
        "SELECT id, channel, source, payload, status, reply, tag, guid, context, answers_ids, reply_guid "
        "FROM messages WHERE channel = ? AND status IN ('done', 'failed') AND replied_at IS NULL",
        (channel,),
    ).fetchall()
    conn.close()
    return [
        {"id": r[0], "channel": r[1], "source": r[2], "payload": json.loads(r[3]),
         "status": r[4], "reply": r[5], "tag": r[6],
         "guid": r[7], "context": r[8], "answers_ids": json.loads(r[9] or "[]"), "reply_guid": r[10]}
        for r in rows
    ]


def _search_clause(search: str | None) -> tuple[str, tuple]:
    """Shared WHERE-fragment builder for list_recent()/count_recent() so
    the two can never drift out of sync with each other -- a search
    needs the same total count a paged result is counted against, or
    "page 2 of 3" would lie. Plain substring LIKE across every
    human-visible column (source/payload/reply/tag), not FTS -- fine at
    household/pilot scale, revisit only if this ever gets slow."""
    if not search:
        return "", ()
    like = f"%{search}%"
    return (
        "WHERE (source LIKE ? OR payload LIKE ? OR reply LIKE ? OR tag LIKE ? OR channel LIKE ?)",
        (like, like, like, like, like),
    )


def list_recent(limit: int = 50, offset: int = 0, search: str | None = None) -> list[dict]:
    """Read-only, paged history for the node companion webapp -- most
    recent messages first, regardless of status, with the full
    payload/reply so a human can see what actually happened, not just
    the queue's own bookkeeping columns."""
    conn = _connect()
    where, params = _search_clause(search)
    rows = conn.execute(
        f"SELECT id, channel, source, payload, status, reply, tag, created_at, completed_at "
        f"FROM messages {where} ORDER BY id DESC LIMIT ? OFFSET ?",
        (*params, limit, offset),
    ).fetchall()
    conn.close()
    return [
        {"id": r[0], "channel": r[1], "source": r[2], "payload": json.loads(r[3]),
         "status": r[4], "reply": r[5], "tag": r[6], "created_at": r[7], "completed_at": r[8]}
        for r in rows
    ]


def count_recent(search: str | None = None) -> int:
    """Total row count matching the same filter list_recent() would
    use -- the page-count half of paging, kept as its own query rather
    than len(list_recent(limit=None)) so a huge table is never pulled
    into memory just to count it."""
    conn = _connect()
    where, params = _search_clause(search)
    n = conn.execute(f"SELECT COUNT(*) FROM messages {where}", params).fetchone()[0]
    conn.close()
    return n


def get_outage_notice() -> dict | None:
    conn = _connect()
    row = conn.execute("SELECT last_notified_at FROM outage_notice WHERE id = 1").fetchone()
    conn.close()
    return {"last_notified_at": row[0]} if row else None


def set_outage_notice(when_iso: str) -> None:
    conn = _connect()
    conn.execute(
        "INSERT INTO outage_notice (id, last_notified_at) VALUES (1, ?) "
        "ON CONFLICT(id) DO UPDATE SET last_notified_at = excluded.last_notified_at",
        (when_iso,),
    )
    conn.commit()
    conn.close()


def clear_outage_notice() -> None:
    conn = _connect()
    conn.execute("DELETE FROM outage_notice WHERE id = 1")
    conn.commit()
    conn.close()
