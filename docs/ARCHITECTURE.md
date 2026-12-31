# Safehouse v2 — Architecture

This is the technical tour of how a Safehouse node is actually put
together: what runs, what talks to what, and where the trust
boundaries are. For the two things that make this version genuinely
different from the original single-VM Safehouse, see the two
companion specs:

- `docs/AAG_AND_PAIRS.md` — certified, unattended execution
- `docs/MCP_LAYER.md` — direct node-to-node communication

For "how do I stand one of these up," see the root `README.md`.

## 1. One codebase, many nodes

`safehouse_v2` is cloned identically onto every node — there is no
per-node fork or branch. The only thing that differs between, say,
"Bill", "Ted", and "Rufus" is each one's own local, gitignored
`node_config.json` and `peers.json`. Everything in `core/` and
`transports/` reads a node's identity, capabilities, and peer list
through `core/config.py` rather than hardcoding anything — the same
code runs unmodified on every node.

A node's actual uniqueness — its own memory, its own `CLAUDE.md`, any
project-specific code or data it has built up over time — lives in a
**second, sibling repo** (that node's "Projects" repo), never inside
this one. `node_config.json`'s `projects_dir` points at it. This repo
is runtime code; that repo is the node's own life.

```
some-host/
├── safehouse_v2/          <- this repo, identical on every node
│   ├── node_config.json   <- gitignored, unique per node
│   └── peers.json         <- gitignored, unique per node
└── my_node_projects/      <- this node's own repo, its own memory
    └── CLAUDE.md          <- who this node is, who it serves
```

## 2. What a node is actually running

`scripts/run_node.py` starts, and `scripts/stop_node.py` cleanly stops,
one labeled process group per node:

| Process | What it does |
|---|---|
| `logging_server.py` | the one process that writes every other process's shipped log records to `logs.db`. Start this first — every other process silently drops its log records if this isn't up. |
| `core.coordinator` | claims queued messages, spawns Claude turns |
| `transports.mcp_server` | the Tailscale-bound peer-facing MCP server |
| `scripts.email_poll_loop` | polls for node-to-node peer email (ingest + deliver) |
| `transports.paul_email_transport` | this node's own human-facing inbox (ingest + deliver) |
| `scripts.aag_scheduler` | sweeps and fires due, published AAG Pairs |
| `core.webapp` | the read-only status/queue/AAG/logs dashboard |
| `transports.twilio_webhook` / `scripts.twilio_poll_loop` | optional, only if this node is configured for Twilio SMS |

Every process is plain Python, no application server, no container
runtime assumed — `ThreadingHTTPServer`/stdlib `http.server` for the
webapp, a bare SQLite file per concern for storage. This matches the
rest of the Safehouse lineage's own "plain Python over managed
platforms" philosophy.

## 3. Node identity and the capability model

A node declares what it's allowed to do in its own `node_config.json`,
not in code. `core/capabilities.py` defines six boxed primitives:

```
store, internet, python_exec, cron, api_creds, github_repo
```

A capability absent from a node's config is **not granted** — there is
no default-allow. `core/capabilities.require_capability()` raises
`PermissionError` the instant something tries to use a capability that
isn't there. The AAG system is the main consumer of this today:
drafting or publishing an AAG Pair requires `python_exec` (every entry
executes Python), and a cron-triggered one additionally requires
`cron` — checked again at *publish* time, not just at draft time, since
a capability can be revoked in between.

Google Drive access is a separate, three-valued field
(`drive_access`: `"none"` / `"read"` / `"read_write"`) rather than a
seventh boolean capability — it needs its own credential paths
alongside the access level, and folding a three-valued feature into a
strictly-boolean set would split its real state across two places
instead of one.

## 4. The message lifecycle

1. **Ingest.** A transport (the node's own Gmail inbox via
   `transports/paul_email_transport.py`, a peer's encrypted email via
   `transports/email_transport.py`, or a peer's direct MCP `ask()` call
   via `transports/mcp_server.py`) receives a message.
2. **Fixed commands short-circuit.** `core/commands.py` recognizes
   `ping` / `status` / `help` / `run_action <name>` and
   `core/dispatch.py` answers them **synchronously, inline, with zero
   Claude involvement** — these never touch the queue. Anything else is
   free-form and proceeds to step 3.
3. **Enqueue.** The message lands on `core/queue_db.py`'s `messages`
   table — a plain SQLite FIFO using the same `BEGIN IMMEDIATE`
   claim-oldest-unclaimed pattern proven across every prior
   Safehouse-family instance (Ted's original `queue_db.py`, Rufus's own
   copy, bayhouse's `analyzeBirdClips.py`). Any attached files are
   written to `received_files/` by `core/file_storage.py` first — the
   queue payload carries a path reference, never raw bytes, and never a
   base64 blob buried in a column.
4. **Claim and spawn.** `core/coordinator.py` claims the oldest
   unclaimed row and spawns exactly one
   `claude -p --permission-mode dontAsk --allowedTools ...` turn,
   `cwd`'d into the node's Projects repo. One spawn is running at a
   time, full stop — never two concurrently.
5. **Cold start, stay-alive.** Every spawn starts with a brand-new,
   empty-context session — `coordinator.py` never passes `--resume`.
   What happens after that is the turn's own call, governed by its
   `CLAUDE.md`'s STAY-ALIVE PROTOCOL: handle the message, explicitly
   mark its own originating row done (never trust the CLI's last words
   as "the reply" — a real, reproduced failure mode once had a turn
   narrate its own process ["now polling in the background..."] as if
   that narration were the answer), then decide whether to keep
   watching the queue for a while longer before actually exiting. This
   is what lets a burst of several messages arriving close together get
   answered by one coherent, context-sharing session instead of several
   context-free ones.
6. **Reply, delivery.** Whichever transport the message arrived on
   delivers the completed row's reply — a threaded Gmail reply for the
   node's own inbox, an encrypted attachment for a peer over email, or
   a direct return value for a peer's blocking MCP `ask()` call.

A turn's Bash access is deliberately narrow: exactly one command family
(`scripts/aag_cli.py`, for AAG authoring) — not a raw shell. Everything
else a turn needs beyond `Read`/`Write`/`Edit`/`Glob`/`WebSearch`/
`WebFetch` goes through a locally-spawned MCP tool
(`mcp__pair__call_pair`, see `docs/MCP_LAYER.md` §2) rather than an
arbitrary subprocess call.

## 5. Storage

Every database is a plain, per-node-local SQLite file, gitignored —
nothing here is shared or synced between nodes:

| File | Holds |
|---|---|
| `queue.db` | the message FIFO (§4) |
| `aag.db` | AAG Pair definitions, evaluations, and execution history |
| `store.db` | the `store` capability's binary-safe key/value store, scoped per AAG entry |
| `logs.db` | every process's shipped log records |
| `received_files/` | durable copies of inbound attachments |
| `shpids/` | plain-file side channel for live-turn observability (see §7) |

`core/store.py` is deliberately binary-safe end to end — it never
decodes anything itself, callers decide. This is a direct fix for a
real corruption bug in the original Safehouse's `drive_sync.py`, which
read every synced file as UTF-8 text and silently mangled a `.docx`
and, separately, a real SSN image and a passport scan. Every later
module that moves file bytes (`core/file_storage.py`,
`transports/drive_client.py`) inherits this same discipline.

## 6. Logging

One central `logging_server.py` process is the only thing that ever
writes to `logs.db` or the rotating log files under `logs/`. Every
other process gets its own named logger via `core/logging_setup.py`'s
`get_logger()`, shipping records over a plain TCP `SocketHandler` to
whatever `log_server_host`/`log_server_port` this node's own config
says (resolved per-node specifically because two nodes sharing one
physical machine once leaked one node's entire log stream into the
other's `logs.db` before this was fixed). If the log server isn't
running, records are silently dropped — check it's actually up first
whenever "nothing shows up in the logs."

## 7. The webapp — a read-only window into a node

`core/webapp.py`, bound to `tailscale_ip:webapp_port` (default 8766),
tailnet-only, no login layer (there's no credential store in
`safehouse_v2` to check against). One HTML page, vanilla JS, no
framework. Routes, all read-only:

- `GET /api/status` — node name, granted capabilities, per-process
  liveness
- `GET /api/aag` / `GET /api/aag/<name>` — AAG entries and their
  execution history
- `GET /api/queue` — recent queue history, paginated/searchable
- `GET /api/logs` — `logs.db`, filterable by logger name / level /
  text / time range
- `POST /api/telemetry/<source_type>` — a data-push ingest point (a
  companion phone app's location/transcription pushes land here,
  landing in `logs.db` under their own `telemetry.<source_type>`
  logger — reuses the existing logging pipeline rather than inventing
  a second storage mechanism)

This is the one piece of the architecture that's node-specific in
scope today (built for, and proven on, a specific node first) but
lives in the shared runtime so every clone gets it for free.

### SHPID — a separate, out-of-band observability channel

Independent of the webapp and of MCP, `shpids/` is a plain-file side
channel a human with shell access on the same machine can use to watch
or interrupt a specific live, long-running turn: `shpid_<pid>` is a
running activity log the turn appends to as it works (deleted as its
own last act on exit); `shpid_<pid>_input` is a one-shot JSON
`{"message": "..."}` file anything can drop in, which the turn checks
and treats as Paul speaking directly — e.g. "shut down all work and
commit and exit." `core/shpid.py` (and the `ShpidWhoami`/`ShpidLog`/
`ShpidCheckInput`/`ShpidCleanup` System Pairs that expose it to a turn,
see `docs/AAG_AND_PAIRS.md`) is what finds a turn's real OS pid by
walking its own process ancestry, since each Bash call gets a fresh
shell with no persisted state to stash a pid in.

## 8. Security model, summarized

The recurring pattern across this whole architecture is: **a prompt
telling an LLM turn "only do X if Y" is never treated as the actual
security boundary** — the enforcement always lives in plain code the
turn cannot talk its way around:

- A capability absent from `node_config.json` fails closed in
  `core/capabilities.py`, checked by `scripts/aag_cli.py` itself, not
  merely requested of the turn.
- `scripts/aag_cli.py publish`/`unpublish`/`delete` check
  `--requested-by` against `aag_authorized_approvers` **in code** —
  confirmed live, including the negative case: an unauthorized
  approval attempt is rejected and `aag.db` shows the entry's status
  genuinely never changed, regardless of what the calling turn believed.
- The deterministic safety check (`core/aag_analyzer.py`) always runs
  before an AAG entry is even stored, and can never be skipped by any
  verdict from the separate semantic evaluation.
- Node-to-node email traffic is Fernet-encrypted, and a message that
  fails to decrypt is dropped silently with **no reply at all** — so
  this channel can never become a decryption oracle.
- MCP-over-Tailscale inherits WireGuard encryption from Tailscale
  itself; nothing on that path is reachable off the tailnet.
- `core/store.py`/`core/file_storage.py` never decode file content
  themselves, closing off a real, previously-confirmed corruption class.

See `docs/AAG_AND_PAIRS.md` and `docs/MCP_LAYER.md` for where each of
these specifically applies.
