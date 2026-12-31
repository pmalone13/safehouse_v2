# AAG ("AI Air Gap") and Pairs

## The problem this solves

A Claude turn spawned by `core/coordinator.py` runs with
`--permission-mode dontAsk` and a specific, but still fairly broad,
tool allowlist — the right posture for open-ended conversational work,
where a human is the one who asked for whatever just happened and sees
the reply immediately. That posture is the wrong one for anything
meant to run **unattended and repeatedly** on a schedule: nobody is
watching a 9am/6pm Craigslist check fire every single day, so nothing
about that firing can depend on an LLM's in-the-moment judgment at run
time.

AAG is the answer: **author and approve the logic once, with Claude's
help, through the ordinary conversational channel — then let a plain,
deterministic scheduler fire the already-certified code forever after,
with zero further AI involvement at firing time.** A unit of this
certified logic is called a **Pair** (description + code, reviewed and
approved as one package — the same concept bayhouse calls a "Pairing,"
which this is ported from).

## Vocabulary

| Term | Meaning |
|---|---|
| **Pair / AAG entry** | one row in `aag.db`'s `aag_entries` table: a name, a description, Python code, and a lifecycle status |
| **draft** | the live, editable description+code a Pair's author is currently iterating on |
| **submission** | a frozen snapshot of the draft, taken at evaluation time — a later draft edit can never retroactively change what an evaluation actually reviewed |
| **evaluation** | Claude's semantic verdict on whether the code actually does what the description claims — `enabled` / `warn` / `disabled` |
| **publish** | freezes the evaluated submission into the **active snapshot** — the one and only thing any trigger (scheduled or manual) ever fires |
| **retire** | stops a published Pair from firing; the certified code stays on file for a cheap re-publish later, with no re-evaluation needed |
| **delete** | full, non-reversible removal, including execution history |
| **System Pair** | reviewed and approved once, directly in this repo's own `system_pairs/` folder, by a human — synced into every node automatically, no per-node live approval needed |
| **Local Pair** | authored live, conversationally, by a spawned turn on one specific node — evaluated and approved on that node, per that node's own `aag_authorized_approvers` |

## The lifecycle

```
draft ──(draft)──► evaluating ──► enabled ──┐
                                 │  warn ────┼──(publish)──► published ──(unpublish)──► retired ──(publish)──► published
                                 └► disabled │                   │
                                             │                   └──(delete)──► gone
                     (re-draft resets to draft, any status)   (delete, any status) ──► gone
```

- `disabled` can never be published — only a fresh `draft` (with
  corrected code) can move it forward again.
- `retired` is deliberately a distinct state from `disabled` — one
  means "a human chose to turn this off," the other means "failed
  evaluation." A retired Pair's certified snapshot is untouched, so
  `publish` on it is a cheap direct re-activation, never a re-draft.
- `core/aag_db.get_active()` — the one function any scheduler or
  manual-run path is allowed to read from — requires
  `verification_status == 'published'` specifically, not merely a
  non-empty active snapshot. A retired Pair genuinely cannot be fired,
  manually or otherwise, until re-published.

## The two gates, both required, neither replaces the other

Every Pair must pass **both** of these before it can ever run — this
mirrors bayhouse's own Pairing model exactly, for the same reason:

