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

**SUPERSEDED for real production sharing, 2026-12-13 -- see GMAIL
LABEL HANDOFF below.** The above was built for a genuinely disposable
TEST stub ("bill-v2-test") and is still the right mechanism for that
exact case (a throwaway generation that may not even outlive the
session). It stopped being the right mechanism the moment "bill"
graduated to real production (2026-12-12, see this node's own
`projects/CLAUDE.md` project history) -- at that point `bayhouse`
and `bill` were two permanent, independently-evolving production
systems both wanting the SAME shared account, and a plus-tag address
+ a direct cross-repo sqlite INSERT is a worse fit for that than for
a stub: it requires bayhouse's own poller to know about every other
production node sharing its account by name, forever, and gives the
receiving node no independent way to poll/verify/retry on its own.

## GMAIL LABEL HANDOFF FOR REAL PRODUCTION SHARING (added 2026-12-13)

Paul's own direction, after confirming a real instance of the exact
bug LOCAL HANDOFF above was originally built to prevent: once `bill`
became production, its own `paul_email_ingest_mode` got left at
`"poll"` with a query narrowed only to `from:txt.voice.google.com` --
not disabled, not handed off -- so it was independently polling the
SAME shared `psmalone13@gmail.com` account `bayhouse`'s own
`text_monitor.py` already polls with the IDENTICAL query, a real
duplicate-processing risk for every incoming text. Separately
confirmed the same failure SHAPE exists for the Ted peer channel too:
`bayhouse`'s legacy `ted_protocol_monitor.py` and this repo's own
`transports/email_transport.py` both scan the inbox broadly for mail
from `tedassistent@gmail.com` with attachments, and (checked directly)
both hold the IDENTICAL Fernet key for that sender -- so a single
message from Ted can decrypt and get acted on by both sides
independently. The label mechanism below fixes the Paul-facing half;
the Ted-peer-channel half is a known, confirmed-real, NOT YET FIXED
finding -- flagged to Paul, not silently resolved, since deciding
which of the two Ted channels should be authoritative going forward is
his call, not a mechanical fix.

