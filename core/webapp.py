"""Node companion webapp -- a read-only view of this node's own AAG
entries/executions, message queue history, logs, and process health.
Shared, node-agnostic code (lives here in core/, not any one node's
Projects repo) so every node -- Ted, Bill, Rufus, the future phone --
gets this for free from the same safehouse_v2 clone, same convention as
every other core/ module.

Deliberately plain stdlib http.server, no framework -- matches this
whole project's "plain Python over managed platforms" philosophy
(bayhouse's own bird_dashboard_server.py is the precedent). Read-only:
there is no route here that mutates aag.db/queue.db/logs.db -- authoring
AAG entries stays on scripts/aag_cli.py's own approval-gated path, this
is a VIEWING convenience only, same split already called out in
safehouse_v2's own CLAUDE.md before this was built.

Auth: tailnet-only, no login layer. Bound to this node's own
tailscale_ip (same as transports/mcp_server.py) rather than 0.0.0.0, so
reaching this at all already implies being on the tailnet -- there is
no people.db-equivalent credential store in safehouse_v2 to check
against, unlike bayhouse's own session-cookie-gated dashboard. If that
assumption ever needs tightening, revisit then rather than guessing at
a login system nothing else here has.
"""
import json
import os
import re
import sqlite3
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse, parse_qs

from core import aag_db
from core import queue_db
from core.config import load_config
from core.logging_setup import get_logger

log = get_logger("core.webapp")

REPO_ROOT = Path(__file__).resolve().parent.parent
LOGS_DB_PATH = REPO_ROOT / "logs.db"
PIDFILE_PATH = REPO_ROOT / "run_node.pids.json"


def _logs_where(logger_name: str | None, level: str | None, since: str | None, q: str | None) -> tuple[str, list]:
    """Shared WHERE-fragment builder for _query_logs()/_count_logs() --
    same drift-avoidance reasoning as queue_db's own _search_clause():
    a paged result and its total count must filter identically."""
    clauses, params = [], []
    if logger_name:
        clauses.append("logger_name LIKE ?")
        params.append(f"%{logger_name}%")
    if level:
        clauses.append("level = ?")
        params.append(level.upper())
    if since:
        clauses.append("created_at >= ?")
        params.append(since)
    if q:
        clauses.append("text LIKE ?")
        params.append(f"%{q}%")
    where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    return where, params


def _query_logs(logger_name: str | None, level: str | None, since: str | None,
                 q: str | None, limit: int, offset: int) -> list[dict]:
    if not LOGS_DB_PATH.exists():
        return []
    conn = sqlite3.connect(LOGS_DB_PATH)
    where, params = _logs_where(logger_name, level, since, q)
    rows = conn.execute(
        f"SELECT logger_name, level, text, created_at FROM log_entries {where} "
        f"ORDER BY id DESC LIMIT ? OFFSET ?",
        (*params, limit, offset),
    ).fetchall()
    conn.close()
    return [{"logger_name": r[0], "level": r[1], "text": r[2], "created_at": r[3]} for r in rows]


def _count_logs(logger_name: str | None, level: str | None, since: str | None, q: str | None) -> int:
    if not LOGS_DB_PATH.exists():
        return 0
    conn = sqlite3.connect(LOGS_DB_PATH)
    where, params = _logs_where(logger_name, level, since, q)
    n = conn.execute(f"SELECT COUNT(*) FROM log_entries {where}", params).fetchone()[0]
    conn.close()
    return n


_SOURCE_TYPE_RE = re.compile(r"^[a-zA-Z0-9_-]{1,64}$")
_telemetry_loggers: dict[str, "logging.Logger"] = {}


def _telemetry_logger(source_type: str):
    """One logger per telemetry source type (e.g. "location", "words"),
    cached so repeated pushes don't re-add a SocketHandler each time --
    get_logger() already guards against that itself (checks
    logger.handlers before adding one), but caching here avoids the
    repeated dict/attribute lookups on a per-push hot path. Logged under
    a "telemetry.<type>" name so it's a distinct, filterable slice of
    this node's own logs.db -- the SAME viewer (GET /api/logs, with the
    paging/search just added) is how a human reads this back, no new UI
    needed."""
    if source_type not in _telemetry_loggers:
        _telemetry_loggers[source_type] = get_logger(f"telemetry.{source_type}")
    return _telemetry_loggers[source_type]


