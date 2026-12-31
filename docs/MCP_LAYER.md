# The MCP Communication Layer

## Why this exists

The original Safehouse was a single, isolated assistant: one VM, one
inbox, one phone number. Safehouse v2 is a small network of these —
today, "Bill", "Ted", and "Rufus" — and a human relaying every
cross-node question by hand doesn't scale past two people. The MCP
layer is what lets one node reach another **directly**: ask a question,
hand off a file, or trigger a named action, without a human in the
middle.

There are **two separate MCP servers** in this codebase. They are easy
to conflate but serve completely different purposes:

| | `transports/mcp_server.py` | `transports/local_pair_mcp_server.py` |
|---|---|---|
| Transport | streamable HTTP, bound to this node's Tailscale IP | stdio, spawned as a child process of one turn |
| Reachable by | any peer node, over the tailnet | only the one turn that launched it |
| Tools | `ping`, `status`, `help`, `run_action`, `ask`, `check_result` | `call_pair(name, args)` |
| Encryption | inherited from Tailscale's own WireGuard | n/a — never leaves the local machine |
| Purpose | node-to-node communication | a turn calling an AAG Pair without raw Bash |

## 1. The peer-facing server (`transports/mcp_server.py`)

Bound to `tailscale_ip:mcp_port` (default 8765). Built against the
`mcp` package's `MCPServer`/streamable-HTTP client — note this SDK's
API has changed shape across major versions (`FastMCP` →
`MCPServer`, module/function renames); re-verify against whatever
version is actually installed if this ever breaks on a different
node's setup.

Two kinds of tool:

- **Fixed commands** (`ping`, `status`, `help`, `run_action`) resolve
  synchronously inside the tool call itself, via the exact same
  `core/dispatch.py` handlers the email transport uses for the
  identical text commands — same meaning regardless of which channel
  it arrived on, and never touches the queue or spawns anything.
- **`ask(question, files=None, timeout_seconds=180)`** is the one tool
  slow enough to need the queue: it enqueues the question (any attached
  files are written to `received_files/` first via
  `core/file_storage.py`, with the queue payload carrying a path
  reference, not raw bytes), then blocks, polling the same row, until
  the coordinator marks it done or `timeout_seconds` elapses — past
  which it tells the caller to poll `check_result(queue_id)` instead of
  hanging indefinitely. A slow exchange (most often: the receiving node
  actually processing a real file) can legitimately need more than the
  default window.

**No app-level encryption on this path, deliberately.** MCP-over-
Tailscale inherits Tailscale's own WireGuard transport; Paul's explicit
call was not to add a second encryption layer on top of a transport
that's already encrypted end to end. Contrast this with the email
fallback below, which crosses the open internet and does add its own
encryption.

## 2. The local, stdio-only server (`transports/local_pair_mcp_server.py`)