**The mechanism**: Paul manages a Gmail FILTER on `psmalone13@gmail.com`
himself (no code involved in this half) that applies a label -- by
convention `<node>inbox`, e.g. `billinbox` for this node -- to mail
meant for this node, and sets that filter to ALSO skip the inbox. That
second part is what actually closes the race: every one of bayhouse's
own pollers (`text_monitor.py`, `email_topic_monitor.py`,
`ted_protocol_monitor.py`) scopes its own query to `in:inbox` (directly
or as `list_new_messages()`'s own default) -- mail that's been
filtered OUT of the inbox is invisible to all three automatically, with
zero bayhouse-side code change needed.

This repo's side is the consuming half, in `transports/
paul_email_transport.py` and `transports/google_client.py`. **The
billinbox-specific version below was GENERALIZED the same day** --
Ted, merging these same commits onto `ted-v2`, independently built a
near-identical mechanism for his own "tedinbox" and asked (relayed by
Paul, since a per-message node turn has no write access to this repo
to apply its own change) that Bill's hardcoded version be replaced
with his config-driven pair, so both nodes share one mechanism rather
than two drifting copies:

- `node_config.json` gains `paul_email_source_label`/
  `paul_email_processed_label` (both optional, default None -- a
  dedicated single-purpose account like legacy Ted's own
  `tedassistent@gmail.com` leaves both unset and this whole mechanism
  disappears for it). Bill's own config sets ONLY
  `paul_email_processed_label="billinbox/done"` (add-only, the
  behavior this started with); Ted's sets BOTH (a real move,
  `tedinbox -> tedinbox/done`). `paul_email_ingest_query` is unrelated
  to these two fields and stays whatever search query matches the
  SOURCE label, e.g. `"label:billinbox -label:billinbox/done"`.
- `google_client.get_label_id(service, name) -> str | None` (renamed
  from the billinbox-era `_get_or_create_label_id` -- LOOKUP ONLY now,
  returns `None` for a name that isn't an existing label rather than
  creating one; every label this mechanism touches is expected to
  already exist, created by Paul ahead of time, same as the routing
  label itself) and `google_client.move_message_label(service,
  message_id, remove_label_id, add_label_id)` (renamed from
  `add_label` -- issues `removeLabelIds`/`addLabelIds` for whichever of
  the two ids is actually passed, `addLabelIds` alone if
  `remove_label_id` is `None`, a no-op API-call-free no-op if both
  are `None`).
- Both label ids are resolved ONCE at startup in `main()` via
  `get_label_id()` and threaded through as plain parameters --
  `ingest()`/`deliver_pending_replies()`/`poll_once()` all gained
  `source_label_id`/`processed_label_id` parameters, never re-looked-up
  per message. `paul_email_transport.py`'s new `_move_to_processed()`
  helper wraps `move_message_label()` with the "no-op if both ids are
  None" guard.
- **Real semantic fix, not just a rename**: applying the processed
  label moved OFF the main enqueue path entirely and onto
  `deliver_pending_replies()`, right after `send_reply()` actually
  succeeds -- Ted's framing: "processed" means ANSWERED, not just
  ingested. The three immediate, self-contained dispositions inside
  `ingest()` (self-sent skip, unauthorized-voice skip, legacy relay --
  nothing further happens in THIS transport for any of these) still
  mark processed right there, unchanged. This needed one new payload
  field, `message_id` (the Gmail id), carried from `ingest()` through
  `queue_db` into `deliver_pending_replies()`, since nothing downstream
  previously needed the original message id at all.

**Scope widened, re-auth required**: `messages.modify` needs the
`gmail.modify` scope, which neither the old `gmail.readonly` nor
`gmail.send` covers -- `google_client.py`'s `SCOPES` now requests
`gmail.modify` alone (a superset of both). An existing `.gmail_token.json`
does NOT pick up a widened scope on its own; any node using
`move_message_label()` needs its old token deleted and the interactive
browser auth flow re-run once via `scripts/authorize_once.py` (Paul's
hands, same as every other credential setup in this lineage) before
label calls will succeed. Until that's done, the call fails with an
insufficient-scope API error on every attempt -- caught by `main()`'s
own top-level `try/except`, so it doesn't crash the poll loop, but the
message DOES get correctly enqueued regardless and, since the
processed label never actually lands, keeps matching the same search
query and gets harmlessly re-enqueued each poll -- `queue_db.enqueue()`'s
own `external_id` dedup (see LOCAL HANDOFF above) absorbs the repeats
without creating duplicate rows. Self-healing once re-authorized, but
still worth doing promptly rather than relying on that fallback.

**Second real bug, found by Ted redeploying this exact widening onto
`ted-v2`**: `google_client.get_client()` was passing the module's
CURRENT `SCOPES` into `Credentials.from_authorized_user_file()` even
when loading an EXISTING token from disk. That argument is a HARD
OVERRIDE of what the loaded credentials ask Google for on their NEXT
refresh, not a hint -- so the moment `SCOPES` widened to `gmail.modify`,
the very next token refresh asked Google for a scope the existing
`refresh_token` was never actually granted, and crashed outright with
a hard `invalid_scope` `RefreshError` -- NOT the soft per-call 403 this
whole re-auth story above was designed around. Took down
`email_poll_loop` and `paul_email_transport` on Ted's first redeploy
after the widening landed; would have hit every other node the same
way the moment its own token's access_token next expired and needed a
refresh. Fixed by dropping the `SCOPES` argument when loading an
EXISTING token (`Credentials.from_authorized_user_file(str(token_path))`
with no second argument) -- it then falls back to whatever scope is
actually embedded in the token file itself, so a `SCOPES` widening only
ever takes effect through a genuine new consent flow
(`authorize_once.py`), never silently via a refresh.

## AAG (AI AIR GAP) -- CERTIFIED EXECUTION, AUTHORED/APPROVED VIA TEXT (added 2026-12-06)

A direct consequence of confirming `core/coordinator.py` runs every
spawned turn with `--permission-mode bypassPermissions` and no
`--allowedTools` restriction at all: full, unrestricted, unaudited
Read/Write/Bash access, every single turn, with zero gate between an
LLM deciding to do something and it actually happening. That's fine --
even necessary -- for open-ended conversational work, but it's the
wrong model for anything meant to run UNATTENDED and REPEATEDLY on a
schedule. AAG is bayhouse's own Pairing model (Description+Python,
frozen submission snapshot, deterministic safety check + semantic
evaluation, verification_status lifecycle, publish freezes an ACTIVE
snapshot that's the only thing ever fired) ported into `safehouse_v2`,
with one genuinely new piece: **the authoring and approval interface
is the conversational text channel itself, not a web UI.**

**Reused near-verbatim from bayhouse** (self-contained, no
bayhouse-specific dependencies, so ported rather than reinvented):
- `core/aag_analyzer.py` -- bayhouse's `snippets/analyzer.py`'s
  deterministic readability check (ast.parse validity, no
  exec/eval/compile/__import__/getattr/setattr, 300-char line cap, no
  non-conventional single-letter variables). Runs at draft time,
  BEFORE anything is stored -- a failing entry is rejected outright,
  same "reject the save, never silently store something that failed"
  convention.
- `core/aag_sandbox.py` -- bayhouse's `snippets/engine.py`'s restricted
  `__builtins__` + injected-context pattern. Context functions:
  `http_get(url)`, `get_state(key)`/`set_state(key, value)` (backed by
  `core/store.py`, scoped per entry name), `log(message)`,
  `notify(subject, body)` (real email via the node's own Gmail
  creds), `now_iso()`, `sleep(seconds)` (capped at 5s), plus
  pre-imported `json`/`re` modules (the restricted builtins block
  `__import__`, so these are handed in directly, never importable).
  Same NO TIMEOUT ENFORCEMENT caveat as bayhouse's own engine.py.
- `core/aag_cron.py` -- bayhouse's `rules/cron.py`, the hand-rolled
  5-field cron parser/matcher, verbatim. Chosen over a simple
  "every N hours" interval specifically because the pilot's own
  real-world precedent (Ted's legacy `cron_suv_watch.py`) fires at
  fixed wall-clock times ("9am and 6pm"), not an arbitrary interval
  from whenever it happened to be published.
- `core/aag_evaluator.py` -- bayhouse's `pairings/evaluation_spawner.py`'s
  evaluation prompt and verdict vocabulary (enabled/warn/disabled),
  invoked synchronously (not via a polling background thread) since
  the whole draft/evaluate cycle happens within one conversational
  turn rather than a web UI's Test-button click. Zero tool access,
  zero write access, same principle as bayhouse's own spawn. Uses
  `core/coordinator.py`'s safe stdin-temp-file subprocess pattern
  (same mojibake-fix `encoding="utf-8"`) rather than passing the
  prompt as a CLI argument, since an entry's description+code can be
  long enough to risk the same Windows argument-length failure
  bayhouse hit once.

**New: the text-authoring/approval loop.** `scripts/aag_cli.py` is the
ONLY way to mutate `aag.db` -- a spawned conversational turn (which
already has full Bash access) never writes to it directly, only
through this CLI:
- `draft <name> --description-file --code-file --created-by
  [--trigger-type cron --cron-expr ...]` -- runs the deterministic
  check, stores the draft, runs the real evaluation spawn, prints a
  human-readable summary meant to be relayed near-verbatim as the
  turn's own reply.
- `publish <name> --requested-by EMAIL` -- **the hard enforcement
  point**: checks `requested_by` against `node_config.json`'s
  `aag_authorized_approvers` list in CODE, not by trusting whatever
  the calling LLM turn decided. A prompt telling the model "only
  publish if the sender is approved" is not a security boundary on its
  own; this is. Also re-checks the `python_exec`/`cron` capabilities
  (see below) at publish time, not just draft time, since a capability
  could change in between.
- `run <name>` / `list` / `status <name>` -- manual firing and
  introspection, used for both testing and Paul asking "run the X job
  now" / "what's the status of X."
- `CLAUDE_node_template.md` gained a dedicated AAG section teaching a
  spawned turn exactly when/how to call each command, using the
  message's own sender (already in its prompt) as `--created-by`/
  `--requested-by` -- and explicitly: "you do not decide who is
  allowed to approve; the CLI does."
- `core/coordinator.py`'s `spawn_claude()` now passes
  `SAFEHOUSE_V2_ROOT` (this repo's own absolute path) into the spawned
  environment, so the prompt can reliably reference
  `$SAFEHOUSE_V2_ROOT/scripts/aag_cli.py` regardless of what each node
  names its sibling Projects directory.

**Tied into the existing capability model** (`core/capabilities.py`),
closing a real gap -- the 6 named capabilities existed since the first
build but nothing actually checked them. `aag_cli.py`'s `draft`/
`publish` both require `python_exec` (every AAG entry executes Python)
and, for a cron-triggered entry, `cron` too -- a node without these
granted in its own `node_config.json` cannot author or run scheduled
jobs at all, regardless of what any conversational turn attempts.

**`scripts/aag_scheduler.py`** -- a new standalone background process
(wired into `scripts/run_node.py`), mirrors `RulesScheduler`'s shape:
sweeps published, cron-triggered entries every
`aag_scheduler_poll_seconds` (default 30s), fires anything due via
`core/aag_runner.py`'s shared `run_entry()` (also used by the CLI's
manual `run` command, so there's no separate "preview" path that could
drift from what the scheduler actually executes), records a full
`aag_executions` audit row every firing regardless of outcome. **Pure
Python at firing time, no LLM call anywhere in this path** -- the AI
only ever reasons once, at draft/evaluation time.

**PILOT: verified end to end with REAL spawned `claude -p` turns, not
simulated.** Built per Paul's own direct ask ("do the full text
authoring loop end to end for pilot"), modeled on Ted's real
`cron_suv_watch.py` (a Craigslist search twice daily). Confirmed live:
1. A real spawned turn, given the message "add a job that checks
   https://example.com twice a day... and emails me if the word
   Example appears," correctly translated this into a `draft` call
   with a sensible name, the right `--created-by` (the message's own
   sender), and the right cron expression (`0 9,18 * * *`). The real
   evaluation spawn caught a genuine logic flaw -- example.com's
   static page text always contains "Example," so the job as
   literally requested would notify on every single run forever, not
   just on change -- verdict `warn`, and the turn proactively
   surfaced this back to Paul in its own words rather than silently
   publishing it.
2. A second real spawned turn, given an approving reply from an
   AUTHORIZED sender, correctly called `publish` and the entry's
   `verification_status` genuinely flipped to `published` --
   confirmed directly in `aag.db`, not just trusted from the reply
   text.
3. A third real spawned turn, given an approving reply from an
   UNAUTHORIZED sender for a different pending entry, correctly
   reported the rejection -- and `aag.db` confirms the entry's
   `verification_status` genuinely never changed. The LLM turn cannot
   bypass this gate even if it tried, because the check lives in
   `aag_cli.py`'s own code, not in anything the turn itself decides.
4. The scheduler was proven to actually fire (not just theoretically
   capable of it): a published entry with a cron expression matching
   the current minute fired on the next sweep, correctly skipped on
   immediate re-sweep (same-minute double-fire guard), and recorded a
   real `aag_executions` row.

**Real bug found and fixed along the way, 2026-12-06**: one evaluation
spawn's stored `message` field came back with literal trailing
`</message>\n</invoke>\n` text appended -- confirmed via raw stored
bytes, not a terminal-display artifact (the same false-positive class
chased once already with Ted's own mojibake report). Intermittent, not
reproduced on an identical follow-up call -- consistent with a
`--json-schema` structured-output serialization boundary leak rather
than a logic bug. Fixed defensively in `core/aag_evaluator.py`:
strips any trailing XML-tag-like fragment from every string field
before returning, regardless of exact root cause -- the same "never
trust raw LLM-adjacent CLI output unsanitized" lesson bayhouse already
learned once (a Pairing evaluation that trusted a literal `"test"`
placeholder and silently published non-functional code).

**NOT done in this pilot pass**: the actual Craigslist-scraping logic
itself (the pilot test used a safe, synthetic `example.com` check, not
a real Craigslist query -- deliberately, to avoid any real-world side
effect like emailing Paul fake listings during automated testing);
migrating Ted's real `cron_suv_watch.py` logic into a real AAG entry
is a follow-up, not part of what this pass built. Also not done: a
web/dashboard view of `aag.db` (the only way to inspect an entry today
is `aag_cli.py status`/`list`, via text/SSH) -- a natural fit for the
still-unbuilt admin webapp discussed separately.

### Iteration 4 (2026-12-06): fixes from Ted's own real pilot review on ted-v2

Ted independently pulled, configured, and ran a full real pilot cycle
on ted-v2 (not just reviewed the diff) -- reconfirmed everything in the
PILOT section above, then found two real bugs plus one missing feature,
all fixed here:

1. **Evaluation timeout too tight, and not caught cleanly.** Ted
   measured real `claude -p` round trips on ted-v2 at 90-115s for a
   trivial, tool-free evaluation prompt (32-52s of that pure CLI/
   account startup overhead, nothing AAG-specific) -- almost no margin
   under the old hardcoded 120s. Worse, `subprocess.TimeoutExpired` is
   not a `RuntimeError`, so it propagated straight past `aag_cli.py`'s
   `except RuntimeError` and crashed the CLI with a raw traceback
   instead of its own intended "draft saved, evaluation failed, re-run
   to retry" message -- reproduced live, twice, on ted-v2's very first
   real draft (a retry of the same draft succeeded both times).
   `EVALUATION_TIMEOUT_SECONDS` raised to 240 and made configurable via
   `SAFEHOUSE_AAG_EVALUATION_TIMEOUT_SECONDS` (matching
   `coordinator.py`'s own `SPAWN_TIMEOUT_SECONDS` pattern);
   `TimeoutExpired` now caught and re-raised as `RuntimeError` with a
   clear message. Verified with a real forced-timeout call (env var set
   to 0.5s) through the actual `draft` CLI path -- confirmed the
   friendly message prints, no traceback.
2. **A second, different stdout-corruption bug the earlier
   `_strip_artifact()` fix doesn't cover.** On 2 of several evaluation
   spawns, `claude -p`'s stdout held the complete, valid JSON result
   followed by an unrelated trailing line appended AFTER the JSON
   closes (observed: `"Client.listTools() called but server does not
   advertise tools capability - returning empty list"` -- looks like
   an MCP connector logging a diagnostic to stdout instead of stderr).
   This corrupts the raw stream BEFORE parsing starts, so
   `_strip_artifact()` (which only cleans fields inside an
   already-parsed object) never gets a chance to run; a plain
   `json.loads()` fails outright with "Extra data." Fixed with a new
   `_parse_json_object()` helper (`json.JSONDecoder().raw_decode()`,
   extracts just the first complete object, logs a warning if anything
   trailed it) applied to BOTH of `aag_evaluator.py`'s parse sites, AND
   ported into `core/coordinator.py`'s own `spawn_claude()` parsing --
   Ted explicitly flagged that coordinator.py does the identical
   `json.loads(proc.stdout)` pattern on the same kind of CLI output and
   "should probably eventually get" the same treatment. Verified
   against the exact reported failure shape (a JSON object followed by
   that literal trailing line) -- correctly extracts the object,
   ignores the rest.