def _process_health() -> dict:
    """Best-effort liveness per labeled subprocess from run_node.py's own
    pidfile. os.kill(pid, 0) is a reliable liveness probe on Linux (the
    primary target for this -- ted-v2) but not guaranteed on Windows, so
    any OSError there is reported as 'unknown' rather than crashing the
    whole status view over one unreliable check."""
    if not PIDFILE_PATH.exists():
        return {}
    pids = json.loads(PIDFILE_PATH.read_text(encoding="utf-8"))
    result = {}
    for label, pid in pids.items():
        try:
            os.kill(pid, 0)
            result[label] = "running"
        except ProcessLookupError:
            result[label] = "stopped"
        except PermissionError:
            result[label] = "running"
        except OSError:
            result[label] = "unknown"
    return result


def _status_payload(config) -> dict:
    return {
        "node_name": config.node_name,
        "tailscale_ip": config.tailscale_ip,
        "capabilities": sorted(config.capabilities),
        "processes": _process_health(),
        "checked_at": datetime.now(timezone.utc).isoformat(),
    }


_PAGE = """<!doctype html>
<html><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{node_name} -- node companion</title>
<style>
body {{ font-family: system-ui, sans-serif; margin: 2rem; max-width: 1000px; }}
h1 {{ margin-bottom: 0.2rem; }}
.sub {{ color: #666; margin-bottom: 1.5rem; }}
nav button {{ margin-right: 0.5rem; padding: 0.4rem 0.9rem; cursor: pointer; }}
nav button.active {{ font-weight: bold; }}
table {{ border-collapse: collapse; width: 100%; margin-top: 1rem; }}
td, th {{ border-bottom: 1px solid #ddd; padding: 0.4rem 0.6rem; text-align: left; font-size: 0.9rem; }}
pre {{ white-space: pre-wrap; word-break: break-word; font-size: 0.85rem; }}
section {{ display: none; }}
section.active {{ display: block; }}
.toolbar {{ display: flex; gap: 0.5rem; align-items: center; margin-top: 0.5rem; }}
.toolbar input[type=search] {{ flex: 1; padding: 0.3rem 0.5rem; }}
.toolbar button {{ padding: 0.3rem 0.8rem; cursor: pointer; }}
.toolbar button:disabled {{ cursor: default; opacity: 0.5; }}
.pageinfo {{ color: #666; font-size: 0.85rem; white-space: nowrap; }}
</style></head>
<body>
<h1>{node_name}</h1>
<div class="sub">node companion webapp -- read-only, tailnet-only</div>
<nav>
<button data-section="status" class="active">Status</button>
<button data-section="aag">AAG</button>
<button data-section="queue">Queue</button>
<button data-section="logs">Logs</button>
</nav>
<section id="status" class="active"><h2>Status</h2><pre id="status-out">loading...</pre></section>
<section id="aag"><h2>AAG entries</h2><table id="aag-out"><tbody></tbody></table></section>
<section id="queue">
  <h2>Queue messages</h2>
  <div class="toolbar">
    <input type="search" id="queue-q" placeholder="search channel/source/payload/reply/tag...">
    <button id="queue-prev">&laquo; prev</button>
    <span class="pageinfo" id="queue-pageinfo"></span>
    <button id="queue-next">next &raquo;</button>
  </div>
  <table id="queue-out"><tbody></tbody></table>
</section>
<section id="logs">
  <h2>Logs</h2>
  <div class="toolbar">
    <input type="search" id="logs-q" placeholder="search message text...">
    <input type="text" id="logs-logger" placeholder="logger name, e.g. telemetry.location" style="max-width: 14rem;">
    <button id="logs-prev">&laquo; prev</button>
    <span class="pageinfo" id="logs-pageinfo"></span>
    <button id="logs-next">next &raquo;</button>
  </div>
  <table id="logs-out"><tbody></tbody></table>
</section>
<script>
document.querySelectorAll("nav button").forEach(btn => {{
  btn.addEventListener("click", () => {{
    document.querySelectorAll("nav button").forEach(b => b.classList.remove("active"));
    document.querySelectorAll("section").forEach(s => s.classList.remove("active"));
    btn.classList.add("active");
    document.getElementById(btn.dataset.section).classList.add("active");
  }});
}});

fetch("/api/status").then(r => r.json()).then(d => {{
  document.getElementById("status-out").textContent = JSON.stringify(d, null, 2);
}});
fetch("/api/aag").then(r => r.json()).then(rows => {{
  const tbody = document.querySelector("#aag-out tbody");
  tbody.innerHTML = "<tr><th>name</th><th>status</th><th>trigger</th></tr>" +
    rows.map(e => `<tr><td>${{e.name}}</td><td>${{e.verification_status}}</td><td>${{e.trigger_type || ""}}</td></tr>`).join("");
}});

// Shared paging helper for the two "long list" sections (queue, logs).
// Debounces the search box (300ms) so every keystroke doesn't fire a
// request, and disables prev/next at the ends of the result set based
// on the real "total" the API returns -- never guessed client-side.
function makePager(opts) {{
  const state = {{ offset: 0, limit: opts.limit, q: "", logger_name: "" }};
  const qInput = document.getElementById(opts.qId);
  const loggerInput = opts.loggerId ? document.getElementById(opts.loggerId) : null;
  const prevBtn = document.getElementById(opts.prevId);
  const nextBtn = document.getElementById(opts.nextId);
  const pageInfo = document.getElementById(opts.pageInfoId);
  const tbody = document.querySelector(opts.tableId + " tbody");
  let debounceTimer = null;

  function load() {{
    const params = new URLSearchParams({{ limit: state.limit, offset: state.offset }});
    if (state.q) params.set("q", state.q);
    if (state.logger_name) params.set("logger_name", state.logger_name);
    fetch(opts.apiPath + "?" + params.toString()).then(r => r.json()).then(d => {{
      tbody.innerHTML = opts.renderHeader + d.items.map(opts.renderRow).join("");
      const shownFrom = d.total === 0 ? 0 : state.offset + 1;
      const shownTo = Math.min(state.offset + d.items.length, d.total);
      pageInfo.textContent = `${{shownFrom}}-${{shownTo}} of ${{d.total}}`;
      prevBtn.disabled = state.offset <= 0;
      nextBtn.disabled = state.offset + state.limit >= d.total;
    }});
  }}
  qInput.addEventListener("input", () => {{
    clearTimeout(debounceTimer);
    debounceTimer = setTimeout(() => {{ state.q = qInput.value; state.offset = 0; load(); }}, 300);
  }});
  if (loggerInput) {{
    loggerInput.addEventListener("input", () => {{
      clearTimeout(debounceTimer);
      debounceTimer = setTimeout(() => {{ state.logger_name = loggerInput.value; state.offset = 0; load(); }}, 300);
    }});
  }}
  prevBtn.addEventListener("click", () => {{ state.offset = Math.max(0, state.offset - state.limit); load(); }});
  nextBtn.addEventListener("click", () => {{ state.offset += state.limit; load(); }});
  load();
}}

makePager({{
  apiPath: "/api/queue", qId: "queue-q", prevId: "queue-prev", nextId: "queue-next",
  pageInfoId: "queue-pageinfo", tableId: "#queue-out", limit: 50,
  renderHeader: "<tr><th>id</th><th>channel</th><th>source</th><th>status</th><th>created</th></tr>",
  renderRow: m => `<tr><td>${{m.id}}</td><td>${{m.channel}}</td><td>${{m.source}}</td><td>${{m.status}}</td><td>${{m.created_at || ""}}</td></tr>`,
}});

makePager({{
  apiPath: "/api/logs", qId: "logs-q", loggerId: "logs-logger", prevId: "logs-prev", nextId: "logs-next",
  pageInfoId: "logs-pageinfo", tableId: "#logs-out", limit: 100,
  renderHeader: "<tr><th>time</th><th>level</th><th>logger</th><th>message</th></tr>",
  renderRow: l => `<tr><td>${{l.created_at}}</td><td>${{l.level}}</td><td>${{l.logger_name}}</td><td>${{l.text}}</td></tr>`,
}});
</script>
</body></html>
"""


