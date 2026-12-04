"""Local, per-node key/value Store -- the 'store' capability primitive.
Always handles raw bytes end to end; callers decide whether to
decode. This is a deliberate fix, not an afterthought: the legacy
safehouse repo's drive_sync.py read every file as UTF-8 text
(`read_text(encoding="utf-8", errors="replace")`), which silently
corrupted any binary content synced through it -- confirmed against a
.docx, and worse, an SSN image and a passport that got mangled the
same way. Store never makes that mistake because it never decodes
anything itself.
"""
import sqlite3
from pathlib import Path

DB_PATH = Path(__file__).resolve().parent.parent / "store.db"


def _connect() -> sqlite3.Connection:
    conn = sqlite3.connect(DB_PATH)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS kv_store (
            key TEXT PRIMARY KEY,
            value BLOB NOT NULL,
            updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
        )
    """)
    conn.commit()
    return conn


def put(key: str, value: bytes) -> None:
    conn = _connect()
    conn.execute(
        "INSERT INTO kv_store (key, value, updated_at) VALUES (?, ?, CURRENT_TIMESTAMP) "
        "ON CONFLICT(key) DO UPDATE SET value = excluded.value, updated_at = CURRENT_TIMESTAMP",
        (key, value),
    )
    conn.commit()
    conn.close()


def get(key: str) -> bytes | None:
    conn = _connect()
    row = conn.execute("SELECT value FROM kv_store WHERE key = ?", (key,)).fetchone()
    conn.close()
    return row[0] if row else None


def delete(key: str) -> None:
    conn = _connect()
    conn.execute("DELETE FROM kv_store WHERE key = ?", (key,))
    conn.commit()
    conn.close()


def keys(prefix: str = "") -> list[str]:
    conn = _connect()
    rows = conn.execute("SELECT key FROM kv_store WHERE key LIKE ?", (f"{prefix}%",)).fetchall()
    conn.close()
    return [r[0] for r in rows]