3. **No way to stop or remove a published entry.** Ted had to hand-
   delete its own test entries via raw sqlite to clean up, since a
   published cron entry otherwise fires forever with no CLI path to
   turn it off. Added `aag_cli.py unpublish <name> --requested-by` (same
   hard approval gate as publish -- stopping someone else's monitoring
   job is just as sensitive as starting one; sets a new `retired`
   status, kept deliberately distinct from `disabled` since one means
   "failed evaluation" and the other means "a human chose to turn this
   off") and `delete <name> --requested-by` (full, non-reversible
   removal, same gate, works on an entry in any status). A real,
   related bug caught applying this: `aag_db.get_active()` only ever
   checked for a non-empty `active_python`, never `verification_status`
   itself -- meaning a retired entry's own snapshot would have stayed
   silently runnable via manual `run`, even though "turn it off" should
   mean fully off. Fixed to require `verification_status == 'published'`
   too. `publish()`'s own status gate extended to also accept
   `retired`, so re-activating is a cheap direct re-publish (the
   evaluated submission snapshot is untouched by retiring), no
   re-drafting or re-evaluation needed. Verified the complete lifecycle
   live: publish -> unauthorized unpublish attempt (rejected) ->
   authorized unpublish -> manual run correctly blocked while retired
   -> republish with no re-evaluation -> manual run working again ->
   delete -> confirmed genuinely gone.

### Iteration 5 (2026-12-06): real pilot AAG entry -- Craigslist SUV watch

Ported Ted's own legacy `cron_suv_watch.py` (a real, working production
job) into a genuine certified AAG entry, not another synthetic test.
Two real, non-obvious findings along the way, both fixed in the shared
runtime rather than worked around in just this one entry:

- **Craigslist's search-results page is JavaScript-rendered** --
  confirmed by fetching the real live page directly: the visible
  listing grid (`cl-static-search-result`) is empty in a plain HTTP
  response, rendered client-side. The only extractable data via
  `http_get` is the page's own `<script type="application/ld+json"
  id="ld_searchpage_results">` SEO block -- title/price/location only,
  no listing URL, no mileage/title-status (those live on each
  listing's own page, reached via a URL this block doesn't provide).
  This is a real, structural limitation of AAG's sandbox (plain
  `urllib`, no browser) versus legacy Ted's own approach (a live Claude
  turn with WebFetch) -- not a bug, but an honest scope difference,
  stated explicitly in both the entry's description and its own email
  output rather than silently degraded.
- **The scheduler has no timezone concept -- a real, generalizable
  gap.** `scripts/aag_scheduler.py` matches cron fields against plain
  UTC; a fixed UTC expression for "9am/6pm Eastern" would silently
  drift an hour every DST transition, the exact problem Ted's legacy
  job explicitly engineered around (hourly cron + its own real
  America/New_York wall-clock check in Python). Fixed the same way,
  generalized as a new sandbox primitive: `core/aag_sandbox.py` gained
  `now_hour_in_timezone(tz_name)` (real `zoneinfo`, host-side only --
  the restricted sandbox still can't import anything itself); the
  entry fires on a trigger of `0 * * * *` (hourly) and gates its own
  logic on the real Eastern hour. **Real, Windows-specific bug found
  applying this**: `zoneinfo.ZoneInfo()` failed outright on this
  machine with `ZoneInfoNotFoundError` -- Windows Python has no
  OS-level IANA tz database the way Linux does. Fixed by adding
  `tzdata` to `requirements.txt` (a harmless no-op on Linux, which
  already has it).
- **A related design gap, found wanting to actually test this on
  demand**: the Eastern-hour gate lives in the entry's OWN code, so a
  manual `run` would ALSO silently no-op outside 9am/6pm -- no way to
  test it right now without literally waiting for the clock. Fixed by
  exposing `trigger_type` itself as a new sandbox context value, so an
  entry's own code can choose to skip a schedule-gate specifically for
  `trigger_type == "manual"` without weakening it for genuine scheduled
  firings. `core/aag_runner.run_entry()`'s existing `trigger_type`
  parameter now flows through to `aag_sandbox.run()` to make this
  possible.

Dedup uses `get_state`/`set_state` (a bounded, 500-entry list of
`title|price|location` keys) rather than legacy Ted's markdown-file
record, since AAG entries have no project-file concept of their own --
a deliberate adaptation, not a literal port.

Verified against REAL live Craigslist data, not synthetic: the real
`ld+json` parsing, filtering (year<=2012/miles<110k already applied via
the search URL's own params, price<$10k as the notify gate), and dedup
logic all confirmed against the actual DC (46 listings) and Annapolis
(2 listings) regions -- a first manual run found 32 genuine
under-$10,000 matches and correctly called `notify()`; an immediate
second run found 0 new matches, confirming dedup works. Full draft ->
evaluate (real verdict: `enabled`) -> publish -> manual run -> delete
cycle run through the actual `aag_cli.py`, not simulated.

**Deployment**: built and verified on Bill's own dev copy, then handed
to Ted to draft/evaluate/publish for real on ted-v2 and deliver an
actual test email to Paul -- this entry was deliberately NOT kept
published on Bill's own side, since Ted's account is the one with a
real inbox Paul is watching for this specific test.

## WEBAPP FOR LOGS/PAIRS/AAG -- SCOPED, NOT YET BUILT (2026-12-06)

Still zero code -- confirmed by direct repo search, nothing has started.
Scoping it out, deferred until after the AAG pilot proved solid (now
done). Shape agreed earlier in the original architecture-merge
discussion, restated here as the actual plan:

- **One shared shell in `core`**, node-agnostic: logs (from `logs.db`,
  via a small query helper mirroring bayhouse's own `logs_query.py`),
  AAG entries/executions (from `aag.db` -- `list_entries`/`get`/
  `get_executions` already exist as the data layer, just need routes +
  HTML on top), queue history (`queue.db`), and basic process/health
  info. Every node gets this for free, zero node-specific code needed.
- **Node-specific views are driver plugins mounted on top** -- Bill's
  own eventual Devices/Pairings UI, Ted's travel webapp -- each its own
  package in that NODE's Projects repo (not shared `safehouse_v2`),
  mounting its own routes onto the same shared process/port. Mirrors
  bayhouse's own `bird_dashboard_server.py` convention exactly: one
  process, every package (`automations/`, `people/`, `rules/`,
  `pairings/`) mounts its own routes independently.
- **Framework choice, not yet decided**: bayhouse's own dashboard is
  plain Flask-equivalent (a bare HTTP server + hand-rolled routes, no
  ORM/templating framework) -- likely the right default here too,
  consistent with this whole project's "plain Python over managed
  platforms" philosophy, but worth a deliberate pick rather than
  defaulting silently once this actually gets built.
- **Auth/access**: every node already runs reachable only over
  Tailscale (the MCP server's own firewall scoping) -- the dashboard
  could ride the same assumption (no separate login layer needed,
  unlike bayhouse's own session-cookie gate) since reaching it at all
  already implies being on the tailnet. Worth confirming with Paul
  before building, not assumed.
- **Not scoped yet, deliberately**: exact route list, HTML/CSS
  approach, whether this replaces `aag_cli.py status`/`list` or lives
  alongside it (text interface stays regardless, for the text-authoring
  loop itself -- this is a VIEWING convenience, not a new authoring
  path).

## WEBAPP: shared shell BUILT (2026-12-07), `core/webapp.py`

The shared-shell half of the plan above is done -- `core/webapp.py`,
node-agnostic, lives in this repo (not any node's Projects repo) so
every clone gets it for free, same as every other `core/` module.
Deliberately scoped to Ted v2 first and built so it changes nothing on
Bill's side: it reads only this node's own local `aag.db`/`queue.db`/
`logs.db`, never touches bayhouse's `bird_dashboard_server.py` or any
bayhouse file. Lives in the git-tracked, GitHub-backed `safehouse_v2`
repo (`pmalone13/safehouse_v2`) specifically so it survives on the one
"private repo" every node already treats as its backup, per Paul's own
framing -- not a local-only or untracked file anywhere.

- **Framework decided**: plain stdlib `http.server`
  (`ThreadingHTTPServer` + `BaseHTTPRequestHandler`), no dependency
  added -- matches bayhouse's own `bird_dashboard_server.py` precedent
  and this project's "plain Python over managed platforms" philosophy.
- **Auth decided**: tailnet-only, no login layer. Bound to
  `config.tailscale_ip:config.webapp_port` (new config key, default
  8766, same binding convention as `transports/mcp_server.py`'s
  `mcp_port`) -- there is no people.db-equivalent credential store
  anywhere in safehouse_v2 to check against, so reusing bayhouse's
  session-cookie gate was never actually on the table once this was
  scoped to Ted v2 specifically rather than Bill's own existing
  dashboard.
- **Routes, all read-only**: `GET /` (one HTML page, vanilla JS tab
  switcher, no framework/build step) plus `GET /api/status` (node name,
  capabilities, per-process liveness via `run_node.pids.json` +
  `os.kill(pid, 0)` -- best-effort on Windows, reliable on Linux/ted-v2,
  falls back to `"unknown"` rather than crashing the whole view on one
  flaky check), `GET /api/aag` / `GET /api/aag/<name>` (entries +
  executions, via the existing `aag_db.list_entries`/`get`/
  `get_executions`), `GET /api/queue` (new `queue_db.list_recent()`
  helper, added for this -- the only new data-layer function this
  needed), `GET /api/logs` (direct read of `logs.db`, filterable by
  `logger_name`/`level`/`since`/`limit`, mirroring bayhouse's own
  `logs_query.py` shape).
- **Wired into `scripts/run_node.py`** as a 7th labeled subprocess
  (`webapp`, `-m core.webapp`) -- starts/stops with every other
  per-node process, same convention as the other six.
- **Verified live against the real `bill-v2-test` node**, not just
  read-through: started standalone, confirmed all four API routes plus
  the HTML shell returned real data (an empty AAG list, genuine queue
  history including several real historical TEST-tagged exchanges, real
  log rows, live per-process status), confirmed the 404 path on an
  unknown AAG entry name, then stopped and confirmed the port was
  clear. Same exercise still needs to happen against ted-v2 itself once
  this commit is pulled there.
- **Not done**: Bill's own eventual driver-plugin view (Devices/
  Pairings/Rules/Events/People/Health/Conversations, minus birds) --
  deliberately deferred and decoupled from this build per Paul's own
  call ("decide this for Ted v2 without altering Bill's current
  webapp"); that would be a separate package in Bill's own Projects
  repo mounted onto this same shared shell, not a change to this file.
  Also not done: any presence-gated query capability for a peer (e.g.
  Ted) to ask Bill questions about Bill's own real project/system
  data -- a separate, still-open design thread, not part of this build.

## WEBAPP: paging/search, viewport, telemetry ingest (2026-12-07)

Three follow-ups built on top of the initial deploy Ted already
pulled/verified on ted-v2. The first two (paging/search, viewport)
were pushed and a pull/verify request sent to Ted the same session --
not yet confirmed back as of this entry. Telemetry ingest (below) was
added after that, on top of the same local working copy, before
waiting on that confirmation -- all verified locally against
bill-v2-test regardless, same as every prior commit in this thread:

- **Paging + search, the two "long list" views.** Paul tried the
  shared shell live and needed more than a flat recent-N once there
  was real history -- `queue_db.list_recent(limit, offset, search)` +
  new `count_recent(search)`, and the equivalent `offset`/`q`/count
  shape in `_query_logs()`/`_count_logs()`. `/api/queue` and
  `/api/logs` now return `{items, total, limit, offset}` instead of a
  bare list -- a breaking response-shape change, flagged to Ted as
  such. HTML gained a search box + prev/next per section, debounced,
  with prev/next disabled state driven off the real `total` the API
  returns (never guessed client-side). AAG stayed unpaged -- not a
  "long list" in practice at pilot scale.
- **Viewport meta tag** added per the earlier Android-feasibility
  fork's finding -- without it a phone WebView renders this page
  desktop-width. Trivial, done while already in the file.
- **Telemetry ingest -- new `POST /api/telemetry/<source_type>`.**
  The third of the phone app's three planned modes (chat via MCP,
  webapp-view via WebView, telemetry) is a data PUSH to a server on a
  node (e.g. Ted'), one call per entry (a location fix, a transcribed
  utterance), body `{"text": "..."}`. Deliberately reuses the existing
  per-node logging pipeline rather than inventing a second storage
  mechanism: each source type gets its own `telemetry.<source_type>`
  logger (`core.logging_setup.get_logger`), landing in this node's own
  `logs.db` exactly like any other process's log output -- so `GET
  /api/logs?logger_name=telemetry.location` (with the paging/search
  just built) IS the reader, no new viewer needed. Added a
  `logger_name` filter box to the Logs tab's UI for this, alongside
  the existing text search. `source_type` is regex-validated
  (`[a-zA-Z0-9_-]{1,64}`) before touching a logger name; a non-string
  or empty `text` field is rejected with a 400, same as a malformed
  `source_type`. This resolves the "safeutil ownership" question from
  a different angle than expected -- it's not about which node's email
  pipeline processes a status email, it's a direct push bypassing
  email entirely once the phone app exists.
- **Verified live against bill-v2-test** (with `logging_server.py`
  also running, since telemetry entries ship over the same
  SocketHandler path every process here already uses and are silently
  dropped if nothing's listening): successful pushes to
  `telemetry.location` and `telemetry.words` each landed as their own
  distinct, independently-filterable log; a path outside
  `/api/telemetry/` still 404s; a bad `source_type` and a missing/
  non-string `text` field both 400 instead of writing garbage into a
  logger name or crashing. Not yet pushed from a real phone -- that's
  the Android app itself, still unbuilt; this is the receiving half
  only.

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

## STAY-ALIVE COORDINATOR, LEGACY-PROJECT MIGRATION TOOL, TWILIO SEND (2026-12-07)

Three pieces, built toward the goal of ted-v2 eventually becoming
Paul's PRIMARY text/email/Tailscale interface (with legacy Ted kept
reachable via a tag, not retired outright) -- this is groundwork for
that, not the cutover itself.

**1. Stay-alive, multi-message coordinator -- the base is now proven,
so the deliberate simplification from the first build is gone.**
`core/coordinator.py` previously spawned exactly one fresh `claude -p`
turn per message, on purpose, "until the base (queue + MCP + email) is
proven" -- it now is (multiple real iterations, the AAG pilot, a real
production AAG entry). Ported Ted's OWN actual production design
(`/home/ubuntu/safehouse/coordinator.py`, redesigned there 2026-10-30),
not bayhouse's own adaptation of it:
- `SPAWN_TIMEOUT_SECONDS` default raised 280 -> 90000 (~25h) -- now a
  true "something is stuck" tripwire, not a per-message ceiling, since
  a turn is expected to legitimately run for hours.
- New `IDLE_WINDOW_SECONDS` (1h default) / `FORCED_RESTART_SECONDS` (4h
  default) constants -- NOT branched on by this file directly, only
  inherited into the spawned subprocess's environment
  (`SAFEHOUSE_IDLE_WINDOW_SECONDS`/`SAFEHOUSE_FORCED_RESTART_SECONDS`),
  same "the turn reads these back, prose in CLAUDE.md can't drift out
  of sync with reality" reasoning Ted's own file already uses.
- New `SAFEHOUSE_SESSION_STARTED_AT` (a real ISO timestamp, set ONCE at
  spawn time) -- a genuine improvement over Ted's own "the turn tracks
  elapsed time itself" approach, matching bayhouse's own
  `conversation_coordinator.py`'s identical improvement for the exact
  same reason (an environment value can't drift the way a model
  noting-and-recalling a timestamp across many messages might).
- `spawn_claude()` still never passes `--resume` -- matches Ted's own
  post-2026-10-30 design exactly: continuity within a busy stretch
  comes entirely from ONE process staying alive and self-claiming, not
  from resuming a session_id across separate spawns.
- **New `scripts/queue_cli.py`** -- the mechanism that actually lets a
  long-lived turn self-claim, mirroring `aag_cli.py`'s "the CLI is the
  only sanctioned mutation path" precedent, applied to `queue.db`
  instead of `aag.db`: `has_pending`, `claim_next --claimed-by NAME`,
  `mark_done <id> --reply-file PATH` (reply via file, never a raw CLI
  arg, same reasoning as `aag_cli.py draft`'s `--description-file`/
  `--code-file`), `mark_failed <id> [--reason TEXT]`.
- **New CLAUDE_node_template.md section, STAY-ALIVE PROTOCOL** -- the
  actual behavior contract (when to keep watching vs. stop, how to
  self-claim via `queue_cli.py`, one single blocking wait rather than a
  tool-call loop) lives there, NOT hardcoded in `coordinator.py`'s own
  prompt string -- this matches Ted's OWN stated design philosophy
  ("what each Claude turn actually does... is NOT this file's concern
  -- that behavior contract lives in the repo's own CLAUDE.md"), a
  deliberate difference from bayhouse's `conversation_coordinator.py`,
  which embeds the protocol in Python specifically because bayhouse's
  own root CLAUDE.md is far too large to inject every cycle -- that
  constraint doesn't apply here, so the more legacy-faithful shape was
  used instead.
- **Verified against bill-v2-test**: all four `queue_cli.py` commands
  exercised against the real queue.db (enqueue -> has_pending flips
  true -> claim_next returns the real row -> mark_done with a real
  reply file persists correctly -> a second message -> mark_failed
  with a reason persists correctly). Not yet verified with an actual
  long-lived spawned turn exercising the full self-claim loop live --
  that needs a real multi-message burst to observe, not something this
  session manufactured.

**2. `scripts/migrate_legacy_projects.py` -- ships as code, run by
whoever owns both directories, never by this session.** This machine
has no access to Ted's actual project-memory content to port --
gitignored on the legacy side, the real durable copy is Google Drive,
and that repo's own CLAUDE.md notes some of it has held genuinely
sensitive personal detail in the past (a VIN was cited as the example
of why `projects/` got fully gitignored 2026-09-23). Scope deliberately
narrow: copies `<source>/<name>/CLAUDE.md` -> `<dest>/<name>/CLAUDE.md`
per topic, `--dry-run` to preview, skips an existing destination file
unless `--force`, never touches/deletes the source. Does NOT port the
legacy queue/message database -- different schema, and that data is
operational scaffolding whose real value is already captured in these
same CLAUDE.md files. Verified against a synthetic fixture (never real
data): dry-run reporting, default skip-existing, correct copy of a new
topic, correct skip of a topic with no CLAUDE.md, and `--force`
overwrite all behaved exactly as intended.

**3. Twilio SEND -- `transports/twilio_client.py`, outbound only.**
Ported near-verbatim from Ted's own `twilio_client.py` (plain
urllib, one Basic-Auth POST to the Messages API, no SDK). New
`core/config.py` fields `twilio_keys_path`/`twilio_config_path`
default to `$HOME/.keys/twilioKeys`/`twilioConfig` -- Ted's own
existing convention preserved exactly (NOT resolved relative to this
repo, unlike the Gmail credential paths, since that's a deliberate,
already-reviewed security posture for this specific credential, not an
inconsistency to fix) -- an explicit `node_config.json` override still
works. **Verified two ways without any real Twilio account**: (a)
fails closed with a clear `TwilioError` when the credential files
don't exist, confirmed against real missing paths; (b) the actual
request-building logic (Basic-Auth header, form-encoded `To`/`From`/
`Body`) verified correct by pointing a monkeypatched `API_BASE` at a
throwaway local stand-in HTTP server and inspecting exactly what it
received -- right URL path, right decoded API key:secret pair, right
URL-encoded body. **Not verified against the real Twilio API** -- no
credentials exist on this machine to do that with.

**Deliberately NOT built: the Twilio INBOUND webhook.** This is the
one piece of this whole architecture that would need to accept traffic
from OUTSIDE the tailnet -- Ted's own legacy `twilio_webhook.py` is
registered against `https://idealfed.com/twilio/inbound-sms`, riding
public-domain+TLS+reverse-proxy infrastructure specific to that one AWS
box. Porting it blind here would mean guessing at a real security-model
decision (reuse that existing public endpoint, pointed at a new local
port, vs. something else entirely) rather than Paul making it
explicitly -- this is the first genuinely public-facing surface
anywhere in safehouse_v2, a deliberate pause point, not an oversight.
**"Ted' as primary for text" is still blocked on this one decision**,
nothing else.