1. **A deterministic safety check** (`core/aag_analyzer.py`, ported
   near-verbatim from bayhouse's `snippets/analyzer.py`). Runs at
   `draft` time, before anything is even stored. Rejects the draft
   outright (nothing is saved) if: the code fails to `ast.parse`; any
   line exceeds 300 characters; the code contains `exec(`, `eval(`,
   `compile(`, `__import__`, `getattr(`, or `setattr(` as a literal
   substring; or a non-conventional single-letter variable is assigned
   (`i`/`j`/`k`/`_` are exempt). This check can never be skipped,
   regardless of what any evaluation later says.
2. **A semantic evaluation** (`core/aag_evaluator.py`) — a real,
   zero-tool, zero-write-access Claude spawn judging whether the code
   actually implements what the description claims. This is a
   judgment call, not a safety check — e.g. it's what caught a real
   drafted job that would have emailed a false positive on every single
   run (the target page's static text always contained the exact word
   being watched for), verdict `warn`, surfaced back to the requester
   in plain language rather than silently published.

Neither gate substitutes for the other: a human-readable, well-written
description with genuinely unsafe code still fails gate 1 outright; a
perfectly safe, `ast`-valid script that does something different from
what it claims still only ever earns `warn`/`disabled` from gate 2.

## The sandbox

`core/aag_sandbox.py` (ported from bayhouse's `snippets/engine.py`)
executes a Pair's code under a restricted `__builtins__` with no
`exec`/`eval`/`__import__`/`open`/`getattr`/`setattr`, plus an injected
context of already-bound functions — the restricted builtins block
`__import__` outright, so a Pair's code *cannot* import anything; it
can only use what's handed to it directly here.

**This guards against accidents, not a hostile author** — the same
threat model bayhouse states explicitly for its own identical sandbox.
There is no fully airtight Python sandbox; this one assumes every
Pair's author is either its own trusted owner or Claude translating
that owner's own words, not an adversary who already has write access.

Context available to every Pair's code:

| Function | Purpose |
|---|---|
| `http_get(url)` | plain GET, 15s timeout, 2MB cap, returns decoded text |
| `get_state(key)` / `set_state(key, value)` | a per-entry-name key/value store (`core/store.py`), for remembering things between firings — e.g. a dedup list |
| `log(message)` | appends to this firing's own audit-log output |
| `notify(subject, body)` | sends a real email via this node's own Gmail credentials |
| `now_iso()` | current UTC time, ISO 8601 |
| `now_hour_in_timezone(tz_name)` | the real local hour in a named IANA timezone — the scheduler itself has no timezone concept (see below), so a Pair gates its own wall-clock logic with this |
| `sleep(seconds)` | capped at 5 seconds — there is no timeout enforcement on a Pair's own execution (Windows has no `signal.alarm()`-style interrupt), so keep Pairs short |
| `trigger_type` | `"cron"` / `"manual"` / etc. — lets a Pair's own code skip a schedule-gate specifically when it's being tested with a manual `run`, without weakening the gate for a genuine scheduled firing |
| `json`, `re` | the modules themselves, pre-imported (never importable directly, per the restricted builtins above) |
| `args` | the caller-supplied argument dict for a parameterized `call` (empty `{}` for a plain scheduled/manual `run`) |

Peer communication (see `docs/MCP_LAYER.md` for the mechanics):

| Function | Purpose |
|---|---|
| `ask_peer(peer_name, question, file_path=None, timeout_seconds=180)` | asks another node a question directly, optionally attaching a file from this node's own directory tree |
| `check_peer_result(peer_name, queue_id)` | polls for a slow peer reply past `ask_peer`'s own timeout |
| `email_peer(peer_name, message, attachment_paths=None, subject=None)` | always-available outbound email — a plain readable message to Paul, or an encrypted node-to-node message to a registered peer |

Google Drive (no-op, fails closed, unless this node's `drive_access` is
configured — see `docs/ARCHITECTURE.md` §3):

| Function | Purpose |
|---|---|
| `save(name, content, folder=None)` | create-or-overwrite a text file, auto-creating `folder` if needed — requires `drive_access: "read_write"` |
| `delete(name, folder=None)` | permanent delete — requires `drive_access: "read_write"` |
| `list_files(folder=None, query=None)` | name/mimeType per file in a folder this node's account owns, optional name/content search |
| `list_shared_with_me(query=None)` | same, but for files someone *else* has shared directly with this node's account — not necessarily filed under any folder the account owns |
| `list_shared_folder(folder, query=None)` | lists the contents of a *shared* folder by name — a folder someone else shared with this account, which `list_files(folder=...)` cannot resolve since that only looks at folders this account owns |
| `read_file(name, folder=None)` | UTF-8 text only — raises rather than silently corrupting a binary/non-UTF-8 file |

System-Pair internals (what powers `QueueClaimNext`/`ShpidLog`/etc. —
see "System Pairs" below; an ordinary Local Pair can use these too, but
rarely needs to):

| Function | Purpose |
|---|---|
| `queue_has_pending` / `queue_claim_next` / `queue_mark_done` / `queue_mark_failed` | direct `core/queue_db.py` access |
| `shpid_whoami` / `shpid_log` / `shpid_check_input` / `shpid_cleanup` | direct `core/shpid.py` access |
| `git_commit_and_push(message, target="private")` | commits+pushes this node's own Projects repo (`target="private"`) or its configured legacy repo (`target="legacy"`) — always a fixed, trusted directory, never a path a Pair's own code or `args` can override |

## The CLI — the only way to mutate `aag.db`

A spawned turn has full `Read`/`Write`/`Edit` access to its own
Projects repo, but it **never writes to `aag.db` directly** — every
mutation goes through `scripts/aag_cli.py`, which is where the actual
certification logic and the approval gate live in code, not in
anything the turn is merely instructed to respect:

```
draft <name> --description-file PATH --code-file PATH --created-by EMAIL
             [--trigger-type cron --cron-expr "0 9,18 * * *"]
publish <name> --requested-by EMAIL
unpublish <name> --requested-by EMAIL   # stops firing; re-publish anytime, no re-evaluation
delete <name> --requested-by EMAIL      # full removal, not reversible
run <name> [--actor EMAIL] [--trigger-type manual]
call <name> --args-file PATH [--actor EMAIL]   # parameterized; JSON {outcome, log_output, result} out
list
status <name>
```

`publish`/`unpublish`/`delete` check `--requested-by` against this
node's own `node_config.json`'s `aag_authorized_approvers` **in the
CLI's own code** — confirmed live, including the negative case: an
unauthorized approval attempt is rejected and the entry's
`verification_status` genuinely never changes, regardless of what the
calling turn believed or intended. A prompt telling a model "only
publish if the sender is approved" is not a security boundary on its
own; this is.

In practice, a spawned turn translates Paul's plain English into these
calls: "add a job that checks `https://example.com` twice a day and
emails me if the word Example appears" becomes a `draft` call with a
sensible name, the message's own sender as `--created-by`, and a cron
expression derived from "twice a day." A later approving reply from an
authorized sender becomes a `publish` call.

## Scheduling

`core/aag_cron.py` is a hand-rolled, dependency-free 5-field cron
parser/matcher (standard day-of-month-OR-day-of-week semantics,
unchanged, not "fixed"). `scripts/aag_scheduler.py` sweeps every
published, cron-triggered entry roughly every
`aag_scheduler_poll_seconds` (default 30s) and fires anything due via
`core/aag_runner.py`'s shared `run_entry()` — the exact same function
`run`/`call` use, so there is no separate "preview" path that could
drift from what actually executes. Same-minute double-fire is guarded
against directly. Every firing, regardless of outcome, is recorded as
an `aag_executions` row — a full audit trail with no gaps.

**The scheduler has no timezone concept** — it matches cron fields
against plain UTC. A fixed UTC expression meant to mean "9am Eastern"
would silently drift an hour across a DST transition. The fix lives in
a Pair's own code, not the scheduler: trigger hourly (`0 * * * *`) and
gate the real logic on `now_hour_in_timezone("America/New_York")`.

## System Pairs vs Local Pairs

A **Local Pair** is exactly the live, conversational flow described
above — authored by a spawned turn, evaluated by a spawn, approved by
a human replying from an authorized address, scoped to one node.

A **System Pair** is reviewed and approved once, directly in this
repo, by a human working with the architect session — never live-
evaluated per node. Each lives as a small versioned folder:

```
system_pairs/<Name>/
├── description.md   # the Pair's description (required)
└── code.py           # the Pair's python code (required)
```

`core/aag_system_sync.py` runs as a step in `scripts/redeploy.py`
(right after `git pull`) and syncs every folder under `system_pairs/`
into the node's own `aag.db`, auto-published, `origin='system'` — the
deterministic safety check still always runs, same as any Local Pair,
but there is no per-node approval step since the approval already
happened once, here, before the folder was ever committed. A System
Pair sync **never overwrites a Local Pair of the same name** — it
skips the collision with a loud warning instead, since silently
clobbering a human-authored Pair would be worse than a name clash. If
a `system_pairs/<name>/` folder is later removed from this repo, the
corresponding node-side entry is automatically retired on the next
sync, not left running forever.

Today's System Pairs are the low-level mechanics the STAY-ALIVE and
SHPID protocols use every message: `AskPeer`, `CheckPeerResult`,
`CommitAllAndPush`, `EmailPeer`, `QueueClaimNext`, `QueueHasPending`,
`QueueMarkDone`, `QueueMarkFailed`, `ShpidCheckInput`, `ShpidCleanup`,
`ShpidLog`, `ShpidWhoami`, `WaitForQueueOrTimeout`. A spawned turn
reaches these via the locally-spawned `call_pair` MCP tool (see
`docs/MCP_LAYER.md` §2), not raw Bash — matched on tool name, with no
quoting/escaping surface to trip over.

### Worked example: `AskPeer`

`system_pairs/AskPeer/description.md` (trimmed):

> Ask another safehouse_v2 node a natural-language question directly,
> over Tailscale MCP... Takes two required arguments: `peer` (the
> target node's name, as it appears in this node's own `peers.json`)
> and `question`... Optionally takes `file_path` to attach a file...
> Optional `timeout_seconds` (default 180)... if this still returns
> "still processing," use the separate `CheckPeerResult` Pair to poll.

`code.py` is a few lines calling `ask_peer(...)` from the sandbox
context above and returning its result. Because it's a System Pair,
there's no live per-node evaluation spawn and no per-node approval
reply needed — it arrives already `published`, `origin='system'`, the
moment this repo is pulled and `redeploy.py` runs.

## Known limitations

- **No timeout enforcement** on a Pair's own execution — Windows has
  no `signal.alarm()`-style interrupt. Keep Pairs short; use `sleep()`
  sparingly (it's capped at 5s regardless).
- **No browser in the sandbox** — only `http_get` (plain `urllib`). A
  JavaScript-rendered page's visible content is invisible to a Pair;
  only whatever's present in the raw HTTP response (e.g. an embedded
  `ld+json` SEO block) is reachable. This is a real, stated scope
  difference from a live conversational turn's own `WebFetch` tool, not
  a bug.
- **No dashboard mutation** — the webapp's AAG view (`docs/
  ARCHITECTURE.md` §7) is read-only; every mutation still goes through
  `scripts/aag_cli.py`.
- **Dedup/state is a Pair's own responsibility** — `get_state`/
  `set_state` give you a key/value store, not a built-in "don't notify
  twice" primitive.