A completely different thing, despite the shared `mcp` package: this
one is launched as a **child process of each individual spawned Claude
turn** (via `--mcp-config`/`--strict-mcp-config`, wired up in
`core/coordinator.py`'s `spawn_claude()`), communicating over stdio
only — never bound to any network interface, never reachable by a
peer node.

It exposes exactly one tool, `call_pair(name, args)`, which calls the
currently-published, certified snapshot of a System or Local Pair
(`core/aag_runner.call_entry()`) and returns
`{"outcome", "log_output", "result"}`.

This exists to fix a real, concrete reliability problem: a turn's Bash
access is matched by a **literal string prefix** against an allowlist
pattern, with zero tolerance for quoting, backslashes, or `cd`-chaining
— confirmed live, a quoted path, a `cd X && python ...` chain, and a
Windows-backslash path were all silently *denied* despite being
functionally identical to the one exact phrasing that happened to
work. That fragility was breaking the STAY-ALIVE PROTOCOL's own
continuity loop mid-session: a denied call meant a turn couldn't
self-claim the next message and just exited. An MCP tool call is
matched on **tool name only** (`mcp__pair__call_pair`), so there is no
formatting surface left to trip over.

Scope is deliberately narrow: only the high-frequency `call` path
(`QueueMarkDone`, `ShpidLog`, `WaitForQueueOrTimeout`,
`CommitAllAndPush`, and friends — the mechanics the STAY-ALIVE and
SHPID protocols hammer on every message and every idle cycle) moved
here. The low-frequency, human-approved AAG *authoring* commands
(`draft`/`publish`/`unpublish`/`delete`/`run`/`list`/`status`) are
unchanged and still reached via the Bash allowlist — those are
conversational, occasional actions where a denied-and-retried call is a
minor annoyance, not a continuity-breaking failure.

## 3. The envelope — giving a message a real cross-node identity

Before `core/envelope.py` existed, a message's only identity was
`queue.db`'s local auto-increment integer — meaningless the instant it
left the one node that assigned it. There was no way for a reply to
say, explicitly, which earlier message it was answering — especially
once a stay-alive session could self-claim and answer several messages
in one long-lived turn.

Wire format: `<message text>` + a fixed delimiter +
`{"ID": "<guid>", "context": "<str|null>", "answersIds": ["<guid>", ...]}`.

- `build(message, context=None, answers_ids=None, guid=None)` wraps
  outgoing text; `parse(raw_text)` unwraps incoming text.
- **Deliberately code-generated and code-parsed only** — a spawned
  turn never authors `ID`/`context`/`answersIds` itself, only the
  plain `message` text (inside its own `--json-schema`-constrained
  output, or a `queue_cli.py --reply-file`). Trusting a model to also
  author its own threading metadata freehand reopened the exact
  reliability gap this mechanism exists to close.
- `parse()` **never raises** — a peer not yet speaking this envelope,
  or a trailing block that fails to parse, is treated as a plain,
  un-enveloped message rather than dropped. A guid is always minted
  locally if one wasn't present, so every row still gets real identity
  even talking to an older/un-enveloped sender.
- **Scoped to node-to-node channels only** — MCP's `ask()`/
  `check_result()`, and the peer email channel. It deliberately does
  **not** apply to `transports/paul_email_transport.py` — a human's own
  inbox should never show a raw `--safehouse-meta--` JSON block at the
  bottom of a readable reply. An earlier draft of this mechanism
  claimed that coverage; it was reverted before shipping, on purpose,
  and should stay that way unless a future change deliberately decides
  otherwise.
- Also deliberately **not** applied to fixed commands
  (`ping`/`status`/`help`/`run_action`) — there's no multi-turn
  conversation to thread for a liveness probe.

## 4. `send()` — one function to reach a peer, any transport

`core/outbound.py`'s `send(peer, tool_name, gmail_service=None,
**kwargs)` is what a Pair's `ask_peer()`/`email_peer()` context
functions (see `docs/AAG_AND_PAIRS.md`) ultimately call:

1. If the peer has a `tailscale_ip` configured, try MCP first
   (synchronous, richer — a real reply, not just "sent").
2. If that call fails for any reason (asleep, off-tailnet, Tailscale
   down), log a warning and **fall back to the encrypted email
   channel** automatically — this is what makes email's store-and-
   forward property a free fallback instead of a separately-built
   retry queue.
3. The reply from a successful MCP call is passed through
   `envelope.parse()` before being handed back to the caller —
   `parse()` degrades gracefully for an un-enveloped reply
   (`ping`/`status` are never wrapped), so this is safe to apply
   unconditionally regardless of which tool was called. (This matters:
   a real bug once let a raw envelope — the trailing JSON block meant
   for the *receiving* node's own threading — leak straight into a
   human-facing reply before this was fixed.)

**Known limitation**: the email fallback has no file-attachment
support at all. `send()` raises rather than silently sending a
file-less message and losing the attachment with no sign anything went
wrong.

## 5. The encrypted peer-email fallback

`transports/email_transport.py` + `transports/crypto.py` — the same
gzip-then-Fernet construction proven by the original Ted Protocol:
compress, then encrypt (encrypted bytes are high-entropy and gain
nothing from compressing after encryption). For a **registered peer**,
the subject and body of an email are never read — only the encrypted
attachment. A message that fails to decrypt (wrong key, corrupted or
tampered bytes) is **dropped silently, with no reply of any kind** —
deliberately, so this channel can never be turned into a decryption
oracle by probing it with garbage.

Each peer has its own symmetric key (`peers.json`'s
`fernet_key_path`), generated once (`scripts/generate_fernet_key.py`)
and handed to that peer out-of-band — never emailed, since you can't
bootstrap an encrypted channel by sending its own key over the channel
it unlocks.

Two jobs per poll cycle, since email can't block-and-wait the way MCP's
`ask()` does:

1. **ingest** — find new encrypted attachments from registered peers,
   decrypt, resolve fixed commands inline (same `core/dispatch.py`
   handlers as the MCP path), or enqueue everything else.
2. **deliver** — find this node's own completed queue rows that
   arrived via `'email'` and haven't been replied to yet, and send the
   reply (also Fernet-encrypted).

**A real lesson worth keeping, not just a historical footnote**: a
stay-alive turn is structurally required to produce a *non-empty*
reply for every message it handles (`queue_db.mark_done()` enforces
this for audit reasons). That's correct for a real message — but a
reply as thin as "Got it, no reply needed" is *still* a reply, and the
receiving peer's own node treats any inbound message as something to
acknowledge in turn. Two nodes doing this to each other produced a real
Ack/Ack ping-pong loop that ran for roughly 36 hours, accelerating
toward one exchange every two minutes, before it was caught. The fix
had to live in the transport, not in any one turn's reply phrasing:
`email_transport.py` now recognizes a bare acknowledgment-and-nothing-
else deterministically (a small closed set — "Ack", "Acknowledged",
"Noted", "Got it", etc.) and drops it silently at `ingest()` time,
before it ever reaches the queue or a spawned turn. Silence can't be
Acked, so this kills the loop unilaterally on one side regardless of
what the peer does.

## 6. Not the same as the Paul-facing channel

`transports/paul_email_transport.py` is a **different** thing, and the
two should never be confused: it's this node's own dedicated,
human-facing inbox — any sender, plain **unencrypted** threaded
replies, no wake-word or topic gating. The inbox itself is the trust
boundary here, not per-message filtering, matching the original
Safehouse's own `email_monitor.py` posture. It never carries the
node-to-node envelope (§3) and is not part of the peer network at all.

## 7. `peers.json`

```json
{
  "ted": {
    "tailscale_ip": "100.x.x.x",
    "mcp_port": 8765,
    "email_address": "ted@example.com",
    "fernet_key_path": "fernet_ted.txt",
    "can_send": true
  }
}
```

`can_send: false` marks a receive-only peer (e.g. one sharing another
peer's own outbound address) — not currently used to gate anything
directly; `email_transport.py`'s own ingest query already excludes
Paul's real mail by subject marker, which correctly handles a
receive-only peer's legitimate replies without a separate gate.

## 8. Known gaps

- No Twilio SMS transport between peers — SMS is Paul-facing only
  today (`transports/twilio_webhook.py`/`twilio_poll_loop.py`), not a
  peer-to-peer path.
- The email fallback's file-attachment gap (§4) is real, not
  theoretical — `ask_peer(..., file_path=...)` raises rather than
  silently dropping a file if MCP is down.
- No second encryption layer on the MCP path — revisit only if that's
  deliberately wanted on top of Tailscale's own WireGuard.