## EMAIL ROUTING SWITCH: Ted' <-> legacy Ted, CORRECTING THE EARLIER DIRECTION (2026-12-07)

**A real correction, caught by Paul directly, not found internally.**
Right after Ted's message describing the email-routing-switch ask, a
spec was sent back assuming legacy Ted stays the sole Gmail poller and
hands mail DOWN to Ted' (the same shape the existing TEST-tag
stub_handoff mechanism already uses). Paul then asked directly whether
that's actually what he'd asked for -- it wasn't. The real direction is
the OPPOSITE: **Ted' becomes the sole poller/front door**, and relays
ONE message at a time UP to legacy Ted on a LEGACY tag (or everything,
in the rollback mode). That earlier spec was sent to Ted but is now
superseded by what's actually built below -- flagged to Ted as a
correction, not silently dropped.

**Built, this time as real code (not just a spec), since the direction
flip puts the new logic entirely on THIS side:**

- **`core/legacy_tag.py`** -- LEGACY-tag detection, same two-convention
  shape as `core/test_tag.py` (body-prefix, Gmail plus-address) but
  deliberately a SEPARATE module, not folded into TEST<TAG>'s grammar.
  Reason: a TEST<TAG> match gets an automatic `[TEST:tag] ` reply
  prefix (`core/coordinator.py`'s `process_one()`) -- correct for a
  controlled test, wrong for LEGACY, since a LEGACY-tagged message is a
  real message Paul wants answered by the legacy transactor, not
  something that should look like a test artifact in his real history.
- **`core/legacy_relay.py`** -- the reverse of bayhouse's own
  `stub_handoff.py` (which hands production mail DOWN into a stub's
  queue; this hands Ted''s mail UP into legacy's queue). Two pieces:
  `email_routing_mode(path)` reads a plain local file FRESH on every
  single call, never cached -- the whole point being Paul can flip it
  via one SSH'd `echo`, no restart, no deploy, mid-conversation if
  needed. **Fails closed to `legacy_only`** on anything other than
  exactly `new_primary` or `legacy_only` in that file (missing,
  unreadable, empty, garbage -- all fail closed) -- a deployment glitch
  must never silently leave live traffic routing to the newer, less-
  proven path. `relay_to_legacy(path, source, subject, body_text)` is a
  raw sqlite INSERT matching legacy Ted's OWN `queue_db.py` schema
  exactly (`channel, source, body, received_at` -- confirmed by direct
  inspection of that file, not guessed), deliberately not importing
  legacy's module (separate repo/venv on the same box). A relayed row
  lands in legacy's queue.db as `status='unclaimed'` and is picked up
  by legacy's OWN already-running `coordinator.py` completely
  unmodified -- legacy needs ZERO new code to receive this, only to
  stop its own Gmail polling (an operational action -- stop the
  `safehouse-email-monitor.service` systemd unit -- not a code change).
- **`transports/paul_email_transport.py`'s `ingest()`** -- new routing
  check runs BEFORE the existing TEST<TAG> handling (a separate,
  independent decision): if this node has `legacy_queue_db_path`
  configured at all, and either the routing mode is `legacy_only` or
  this specific message is LEGACY-tagged, relay and skip -- the
  message never touches this node's own queue_db. Otherwise, completely
  unchanged existing behavior (TEST<TAG> handling, local enqueue).
  `legacy_only` mode bypasses EVERY other tag check, including
  TEST<TAG> -- deliberate, simple, predictable during an actual
  "something's wrong" rollback rather than something a test tag could
  interfere with.
- New `core/config.py` fields: `legacy_queue_db_path` (absolute path to
  legacy's queue.db, NOT resolved relative to this repo since it's a
  different repo entirely -- `None` means this feature is off,
  unconditionally, regardless of mode file contents) and
  `email_routing_mode_path` (defaults to `.email_routing_mode` at this
  repo's own root, gitignored by the existing default-deny rule, no
  new unignore needed).

**Known, accepted gap, flagged not silently handled**: legacy Ted's
own `email_monitor.py` transcribes audio attachments
(`voice_transcribe.py`) before enqueueing; `legacy_relay.py` does not --
Ted' has no equivalent transcription step. A relayed message with a
voice attachment arrives at legacy Ted as text-only, missing the voice
content. Not built here; revisit if it actually comes up.

**Verified, all without a real Gmail inbox or legacy's actual queue.db**:
`legacy_tag.detect()` against all four cases (prefix match
case-insensitive, plus-address match, no match, and confirmed NO
collision with a real `TESTABC`-style body); `email_routing_mode()`
fails closed on a missing file, on garbage content, and correctly
returns each real value, including with a trailing newline;
`relay_to_legacy()` writes rows matching legacy's exact schema,
confirmed by direct inspection of the resulting sqlite file.
**Full `ingest()` branching verified end-to-end** with Gmail mocked
out entirely (synthetic message details fed directly in): a mixed
batch correctly split a LEGACY-tagged message into a synthetic legacy
queue.db (prefix correctly stripped from the relayed body) while a
normal message landed in this node's own queue.db unchanged; a second
run in `legacy_only` mode routed every message to legacy regardless of
tag, including one with a `TESTABC`-looking body (confirming the
"ignores tags entirely" rollback behavior). Real test rows accidentally
written into `bill-v2-test`'s actual `queue.db` during this verification
were found and deleted afterward -- not left sitting as clutter.

**Not yet verified**: against a real Gmail inbox, or against legacy
Ted's actual live `queue.db`/`coordinator.py` -- that needs Ted pulling
this commit, configuring `legacy_queue_db_path` to his real queue.db's
absolute path, stopping his own email-monitor service, and creating
`.email_routing_mode` with `new_primary` to actually begin the trial.
None of that is this session's to do.

## TWILIO INBOUND WEBHOOK -- the deferred decision, made (2026-12-11)

The pause point flagged in the TWILIO SEND section above ("Ted' as
primary for text is still blocked on this one decision") is resolved.
Live session, Paul directing, right after confirming Ted' had become
primary for email: Paul asked directly whether Ted' is now also
primary for text with legacy reachable for testing -- the honest
answer at that moment was no (legacy's own public-facing webhook
infra, and legacy's coordinator, had both been deliberately stopped a
few turns earlier for an unrelated "idle machine" stabilization step).
Paul then made the exact security-model call this file asked for and
told Ted to build it: **reuse the existing public domain+TLS+reverse-
proxy (idealfed.com) legacy's own webhook already rides, pointed at
this node's own new local port instead of legacy's.**

**Built, mirroring `transports/paul_email_transport.py`'s shape and
`core/webapp.py`'s "plain stdlib http.server, no framework"
convention (Flask was never ported in, matching how the email side
already avoided adding a dependency just for this):**

- **`core/config.py`** -- three new `NodeConfig` fields, all optional
  and OFF by default (same "feature absent until configured" posture
  as `legacy_queue_db_path`): `twilio_webhook_port`, `twilio_webhook_url`
  (the exact public URL registered with Twilio -- used for signature
  verification, never derived from request/proxy headers),
  `twilio_allowed_sender_digits` (Paul's own number, digits only -- no
  default, an unconfigured node must never guess whose texts to
  trust). Plus `twilio_auth_token_path` (defaults to
  `$HOME/.keys/twilioAuthToken`, same convention as the existing
  `twilio_keys_path`/`twilio_config_path` -- a DIFFERENT credential
  from the API Key/Secret pair those use, the classic Account Auth
  Token needed only to verify an inbound webhook's signature).
- **`transports/twilio_webhook.py`** (new) -- the inbound half. Plain
  `http.server`, bound to `127.0.0.1` only (reached via the reverse
  proxy, same binding convention as legacy's own gunicorn webhook).
  Security model ported near-verbatim from legacy's `twilio_webhook.py`:
  HMAC-SHA1 signature validation against the Account Auth Token
  (fails closed on a missing token file or a mismatch -- 403), then a
  digits-only sender allowlist (anything else acknowledged with empty
  TwiML, never enqueued). TEST-tag and LEGACY-tag/routing-mode handling
  exactly mirror `paul_email_transport.py`'s own `ingest()` -- a
  TEST-tagged text is answered HERE (not diverted, so legacy and Ted'
  never double-answer the same tagged message), a LEGACY-tagged text
  (or anything while routing mode reads `legacy_only`) relays into
  legacy's own `queue.db` via `core/legacy_relay.py`'s
  `relay_to_legacy()`, generalized in this same pass to take a
  `channel` argument (was hardcoded to `"email"`) so it can relay
  with `channel="text"` too. No self-send guard needed, unlike the
  email side -- structurally can't loop, since Twilio only ever calls
  this webhook for genuine inbound SMS, never for this node's own
  outbound sends.
- **`scripts/twilio_poll_loop.py`** (new) -- reply delivery only, a
  separate process from the webhook (same "a slow/stuck handler
  shouldn't block the other direction" reasoning as every other
  split-ingest/deliver pair in this repo). Polls `queue_db.
  get_unreplied_done("text")` every 15s, sends via the already-existing
  `transports/twilio_client.send_sms()`, marks replied on success,
  leaves it pending (retries next cycle) on a `TwilioError`.
- **`scripts/run_node.py`** -- both wired into `start_all()` as two
  more unconditional subprocesses (same "every node gets the same
  process set, individual features no-op if unconfigured" convention
  as every other optional feature here); a node with the three new
  config fields unset just logs once and exits cleanly, same as
  `paul_email_transport.py` does today when Gmail credentials aren't
  configured.
- **`node_config.example.json`** -- documents the three new fields
  with Ted's own real values as the example (port 8767, the real
  `idealfed.com` URL legacy already uses, Paul's real digits) so the
  schema is self-explanatory for the next node that enables this.

**Known, accepted gap, scoped out of this pass deliberately**:
legacy's webhook also downloads and transcribes audio MMS attachments
(`voice_transcribe.py`, faster-whisper) before enqueueing -- NOT ported
here, to avoid adding a real new CPU-only ML dependency unreviewed in
a live-session fix. A voice message or any other MMS media arriving
at this new webhook today is acknowledged and silently not enqueued
(text-only, same scope legacy already applied to non-audio MMS).
Revisit if this actually comes up in practice -- same posture as the
already-accepted email-relay voice gap above.

**Verified live, locally, without touching nginx or going publicly
live**: redeployed ted-v2 with both new processes -- `twilio_webhook`
bound and listening on `127.0.0.1:8767`, `twilio_poll_loop` started
and logged its own "not configured" exit path correctly during an
earlier dry run before `node_config.json` had the three new keys
filled in. Then, with real values filled in, sent a REAL
correctly-HMAC-signed simulated Twilio POST (same signature algorithm,
built independently in the test, not reusing any webhook code) against
the live local port: returned `200` + the exact empty-TwiML body,
enqueued on channel `'text'` with the right payload shape
(`{"text": ..., "files": []}`) and `external_id` set to the simulated
`MessageSid`. **This test message was NOT TEST-tagged (an oversight in
the test itself, not the code) -- it was picked up by the real
coordinator like any other production message, answered by a real
spawned `claude -p` turn, and delivered as a genuine SMS to Paul's
actual phone by `twilio_poll_loop`, all within about 30 seconds.**
Confirms the full pipeline works end to end for real -- webhook ->
queue -> coordinator -> spawn -> reply -> SMS delivery -- but also
confirms this webhook has no "this is obviously a test" safety net of
its own; relying entirely on whoever sends a real inbound SMS to use
the `TEST<TAG>` convention if a visibly-marked test reply is wanted.

**NOT done, explicitly left as a separate decision for Paul**:
1. **The nginx route itself is not yet repointed.** `/twilio/
   inbound-sms`'s `proxy_pass` on this box currently still targets
   `127.0.0.1:8092` (legacy's webhook) -- this node's new `:8767` is
   proven working locally but is not yet what real Twilio traffic from
   the internet would reach. Repointing it is a one-line
   `proxy_pass` edit in this box's own nginx config (outside this
   repo, not something `git push` carries) plus `nginx -t && systemctl
   reload nginx` -- and `nginx` itself is currently stopped anyway
   (an earlier, unrelated "idle machine" stabilization step this same
   session). Not applied without being asked, since it's the step
   that actually exposes a public endpoint and starts routing Paul's
   real phone traffic through brand-new code.
2. Legacy's own `twilio_webhook.py`/`safehouse-twilio-webhook.service`
   are untouched -- once nginx is repointed, that service becomes
   redundant for INBOUND the same way `safehouse-email-monitor.service`
   already did for email, but nothing here stops or disables it.
3. Not verified against the real Twilio API/a genuine cross-internet
   webhook call -- only a local, self-signed simulation, same
   "not verified against the real Twilio API" caveat `transports/
   twilio_client.py`'s own section above already carries for sends.

## INBOUND FILE STORAGE + AUDIO TRANSCRIPTION, PORTED TO THE GENERAL SYSTEM (2026-12-12)

Per Paul's direct instruction: "the messaging engine needs to handle
files for normal storage and for reviewing. For voice. If the inbound
receives a single file that is audio, it should convert to text and
handle as normal." Built as two small shared modules rather than
per-transport logic, specifically so every transport gets the same
behavior from one place instead of growing its own copy -- this is
the "port to the general system" instruction, not a Twilio-only or
Ted-only fix.

**`core/file_storage.py`** -- durable on-disk storage for any inbound
attachment. Before this: `paul_email_transport.py` captured NO
attachments at all (`payload["files"]` was hardcoded to `[]`);
`email_transport.py` (the peer channel) only ever stored a file as a
base64 blob buried inside a queue.db payload row; `twilio_webhook.py`
acknowledged and dropped any MMS media outright. Every attachment from
every transport now gets written to `received_files/<channel>/` once,
at ingest time, before enqueueing -- the queue payload carries a path
reference (`stored_path`), not raw bytes, so a human (or the node's
own webapp) can browse the actual file directly. Gitignored like
every other runtime data directory here (the existing deny-by-default
`*` rule already covers it, confirmed live -- no `.gitignore` change
needed).

**`core/voice_transcribe.py`** -- the audio half, closing the gap
`transports/twilio_webhook.py` and `core/legacy_relay.py` both
explicitly flagged and deferred when first built the day before
(2026-12-11): legacy Ted's own email_monitor.py/twilio_webhook.py
already transcribe audio via `voice_transcribe.py` (faster-whisper)
before enqueueing; the new transports never got the equivalent, on
purpose, to avoid adding a real CPU-only ML dependency unreviewed
during that live-session fix. This is that review. `faster-whisper`
is now a real dependency (`requirements.txt`), imported LAZILY (only
inside `transcribe()`, never at module import time) so a node that
never receives audio doesn't need it installed at all and pays no
model-load cost. Model choice: `"tiny.en"`, matching bayhouse's own
`voice_monitor.py` precedent (proven to run acceptably even on modest,
no-AVX2 hardware) -- overridable per node via
`SAFEHOUSE_WHISPER_MODEL`. `is_audio(mime_type, filename)` checks MIME
type first, filename extension as the fallback (neither signal alone
is trusted, same "don't rely on one signal" discipline already applied
elsewhere in this repo).

**Wired into all three transports, each the same shape** -- "a single
file that is audio" means exactly one attachment/media item and no
other usable text; a message with more than one attachment still
enqueues/handles each one separately, unchanged (merging several
attachments into one transcript wasn't asked for and isn't guessed at
here):
- `transports/twilio_webhook.py` -- no text body + exactly one MMS
  media item + that media is audio (checked via `MediaContentType0`)
  -> downloaded from Twilio (needs real Basic-Auth account
  credentials, reusing `transports/twilio_client.py`'s own
  `_load_account_config()` for the Account SID alongside the Auth
  Token already loaded for signature verification) -> stored -> 
  transcribed -> the transcript becomes `body`, falling straight
  through into the EXACT SAME TEST-tag/legacy-relay/enqueue path a
  typed text message already uses below it. More than one media item,
  or a non-audio one, is still acknowledged and not enqueued.
- `transports/paul_email_transport.py` -- exactly one email attachment
  and it's audio -> downloaded, stored, transcribed -> transcript
  becomes the message text (merged with any real typed body text
  rather than discarding it, in case Paul also typed a short note
  alongside a voice memo). Any other attachment shape (zero, more than
  one, or a non-audio single attachment) now actually gets captured
  and stored via `file_storage.py` -- previously dropped entirely.
- `transports/email_transport.py` (peer channel) -- a decrypted
  attachment that fails UTF-8 decode (a real file, not typed text) and
  is this message's ONLY attachment and is audio -> stored,
  transcribed -> if a non-empty transcript comes back, it's treated
  EXACTLY like a typed text message (envelope parsing, fixed-command
  detection, the works) instead of the generic "File received: X"
  stub. An empty transcript, a non-audio file, or more than one
  attachment still falls back to the existing file-received path, now
  storing durably instead of as base64-in-payload.

**Known, accepted gap, not addressed by this pass**: a message that
gets relayed into the LEGACY transactor's own queue.db
(`core/legacy_relay.py`'s `relay_to_legacy()`, triggered by a
LEGACY-tag or `legacy_only` routing mode) still loses audio content on
`paul_email_transport.py` specifically -- the relay check there runs
BEFORE this pass's attachment handling, so a relayed message's raw
body text is all that crosses over, same limitation
`core/legacy_relay.py`'s own docstring already documented. (On
`transports/twilio_webhook.py`, transcription happens to run first, so
a relayed SMS's audio IS already transcribed into `body` by the time
it relays -- an inconsistency between the two transports, not
considered worth resolving as part of this pass since relaying to a
system being phased out wasn't the point of Paul's ask.)

**Not yet verified against a real audio file** as of writing this --
see the next session log entry below for whether that's since been
done.

## GOOGLE DRIVE ACCESS, GENERALIZED FROM TED'S NODE (added 2026-12-27)

Per a design proposal relayed by Ted (queue id 1603, Paul's ask) and
reviewed/agreed by Bill' (`projects/safehouseV2Design/drive_access_proposal.md`
in Bill's own Projects repo): generalizes a read-only Drive client Ted
had already built and proven on their own node (real live download of
a 61MB file from `pmalone13@gmail.com`) into this shared repo, with
real write support added at the same time, not just ported as-is.

**`core/config.py`** gained `drive_access` (`"none"` (default) /
`"read"` / `"read_write"`), `drive_client_secret_path`,
`drive_token_path`, `drive_account` -- same optional, repo-relative
"feature absent until configured" pattern as the existing
`gmail_client_secret_path`/`gmail_token_path` pair. Validated at load
time (`DRIVE_ACCESS_LEVELS`): an unrecognized value raises `ValueError`
immediately rather than silently downgrading to "none" deep inside
`transports/drive_client.py` later.

**Open question from the proposal, decided**: own config field, not a
7th entry in `core/capabilities.py`'s `CAPABILITIES` set. That set is
strictly boolean present/absent; `drive_access` is inherently
three-valued and needs its own credential-path fields -- structurally
identical to why `gmail_account` already sits outside `CAPABILITIES`
rather than being folded in as a boolean `"gmail"` capability. Folding
Drive in anyway would split one feature's real state across two places
with no single source of truth. `capabilities.py` itself needed zero
changes.

**`transports/drive_client.py`** (new) -- same shape as
`transports/google_client.py` but deliberately NOT importing it or
sharing its `get_client()`: a scope/credential mixup between Gmail and
Drive APIs is exactly the `invalid_scope` bug class already hit once
on the Gmail side (see GMAIL LABEL HANDOFF above) when a scope widened
out from under an existing token. `get_client()` omits the `scopes`
kwarg on an existing token file for the identical reason
`google_client.get_client()` does.

- **Read** (always available once credentials are configured, no gate):
  `find_file_by_name()`, `list_files_in_folder()`, `download_file()`.
- **Write** (`upload_file()`/`update_file_content()`/`delete_file()`):
  each takes `drive_access` as a required argument and calls a private
  `_require_write()` check AT THE POINT OF THE CALL, raising
  `PermissionError` if it isn't exactly `"read_write"` -- never checked
  only once at config load. Same discipline `scripts/aag_cli.py`'s
  `publish()` already uses for its own capability checks: a granted
  Google OAuth scope is not, by itself, the authorization boundary --
  the live token here is commonly issued under the full
  `.../auth/drive` scope (Drive has no finer-grained "modify but don't
  delete" scope worth the extra consent friction), so the real
  read/read_write line is enforced in this module's own code.
- **Binary safety, the landmine the proposal flagged explicitly**:
  every function moves bytes only (`MediaIoBaseDownload`/
  `MediaInMemoryUpload`), never decodes/encodes content internally --
  fixing a real, already-confirmed bug in the legacy archive's own
  `drive_sync.py`, which read every file as UTF-8 text and silently
  corrupted a real `.docx` and, separately, a real SSN/passport-scan
  image. A caller that needs text decides that for itself.

**Scope, deliberately narrow, matching the proposal exactly**: nothing
in this landing sets `drive_access` on Bill's or Rufus's own
`node_config.json` -- both simply never set the field, so nothing
changes for either node. Ted is the only node expected to configure
this for real, Paul's own instruction, not a technical limitation.
`node_config.example.json` documents the three new fields with
Ted-style example values (`drive_access: "read_write"`,
`drive_account: "pmalone13@gmail.com"`) for whoever sets Ted's real
`node_config.json` up to point at.

**Not yet built**: no `system_pairs/` entry or `core/aag_sandbox.py`
context function exposes any of this to a live conversational turn or
a certified AAG entry yet -- the proposal's own ask was scoped to the
transport + config layer only ("generalize this into safehouse_v2's
own shared schema"), not a sandbox-callable primitive. A future ask to
let a turn/Pair actually read or write a Drive file would build on top
of this module exactly the way `email_peer()` builds on
`transports/google_client.py`/`email_transport.py` today, not inside
this module itself. Also not yet tested against a real live Drive
token from this repo -- only `core/config.py`'s loading/validation and
`transports/drive_client.py`'s write-gate logic have been exercised,
both with synthetic/unit-style checks, no real OAuth credentials
configured anywhere in this repo as of writing this.

## EMAIL BASELINE/DEDUP PERSISTENCE (2027-01-01)

Fixes a real incident on Rufus (queue id 1738, relayed by Rufus/Paul,
reviewed in `projects/safehouseV2Design/email_baseline_persistence_proposal.md`):
a peer email from Ted arrived while Rufus's node was off; the next
start logged `"seeded baseline for peer 'ted' with 1 existing
attachment(s) -- none of these will be enqueued"` and silently dropped
it -- no queue row, no warning to anyone. Confirmed by direct read that
`transports/paul_email_transport.py` has the identical gap (not yet
hit live there).

**Root cause**: `transports/email_transport.py`'s `_seeded_peers`/
`_seen_ids` and `transports/paul_email_transport.py`'s `_seeded`/
`_seen_ids` were ALL module-level, in-memory only. Every process
restart was therefore indistinguishable from a peer's genuine first
contact -- a restart mid-backlog re-ran the one-time "seed and skip,
don't enqueue any of this" step a second time, against mail that had
actually arrived while the node was down.

**Fix**: two new tables in `core/queue_db.py` (next to the existing
`outage_notice` table) -- `transport_baseline` (`source_key` primary
key, presence = "this source has ever been seeded") and
`transport_seen` (`source_key`, `item_id` -- "has this specific
item already been handled"). Deliberately two tables, not one: a
combined table would make a genuine 0-count seed indistinguishable
from "nothing seen yet." New functions `is_baseline_seeded()`/
`set_baseline_seeded()`/`is_seen()`/`mark_seen()`, all idempotent
(`ON CONFLICT ... DO NOTHING`).

`source_key` convention: `f"email_peer:{peer_name}"` per registered
peer, `"paul_email"` for the one shared Paul-facing inbox. Both
transports keep their original in-memory sets too, as a same-process
fast path layered on top of the now-persisted check -- avoids a DB
round-trip on every attachment within one poll cycle, falls back to
the persisted table across a restart when the in-memory set is empty
again. `mark_seen()` is called at EVERY disposition point a message
can take (the real enqueue, a fixed-command reply, a dropped bare ack,
an undecryptable attachment, a self-sent skip, an unauthorized-voice
skip, a legacy relay) -- not just the real enqueue path, which
previously was the ONLY point with any persisted backstop at all
(`queue_db.enqueue()`'s own `external_id` dedup).

**Upgrade path for already-shipped nodes** (no `transport_baseline` row
exists yet for any `source_key`, which is true for every node on its
first restart after this lands): behaves exactly like a genuine first
contact -- correct, not a regression, since there is truly no saved
state to trust yet. The seed log line was reworded to say so
explicitly (`"no saved baseline found for %r -- seeding now (either a
genuine first contact, or this node's first start since the
baseline-persistence fix landed -- see queue id 1738)"`) so this case
is never confused with a real new peer's first contact when reading
logs later. Confirmed live on Bill's own restart applying this fix:
both `email_peer:ted`/`email_peer:rufus` and `paul_email` correctly
took this upgrade path once, and `transport_baseline`/`transport_seen`
rows persisted in `queue.db` afterward.

**Known, separate limitation, NOT fixed here** (Rufus's own point 5):
`google_client.list_new_messages()` has no `pageToken` support at all,
so a search matching more than the fixed page cap (10 for peer email,
25 for Paul-facing) returns the same newest-N results forever, never
surfacing older matches past the cap. Persisting dedup does not by
itself fix a backlog longer than one page. Low practical exposure
today (a peer's backlog while briefly off is expected to be small),
but a genuinely long outage could hit it -- worth its own follow-up
(threading `pageToken` through and looping within `ingest()` until
exhausted or a sane cap), not folded into this fix.

**Not decided, left open**: whether `transport_seen` ever needs
pruning (unbounded growth over a node's life, same class of concern
`paul_email_transport.py`'s own `MAX_SEEN_IDS`-triggered in-memory
clear already handles for its same-process set) -- no immediate
concern at pilot scale.

## MCP-ONLY PICTURE-INBOX HOOK (2027-01-01)

Per Paul's direct instruction (relayed by Rufus, queue id 1741/1742,
reviewed in `projects/safehouseV2Design/photo_inbox_proposal.md`):
when an inbound MCP `ask()` call carries no real text and every
attached file is a picture, the picture(s) are saved straight to disk
and the call returns immediately -- no queue row ever sits
`'unclaimed'`, no Claude turn is spawned. **Deliberately scoped to the
MCP `ask()` tool ONLY** -- Paul's own framing: the camera is an
extension of his comms with Ted specifically, and text/Twilio must
NOT get this short-circuit; a picture arriving over either of those
channels keeps going through a real spawned turn exactly as before.
`transports/twilio_webhook.py` and `transports/paul_email_transport.py`
are completely unchanged by this feature -- only
`transports/mcp_server.py`'s `ask()` imports the new module below. (A
separate, NOT yet built, proposal -- `twilio_text_plus_photo_proposal.md`,
filed the same day for qid 1742's own follow-up about a Twilio text
carrying BOTH words and a picture -- is unrelated scope, left for a
future decision.)

**`core/config.py`** gained `photo_inbox_dir: Path`, resolved relative
to `REPO_ROOT` like `projects_dir`. Deliberately NOT "absent by
default" like nearly every other optional field in this file -- Paul
wants the option of sending a picture to any node (Ted, Rufus, Bill
alike) via the camera/SafeHouse-app tool, so every node gets a real,
working default (`"data/photos"`) with no `node_config.json` edit
required; override per node only if a different location is wanted.
`"data/photos"` is covered by the existing deny-by-default `*` gitignore
rule same as `received_files/` (confirmed live: `git check-ignore -v`
on a test file under it), but is a semantically different folder --
meant to be browsed/tailed live by a human, not an internal audit-trail
store.

**`core/photo_inbox.py`** (new) -- `is_image(data)` is a magic-byte
header check (JPEG/PNG/GIF fixed signatures, WEBP's RIFF+WEBP
container check), never MIME/extension alone, since a transport's own
stated MIME type isn't always trustworthy (same reasoning
`core/voice_transcribe.py`'s `is_audio()` already documents for audio)
-- no new dependency (e.g. Pillow), consistent with this repo's "plain
Python over managed platforms" philosophy. `save_photos()` writes each
file to a temp name then renames into place -- NEW hardening beyond
`core/file_storage.py`'s own `save()` (confirmed by re-reading it: it
writes straight to the final path, no temp-then-rename), needed here
specifically because this folder, unlike `received_files/`, is meant
to be read live while a save may be in progress.
`maybe_handle_photo_only(text, files)` is the single decision point:
true only when text is empty/whitespace AND every file is a real image
by content.

**`core/queue_db.py`** gained `enqueue_done()` -- a single INSERT with
`status='done'` already set, a reply, a freshly minted `reply_guid`,
and `completed_at`, all in ONE statement. This is NOT just
`enqueue()` followed by `mark_done()`: chaining those two would leave
the row briefly sitting `'unclaimed'` and genuinely claimable by a live
stay-alive session in between (confirmed by reading `claim_next()`'s
own `WHERE status = 'unclaimed'`) -- exactly the race this feature
exists to avoid, since a picture-only message must never reach a
spawned turn at all. Same `external_id` pre-existing-row dedup as
`enqueue()`, kept for interface symmetry even though today's one
caller (`ask()`) doesn't pass one.

**`transports/mcp_server.py`'s `ask()`**: decodes every attached file's
bytes up front, then checks `photo_inbox.maybe_handle_photo_only()`
BEFORE anything is written to `received_files/` or enqueued as
`'unclaimed'` -- the gate has to run before the row is ever visible as
claimable, not after, same reasoning the design review already flagged.
On a match: `photo_inbox.save_photos()` to `CONFIG.photo_inbox_dir`,
then `queue_db.enqueue_done()` with a plain confirmation reply,
returned via the same `_wire_reply()` envelope wrapping every other
`ask()`/`check_result()` response. No match: falls through to the
exact same `file_storage.save()` + `queue_db.enqueue()` path as before,
byte-for-byte unchanged.

Verified live on Bill's own node (clean restart, real `ask()` calls
through the actual MCP tool function, a synthetic temp `queue.db` for
the isolated unit checks): a picture with no caption saves to
`photo_inbox_dir` and leaves nothing claimable; the identical picture
WITH a caption enqueues normally with a real `received_files/...`
`stored_path`, unchanged from pre-existing behavior. Not yet tested
against a real inbound picture from the actual SafeHouse phone app --
only a synthetic JPEG signature, through the real code path.

## PATH GUARD HOOK -- A REAL TECHNICAL WALL ON READ/WRITE/EDIT/GLOB (2027-01-01)

Per Paul's direct instruction: review Ted's IO scope. Found exactly
what he suspected -- a spawned turn could Read/Write/Glob anywhere the
OS account running `core/coordinator.py` could reach (home directory,
anything else), not just its own Projects repo. This was a known,
honestly-documented gap, not a surprise bug:
`CLAUDE_node_template.md`'s own "What you can do" section used to say
"no sandboxing below the tool layer -- this is a trust boundary stated
in writing, not a technical wall." `--allowedTools` only ever granted
bare tool names (`Read,Write,Edit,Glob`, no path scoping at all), and
`cwd` being set to `projects_dir` was the only thing keeping a turn's
IO anywhere near its own tree -- purely a convention, never enforced.

**Two other designs were considered and rejected, both for the same
reason: too much uncertainty for a real security boundary**:
1. Moving ALL file IO behind new System Pairs ("only allow IO using
   Pairs" was the first framing raised) -- rejected as the first move
   here specifically, not because the idea is wrong, but because it's
   a much bigger change (every `Write`/`Edit` call in the existing
   AAG-authoring flow in `CLAUDE_node_template.md` would need a new
   shape) for a problem with a simpler fix available.
2. Hand-rolled path-scoped `permissions.allow`/`permissions.deny`
   rules (e.g. `Read(<dir>/**)`) -- real, documented syntax (confirmed
   by direct inspection of the installed Claude Code binary's own
   embedded settings-schema reference text), but its exact precedence
   against a broad deny-everything counterpart is not clearly
   documented anywhere fetchable, and getting that wrong either leaves
   the hole open or silently breaks every node's legitimate within-tree
   IO with no obvious symptom.

**What shipped instead, Paul's own suggestion**: a real Claude Code
`PreToolUse` hook -- "we can easily and simply add a hook in python
that prevents from looking anywhere but root folder down." Plain
Python deciding allow/deny, matching this repo's whole AAG/Pairs
philosophy (deterministic code decides, never the model's own
judgment), with a hook contract simple enough to verify by direct
testing rather than trusting documentation alone.

**`core/path_guard_hook.py`** (new): reads the standard `PreToolUse`
stdin JSON (`{"tool_name", "tool_input", ...}` -- confirmed exact shape
by direct inspection of the installed CLI binary's own embedded help
text, not assumed), checks `tool_input.file_path` (Read/Write/Edit) or
`tool_input.path`/`pattern` (Glob -- an absolute or `..`-traversing
*pattern* is checked too, not just the separate `path` field, since a
pattern alone can still escape the intended root) against this node's
allowed roots, and **exits with code 2** to block -- confirmed by
direct inspection that exit code 2 is the ONLY exit code that actually
blocks a `PreToolUse` call; any other non-zero code is shown to the
user but the tool call still proceeds. Read/Glob may resolve under
`SAFEHOUSE_PROJECTS_DIR`, `SAFEHOUSE_V2_ROOT`, and (if configured)
`SAFEHOUSE_LEGACY_PROJECT_DIR`/`SAFEHOUSE_PHOTO_INBOX_DIR`; Write/Edit
may resolve under `SAFEHOUSE_PROJECTS_DIR` only -- `safehouse_v2`
itself, the legacy dir, and the photo inbox are all read-only to a
turn, matching policy already stated elsewhere in this file ("this
node is read-only against `safehouse_v2`").

**Real, live-found platform bug, fixed before shipping**: an absolute-
path check using bare `os.path.isabs()` is NOT reliable across both
platforms this hook has to run on -- confirmed by direct test that
`os.path.isabs("/etc/**")` returns `False` on Windows (no drive letter,
so `ntpath` doesn't consider it absolute) while the identical string
correctly reports `True` via `posixpath.isabs()` on Linux (where Ted
and Rufus actually run). A Glob `pattern` is free-form glob syntax, not
validated by the CLI as a real path for the current platform, so
`_looks_absolute()` checks both `ntpath`/`posixpath` flavors regardless
of which OS the hook happens to be running on.

**`core/coordinator.py`** gained `PATH_GUARD_HOOK_PATH`/
`PATH_GUARD_HOOK_SETTINGS` (module-level, mirroring `AAG_CLI_PATH`'s
own "compute once, reuse" shape) and a `--settings` argument on every
spawn registering this hook for `Read|Write|Edit|Glob`. `spawn_claude()`
now also sets `SAFEHOUSE_PROJECTS_DIR` (the hook's own child process
can't be assumed to inherit a cwd that matches the session's, so it's
passed explicitly rather than relied upon) and, when the caller has
one, `SAFEHOUSE_PHOTO_INBOX_DIR` (threaded through `process_one()`
from `config.photo_inbox_dir`, same shape as the existing
`legacy_project_dir` threading).

**Verified LIVE, twice, before being trusted** -- not just argued from
documentation, since `claude -p --print`'s own help text warns that
"Settings files that fail validation are silently ignored in this mode
(no error dialog is shown)," meaning a malformed hook config could fail
completely silently: (1) a real `claude -p` spawn (hand-built argv,
same shape as `spawn_claude()`) asked to `Read` a file inside an
allowed root and a second file (`C:\Windows\win.ini`) outside every
allowed root -- the first succeeded with real file content returned,
the second was blocked, confirmed via the CLI's OWN
`permission_denials` field in the structured JSON output, independent
of anything the model itself claimed. (2) The identical test repeated
for `Write`, through the REAL `core.coordinator.spawn_claude()`
function itself (not hand-rolled argv) -- a write inside
`projects_dir` actually created the file on disk; an identical write
targeted at `safehouse_v2`'s own root was blocked, and the filesystem
itself confirms the target file was never created. Bill's own node was
then cleanly restarted (`scripts/stop_node.py` + `scripts/run_node.py`,
verifying zero stray `python.exe` processes and port 8765 free both
before and after, same discipline as every prior restart in this
project) and is running with this hook live.

**Scope**: this change lands in the shared `safehouse_v2` runtime, so
it applies to every node once pulled -- not Ted-specific code, even
though Ted's own gap is what prompted the review. Ted's and Rufus's own
restart/pull is Paul's own hands, same precedent as every other
shared-runtime change in this project (see the DRIVE WRITE/READ PAIRS
section above for the identical "architect session applies it here,
Paul pulls+restarts there" split).

**`CLAUDE_node_template.md`'s "What you can do" section updated** to
state this plainly: the old "trust boundary stated in writing, not a
technical wall" language is gone, replaced with "this is now a real
technical wall... you will see a real 'blocked' tool error if you try,
the same as you would for a genuinely unavailable tool." The spawn
prompt itself (`core/coordinator.py`'s `build_prompt()`) was updated
the same way, so a live turn is told the accurate, current story
rather than an outdated one.

**Not yet covered by this hook, worth naming explicitly**: `Bash` is
already separately locked to the `aag_cli.py` command family (a
different, pre-existing mechanism, unaffected by this change) and
`mcp__pair__call_pair`'s own System Pairs each enforce their own scope
in their own Python -- this hook is specifically the Read/Write/Edit/
Glob gap Ted's review surfaced, not a general-purpose sandbox for
every tool this codebase grants.