class Handler(BaseHTTPRequestHandler):
    config = None  # set in main()

    def _json(self, payload) -> None:
        body = json.dumps(payload).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _html(self, body: str) -> None:
        data = body.encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self) -> None:  # noqa: N802 -- stdlib-mandated method name
        parsed = urlparse(self.path)
        qs = parse_qs(parsed.query)
        try:
            if parsed.path == "/":
                self._html(_PAGE.format(node_name=self.config.node_name))
            elif parsed.path == "/api/status":
                self._json(_status_payload(self.config))
            elif parsed.path == "/api/aag":
                self._json(aag_db.list_entries())
            elif parsed.path.startswith("/api/aag/"):
                name = parsed.path.removeprefix("/api/aag/")
                entry = aag_db.get(name)
                if entry is None:
                    self.send_response(404)
                    self.end_headers()
                    return
                entry["executions"] = aag_db.get_executions(name)
                self._json(entry)
            elif parsed.path == "/api/queue":
                limit = int(qs.get("limit", ["50"])[0])
                offset = int(qs.get("offset", ["0"])[0])
                search = qs.get("q", [None])[0]
                self._json({
                    "items": queue_db.list_recent(limit, offset, search),
                    "total": queue_db.count_recent(search),
                    "limit": limit, "offset": offset,
                })
            elif parsed.path == "/api/logs":
                logger_name = qs.get("logger_name", [None])[0]
                level = qs.get("level", [None])[0]
                since = qs.get("since", [None])[0]
                q = qs.get("q", [None])[0]
                limit = int(qs.get("limit", ["100"])[0])
                offset = int(qs.get("offset", ["0"])[0])
                self._json({
                    "items": _query_logs(logger_name, level, since, q, limit, offset),
                    "total": _count_logs(logger_name, level, since, q),
                    "limit": limit, "offset": offset,
                })
            else:
                self.send_response(404)
                self.end_headers()
        except Exception:
            log.exception("webapp request failed: %s", self.path)
            self.send_response(500)
            self.end_headers()

    def do_POST(self) -> None:  # noqa: N802 -- stdlib-mandated method name
        """Telemetry ingest -- the "data push to a server on a node"
        piece of the phone app's three modes (chat/webapp-view/telemetry).
        POST /api/telemetry/<source_type> with a JSON body {"text": "..."}
        -- one call per telemetry entry (a location fix, a transcribed
        utterance, etc.), written straight into THIS node's own logs.db
        under a distinct "telemetry.<source_type>" logger name, same
        SocketHandler-to-logging_server.py path every other process in
        this repo already uses. Deliberately NOT a new storage mechanism
        -- reuses the exact pipe/viewer (GET /api/logs, with the
        paging/search already built) rather than inventing a second one.
        """
        parsed = urlparse(self.path)
        try:
            if not parsed.path.startswith("/api/telemetry/"):
                self.send_response(404)
                self.end_headers()
                return
            source_type = parsed.path.removeprefix("/api/telemetry/")
            if not _SOURCE_TYPE_RE.match(source_type):
                self.send_response(400)
                self.end_headers()
                self.wfile.write(b'{"error": "source_type must match [a-zA-Z0-9_-]{1,64}"}')
                return
            length = int(self.headers.get("Content-Length", 0))
            raw = self.rfile.read(length) if length else b"{}"
            body = json.loads(raw.decode("utf-8") or "{}")
            text = body.get("text")
            if not text or not isinstance(text, str):
                self.send_response(400)
                self.end_headers()
                self.wfile.write(b'{"error": "body must be JSON with a non-empty string \\"text\\" field"}')
                return
            _telemetry_logger(source_type).info(text)
            self._json({"ok": True, "source_type": source_type})
        except Exception:
            log.exception("telemetry ingest failed: %s", self.path)
            self.send_response(500)
            self.end_headers()

    def log_message(self, fmt, *args) -> None:  # route access logs through our own logger
        log.info("%s - " + fmt, self.address_string(), *args)


class WebappServer(ThreadingHTTPServer):
    allow_reuse_address = True
    daemon_threads = True


def main() -> None:
    config = load_config()
    Handler.config = config
    server = WebappServer((config.tailscale_ip, config.webapp_port), Handler)
    log.info("webapp listening on %s:%s for node '%s'",
             config.tailscale_ip, config.webapp_port, config.node_name)
    print(f"node companion webapp: http://{config.tailscale_ip}:{config.webapp_port}/")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
