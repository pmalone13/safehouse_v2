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
  `google_client.py` (Gmail OAuth, incl. `send_reply()` for a plain
  threaded reply), `email_transport.py` (NODE-TO-NODE peer traffic
  only -- Fernet-encrypted, registered peers), `paul_email_transport.py`
  (the PAUL-FACING channel -- this node's own dedicated inbox, any
  sender, plain unencrypted threaded replies; see PAUL-FACING INGEST
  below), `mcp_server.py` (the primary transport, bound to this node's
  Tailscale IP), `mcp_client.py` (outbound MCP calls to a peer).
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

## PAUL-FACING INGEST (added 2026-12-04, same day as the first build)

A real gap, caught by Ted's own review of the first commit (relayed
through the Ted Protocol) rather than found internally: the first
build only ever handled NODE-TO-NODE peer traffic
(`transports/email_transport.py`, `mcp_server.py`'s tools) -- nothing
made a node reachable BY PAUL at all, which is the actual job legacy
Ted's `email_monitor.py`/`twilio_webhook.py` do day to day.

`transports/paul_email_transport.py` closes the email half of that gap
(Twilio/SMS stays deferred, per the original "Base + Tailscale +
Google API first" scope). Same accepted tradeoff as legacy Ted's own
`email_monitor.py`: this node's dedicated inbox, read directly, ANY
sender, no wake-word/topic/permission gating -- the inbox itself is
the trust boundary, not per-message filtering. Two jobs: `ingest()`
(new mail -> queue, baseline-seeded on first poll like every other
detector in this lineage) and `deliver_pending_replies()` (completed
queue rows -> a real, plain, THREADED reply via the new
`google_client.send_reply()` -- NOT Fernet-encrypted, since this is
Paul's own readable inbox, not an encrypted peer channel).

## CONTROLLED-TEST TAGGING (added 2026-12-04, Paul's change request via Ted)

Paul wants to test against the REAL production inbox/number, not a
separate test account, with a way to find and review test traffic
afterward. Two independent conventions, agreed cross-system with Ted
so a tag means the same thing on both sides (`core/test_tag.py`):
1. Body-prefix: `TEST<TAG>` immediately at the start of the message,
   no separator needed (`"TESTABC are you up?"` -> tag `ABC`).
2. Gmail plus-addressing: `<account>+TEST<TAG>@<domain>` -- detectable
   from the `Delivered-To` header alone, without opening the body (see
   `google_client.get_message_detail()`'s new `delivered_to` field).

A tag is stored as a REAL `queue_db` column (not buried in payload
JSON) specifically so a test run is SQL-filterable afterward -- Ted's
own recommendation when this was agreed. Every `core/coordinator.py`
log line for a tagged message's lifecycle is prefixed `[tag=X]`, and
the reply itself gets a visible `[TEST:X] ` prefix -- applied ONCE, in
`coordinator.process_one()` before `mark_done()`, so every transport
that eventually delivers it (email, MCP's `ask()`) sees the same
already-tagged text rather than each transport needing to remember to
prefix it itself.

**A tagged message is NOT diverted here** -- this side is supposed to
answer it. Legacy Ted diverts on ITS end instead (its own new
`test_tag.py`, wired into `twilio_webhook.py`/`email_monitor.py`),
specifically so the two systems polling the same inbox don't
double-answer the same tagged message. Worth a real end-to-end sanity
check once both sides are live: send one `TESTXX` message and confirm
exactly one system answers it, not zero and not two.

**Real bug found and fixed the same day, testing the above against a
live message**: `ingest()`'s `TEST<TAG>` body-prefix check ran against
a `"Subject: ...\n\n<body>"`-prefixed string, but `detect_prefix()` is
start-anchored -- prepending the subject line silently defeated every
prefix match. Only the plus-address convention ever actually worked.
Fixed to check `detail["body_text"]` directly, then reconstruct the
subject-prefixed `text` field afterward from whatever remains once a
match strips the tag off.

## LOCAL HANDOFF FOR SAME-MACHINE STUB GENERATIONS (added 2026-12-05)

Paul's own question, standing up the first real test node
("bill-v2-test," production bayhouse's throwaway test double, same
physical machine as production): "production Bill is also running on
this machine, how are you going to detect what to give to your stub?
Same problem for Ted." Narrowing each stub's own `paul_email_ingest_query`
(the original fix, see PAUL-FACING INGEST above) only reduces collision
odds -- it doesn't eliminate the root cause, which is MULTIPLE
INDEPENDENT POLLERS reading the same Gmail account. That's the exact
shape of bug already hit once testing Ted against Ted v2.

**The actual fix**: production stays the SOLE Gmail poller on a given
machine for a given account, full stop. A new config value,
`node_config.json`'s `paul_email_ingest_mode` (`"poll"` default,
`"disabled"` opt-in), lets a stub/test generation skip its own
`ingest()` polling entirely -- `deliver_pending_replies()` is
unaffected either way, since sending a reply never polls anything,
there's nothing to race. Production's own existing poller (bayhouse's
`email_topic_monitor.py`, for this first instance) detects mail
addressed to a registered stub's own Gmail plus-tag (e.g.
`psmalone13+billv2test@gmail.com`, a DIFFERENT thing from the
TEST<TAG> convention above -- this tag identifies WHICH NODE should
receive the mail, not whether it's a controlled test) and hands it off
as a plain local `sqlite3` INSERT directly into that generation's own
`queue.db`, matching this repo's own schema exactly -- no network
round-trip, no cross-repo import, just a same-machine file write.

The production-side half of this (`stub_handoff.py`, a registry file
mapping plus-tag -> target `queue.db` absolute path) lives in
**bayhouse**, not here, since it has to run inside whatever process is
already the real poller for that account -- there is one such module
per production node that ends up hosting a stub generation, written in
that node's own idiom (bayhouse's is plain Python hooked into
`email_topic_monitor.py`; Ted's own version, if/when Ted stands up a
"Ted v2" stub the same way, would hook into its `email_monitor.py`
instead). **This repo's role is just the receiving half**: an empty
queue.db is a perfectly valid target for a handoff INSERT regardless
of what's doing the inserting.

Verified by direct execution: a synthetic handoff-matching message
correctly landed in the stub's real `queue.db` with the right tag
extracted (using the same fixed prefix-detection logic above), a
non-matching message correctly fell through untouched, and the live
redeployed stub logged `ingest_mode='disabled'` / `ingested 0` while
still successfully delivering a pending reply.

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

Also built same day, in response to Ted's review (see PAUL-FACING
INGEST / CONTROLLED-TEST TAGGING above): `transports/
paul_email_transport.py`, `core/test_tag.py`, the `queue_db.messages.tag`
column threaded through `enqueue()`/`claim_next()`/`get()`/
`get_unreplied_done()`, and `coordinator.py`'s tag-aware logging +
reply-prefixing. Verified by direct execution: `test_tag.py`'s two
detection conventions (prefix and plus-address, including the
no-match and lowercase-doesn't-count cases), and the full tag
round-trip through `queue_db` (enqueue with tag -> claim_next returns
it -> mark_done -> get_unreplied_done -> mark_replied), plus a
full-repo import sanity check with the new modules included.

**NOT yet verified**: the full coordinator -> real `claude -p` spawn
path (needs a real spawn, not simulated, to confirm `build_prompt`/
`spawn_claude`/`mark_done` actually work end to end); the Gmail OAuth
flow (needs a real client_secret.json + a browser consent flow, one
per Gmail account); a real cross-machine MCP call over an actual
Tailscale link (this session only had one machine to test against,
via loopback -- the exact same code path, but not proof Tailscale
routing/firewalling cooperates); `core/outbound.py`'s MCP-then-email
fallback (needs two real nodes, one made deliberately unreachable);
`paul_email_transport.py` against a real inbox (needs real OAuth
credentials); the actual cross-system TEST-tag sanity check (one
`TESTXX` message, confirm exactly one of the two systems answers it).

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
