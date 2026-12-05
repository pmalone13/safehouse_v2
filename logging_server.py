"""Central log-writing process -- the ONE thing that writes to disk/db
for every other process's SocketHandler-shipped log records. Run this
first, before anything that calls core.logging_setup.get_logger() --
its SocketHandler silently drops records if nothing is listening yet.

Standard library recipe (pickled LogRecord, 4-byte big-endian length
prefix) -- the same wire format logging.handlers.SocketHandler has used
unchanged for a long time, not something specific to this project.
"""
import logging
import pickle
import sqlite3
import struct
from pathlib import Path
from socketserver import StreamRequestHandler, ThreadingTCPServer

REPO_ROOT = Path(__file__).resolve().parent
LOG_DIR = REPO_ROOT / "logs"
LOG_DIR.mkdir(exist_ok=True)
DB_PATH = REPO_ROOT / "logs.db"

_FORMATTER = logging.Formatter("%(asctime)s [%(levelname)s] %(name)s: %(message)s")


def _init_db() -> None:
    conn = sqlite3.connect(DB_PATH)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS log_entries (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            logger_name TEXT NOT NULL,
            level TEXT NOT NULL,
            text TEXT NOT NULL,
            created_at TEXT NOT NULL
        )
    """)
    conn.commit()
    conn.close()


def _write_db(record: logging.LogRecord, iso_time: str) -> None:
    """A FRESH connection per write, not one shared across threads --
    real bug, found live: ThreadingTCPServer hands each connection its
    own thread, but sqlite3 connections default to check_same_thread=True,
    so a single connection created once on the main thread fails for
    every request thread except (by definition) the main thread itself.
    Confirmed via a real traceback the first time two clients connected
    concurrently. Matches bayhouse's own logging_server.py, which
    already does this correctly."""
    conn = sqlite3.connect(DB_PATH, timeout=30)
    conn.execute(
        "INSERT INTO log_entries (logger_name, level, text, created_at) VALUES (?, ?, ?, ?)",
        (record.name, record.levelname, record.getMessage(), iso_time),
    )
    conn.commit()
    conn.close()


class LogRecordHandler(StreamRequestHandler):
    def handle(self) -> None:
        while True:
            header = self.connection.recv(4)
            if len(header) < 4:
                break
            size = struct.unpack(">L", header)[0]
            chunk = self.connection.recv(size)
            while len(chunk) < size:
                chunk += self.connection.recv(size - len(chunk))
            record = logging.makeLogRecord(pickle.loads(chunk))
            self._write(record)

    def _write(self, record: logging.LogRecord) -> None:
        line = _FORMATTER.format(record) + "\n"
        log_path = LOG_DIR / f"{record.name}.log"
        with log_path.open("a", encoding="utf-8") as f:
            f.write(line)
        _write_db(record, self._iso_time(record))

    @staticmethod
    def _iso_time(record: logging.LogRecord) -> str:
        from datetime import datetime, timezone
        return datetime.fromtimestamp(record.created, tz=timezone.utc).isoformat()


class LogServer(ThreadingTCPServer):
    allow_reuse_address = True
    daemon_threads = True

    def __init__(self, host: str = "127.0.0.1", port: int = 9020):
        super().__init__((host, port), LogRecordHandler)
        _init_db()


if __name__ == "__main__":
    # Reads this node's own configured host/port rather than hardcoding
    # 9020 -- two nodes on one machine (e.g. a local test runtime next
    # to bayhouse's own) would otherwise collide on the same port, one
    # server failing to bind while the other silently absorbs both
    # nodes' log streams. Falls back to the old default only if no
    # config exists yet at all.
    try:
        from core.config import load_config
        _config = load_config()
        _host, _port = _config.log_server_host, _config.log_server_port
    except FileNotFoundError:
        _host, _port = "127.0.0.1", 9020
    server = LogServer(_host, _port)
    print(f"logging_server listening on {_host}:{_port}, writing to {LOG_DIR} and {DB_PATH}")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
