# safehouse_v2 -- shared Safehouse runtime

ORIENTATION DOC for a session working on this repo's OWN code (the
shared runtime). This is NOT the file a spawned per-node Claude turn
reads at message-handling time -- that's `CLAUDE_node_template.md`,
copied into each node's own Projects repo. This file is for whoever is
building/maintaining the runtime itself.

## What this is

`safehouse_v2` is the shared core runtime for every Safehouse node
(Ted, Rufus, the Pixel phone -- Bill/bayhouse stays its own separate
repo on purpose, see STATUS below). One codebase, cloned onto every
runtime; each node's own LOCAL, gitignored `node_config.json` is the
only thing that differs between them. A node's actual project/memory
data lives in a SEPARATE sibling repo (that node's "Projects" repo),
never inside this one -- this repo is code only.

Built out of a real architecture-merge discussion (2026-12), picking
the most proven piece of each of the three independent
reimplementations of the same pattern that already existed
(Ted/safehouse: most mature -- long-lived coordinator, Ted Protocol,
retry/outage handling; Rufus/bayhouseMain's own `safehouse/` folder:
simplest; Bill/bayhouse: the actor/capability model and
`DeviceController` ABC).

## Two-repo-per-instance convention

Every node gets exactly two repos:
1. **This one** (`safehouse_v2`), cloned identically everywhere --
   shared runtime code, no node-specific data.
2. **That node's own "Projects" repo** (e.g. `ted_projects/`),
   containing `CLAUDE.md` (copy `CLAUDE_node_template.md` here as the
   starting point) plus whatever that node's own driver packages/
   project folders hold. This is where a node's own uniqueness lives
   (Ted's travel webapp, Rufus's accounting scripts, Bill's Pairings).

`node_config.json`'s `projects_dir` points at wherever that node's
Projects repo actually sits, relative to this repo's own root --
typically a sibling directory (`"../ted_projects"`), per however the
two were laid out when that node was set up.

## Layout

- `core/` -- transport-agnostic: `config.py` (loads node_config.json/
  peers.json), `capabilities.py` (the 6 boxed/sandboxed primitives:
  store, internet, python_exec, cron, api_creds, github_repo -- absent
  = not granted, fails closed), `store.py` (binary-safe key/value
  store -- see its own docstring for why that matters), `queue_db.py`
  (the claim-oldest-unclaimed message queue + retry/outage tracking),
  `commands.py` (the fixed-command grammar: ping/status/help/
  run_action, shared by every transport), `dispatch.py` (the actual
  zero-Claude handlers for those commands), `actions.py` (empty
  registry a driver package plugs named actions into -- generalizes
  Bill's "RUN a Pairing" without baking Pairings into the core),
  `coordinator.py` (spawns one `claude -p --permission-mode
  bypassPermissions` turn per queued message, cwd'd into that node's
  Projects dir), `outbound.py` (send() -- try MCP, fall back to email).
- `transports/` -- `crypto.py` (Fernet, email-transport only),
  `google_client.py` (Gmail OAuth), `email_transport.py` (ingest +
  deliver_pending_replies), `mcp_server.py` (the primary transport,
  bound to this node's Tailscale IP), `mcp_client.py` (outbound MCP
  calls to a peer).
- `logging_server.py` -- the one process that writes every other
  process's socket-shipped log records to disk/db. Start this first.
- `scripts/run_node.py` -- starts everything for one node. `scripts/
  email_poll_loop.py`, `scripts/generate_fernet_key.py` (one-time
  per-peer setup).
- `node_config.example.json`, `peers.example.json` -- copy to
  `node_config.json`/`peers.json` (gitignored) and fill in per node.

## Design decisions worth remembering (so they aren't re-litigated)

- **MCP transport inherits Tailscale's own WireGuard encryption; no
  extra app-level layer.** Email keeps Fernet, since it crosses the
  open internet and Tailscale doesn't apply there. Revisit only if a
  second encryption layer is deliberately wanted on the MCP path too.
- **Fixed commands (ping/status/help/run_action) never touch the
  queue and never spawn Claude** -- resolved synchronously inside
  whichever transport received them, logged the same way regardless
  of transport. Only `ask()` (free-form) is slow enough to need the
  queue + a disposable spawn.
- **One spawn per message in this initial version** -- NOT Ted's
  current production design, which lets one long-lived session
  self-claim a whole burst of messages for real conversational
  continuity. Left out deliberately to keep this first version
  provable; revisit once the base (queue + MCP + email) is proven
  working end to end on a real second node.
- **`queue_db.mark_done()` requires a real reply string.** Ted's
  current coordinator has a known, unfixed bug where a session can
  exit "done" having silently done nothing visible (no reply, no
  commit) -- requiring a non-empty reply here closes that off
  mechanically rather than relying on the turn to behave.
- **Store is binary-safe from the start.** The legacy safehouse repo's
  `drive_sync.py` read every file as UTF-8 text and silently corrupted
  any binary content synced through it -- confirmed against a real
  SSN image and passport. `core/store.py` never decodes anything
  itself; callers decide.
- **The `mcp` package's API is NOT what older docs/examples show.**
  v2.x renamed `FastMCP` -> `MCPServer` (`mcp.server.mcpserver`), and
  the streaming-HTTP client helper is `streamable_http_client` (one
  underscore placement, easy to mistype), returning a plain
  `(read, write)` 2-tuple. Verified via direct introspection of the
  installed package before writing `mcp_server.py`/`mcp_client.py`,
  and via a real loopback smoke test (server + client, actual HTTP
  round trip, not just import-checked) -- re-verify against whatever
  version is actually installed if this ever breaks on a different
  node's setup.

## STATUS as of first build (2026-12-04)

Built: everything in `core/` and `transports/` above, plus
`logging_server.py` and the `scripts/` entrypoints. Verified by actual
execution, not just read-through:
- A real MCP server+client round trip over loopback HTTP (`ping` ->
  `"pong"`) -- the exact wire path `mcp_server.py`/`mcp_client.py`
  use, confirmed against the real installed SDK version.
- [fill in further verification results below as they're run, same
  honesty convention every prior Safehouse-family repo has used --
  "not yet device-tested" is a normal, expected state to write down,
  not something to paper over]

**NOT yet verified**: the full coordinator -> real `claude -p` spawn
path (needs a real spawn, not simulated, to confirm `build_prompt`/
`spawn_claude`/`mark_done` actually work end to end); the Gmail OAuth
flow (needs a real client_secret.json + a browser consent flow, one
per Gmail account); a real cross-machine MCP call over an actual
Tailscale link (this session only had one machine to test against,
via loopback -- the exact same code path, but not proof Tailscale
routing/firewalling cooperates); `core/outbound.py`'s MCP-then-email
fallback (needs two real nodes, one made deliberately unreachable).

**Deferred, not forgotten** (explicitly out of scope for this build
pass -- "Base + Tailscale + Google API first"): Twilio notifications
(coordinator's `notify_outage`/`notify_terminal_failure` just log for
now), Drive/Photos API scopes, the shared observability dashboard
discussed alongside this merge (Bill's Devices/Pairings UI and Ted's
travel webapp staying node-specific driver plugins into it), Ted's
full stay-alive multi-message-per-session design.

**Next real test, per Paul's own sequencing**: copy an existing
node's Projects folder to a new location, clone this repo alongside
it, fill in a real `node_config.json`/`peers.json`/Gmail OAuth
credentials, and run it as a genuine peer ("Ted v2") next to the
still-running legacy Ted before cutting over. Rufus, then the Pixel,
follow after Ted v2 is proven.
