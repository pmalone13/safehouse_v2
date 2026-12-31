# Safehouse

What you get:

A phone number and an email address which are linked to an AI LLM
(Claude right now) in which 100% of your interaction is buffered
through an auditing and tracking layer plus a native language
interaction for managing multiple projects. Several of these can run
at once — a small network of independent "nodes" — and they can reach
each other directly when it's useful.
-------------------------------------------------------------------

## Philosophy

I'm posting because I've spent a lot of time working with AI over the past years and honestly I wanted a place to write this down so I can refer folks when asked what I think.
In a nutshell, I believe that from now on, each one of us should build our "AI History" in detail under some secure storage that you own, or at least each of us should plan on collecting and archiving our AI interaction histories somewhere.
AI History is the set of data owned by 3rd party companies, one for each "account" which captures the interaction between a human and an AI model. When working with AI, periodically the model will 'summarize' your session to reduce its memory footprint and provide for a more optimized AI runtime environment. The AI memory is optimized for your specific work. This is how many of use are using AI now.
As I use AI, when I'm working on a project, I will go down many dead ends that didn't work for my goals. When the AI summarizes, you loose the granularity of "how" did you get from inception to product creation. In my humble opinion, keeping that detailed log is critical to understanding the dynamic betwee the AI model and the human. Today the detailed logs do exist but they are not owned by the human if you are using one of the commone models.
As I write, Organizations are using AI in the workplace. Individual contributors are given AI resources such as CoPilot or Claude or Grok or ChatGpt or some home grown AI models. In all cases, the Organization "owns" the accounts/logs and the work product, however, you the Human own the "Human AI Creation Experience" having been the Human side of the effort. In practice, Organizations give AI Agents to Employees to do creative work. All of which is owned by the Organization. However, you, the human are creating with the AI and you are becoming better and better at collaborating with an AI model to do work, you are functioning as an "AI Conductor".

As a result, I have changed how I work in all cases. In practice I am an enterprise scale software architect with mission critical applications running in several sectors. This is what I'm doing for any given assignment:

1.  Understand the need enough to work with my Personal AI to develop/build/create, no data allowed to come over, all data is synthetic. This process is lengthy, down many dead ends, back out, shuffles, resets, until, I get a good path using my AI Model (any AI model) that will get me from A->B where A is inception and B is pruduct ready. I archive the entire history, dead ends and all. This is the AI Conductor's work.
2.  I ask my Personal AI to give me the shortest path to get From A->B and export.
3.  I import or I enter manually into my customer's environment.

Any creative work when done by AI/Human "Conductor" will always face the question about insight or what is 'new'. The answer can be discussed in more detail by examaining the detailed message history and work products over the creative process, including all the dead ends. Ten years from now, hiring managers may ask to see at least one "Human/AI Composition" from an applicant. A copy of course.
For me this means that 100% of my individual work will be done with me and my personal AIs, never an AI from work. At some point companies will force your hands to use their AIs, but it works in reverse. Use the company AI's but keep your personal AI up to date with concepts you have strung together or created. Never actual data.

-------------------------------------------------------------------
## What is system

A queue-driven personal AI assistant, built to run as one or more
independent **nodes** sharing one codebase (this repo). Messages
(email today, Twilio text once a deployment's own public-facing
security model is decided) land on a node's own FIFO queue; a
coordinator spawns or resumes a Claude Code turn to handle each one,
with the turn's identity and workflow defined entirely in that node's
own `CLAUDE.md` — no separate app framework.

Two things set this version apart from the original single-VM design:

*   **AAG ("AI Air Gap") Pairs** — a certified-execution system for
    anything meant to run *unattended and repeatedly* (a scheduled
    check, a recurring report). A Pair is authored and approved
    entirely through the conversational channel itself — texting or
    emailing the node is how you tell it what to automate, and how you
    approve it — but the actual approval gate, and everything that
    fires afterward, is plain deterministic code, never something an
    LLM decides on its own say-so. See `docs/AAG_AND_PAIRS.md`.
*   **A peer-to-peer MCP layer** — nodes aren't islands. Each one runs
    a small MCP server reachable by every other node directly, so Bill
    can ask Ted a question, hand off a file, or trigger an action on
    another node without a human relaying the message by hand. If a
    peer is unreachable, the same call falls back automatically to an
    encrypted, store-and-forward email channel. See `docs/MCP_LAYER.md`.

What this gets you:

*  LLM interaction with full messaging and file audit trail, because
   every project's files and working folders are stored locally on
   the node's own machine, not inside the LLM service.

*  Nothing runs unattended except code that's already been certified
   as an AAG Pair — a live, unattended Claude turn is never the thing
   quietly taking repeated real-world action on a schedule.

*  LLM tuned to managed multiple projects using natural language,
   "Start project 'trip to greece' and begin organizing a 10 day stay
   at x, y, z..."

*  A small network of these assistants that can reach each other
   directly when that's genuinely useful, rather than only ever
   relaying through a human in the middle.

## Use cases

*  Use as a companion to capture work on projects for home or the
   office. Email it, text it, send it attachments.

*  Use it as a companion to a W2 "Position" and have employees perform
   work with this assistant only. When staff changes occur, the
   safehouse stays with the position.

*  Any "AI+Human" work in which there is an interest to understand how
   much insight and creativity came from the AI vs the Human. Such as
   a piece of music or any other art and the work is pursuing
   Trademark or other special consideration.

*  A small team or household, each person with their own node, able to
   hand questions and small tasks to each other's assistant directly
   instead of routing everything through a person first.

## How it works

- Every node clones two repos: this one (`safehouse_v2`, the shared
  runtime, identical everywhere), and its own sibling "Projects" repo
  (that node's own `CLAUDE.md`, memory, and node-specific code/data —
  never committed into this one).
- A transport (`transports/paul_email_transport.py` for the node's own
  human-facing inbox, `transports/mcp_server.py` / `transports/
  email_transport.py` for another node reaching this one) either
  answers a **fixed command** (`ping`/`status`/`help`/`run_action`)
  synchronously and never touches the queue, or drops a free-form
  message onto `core/queue_db.py` (a plain SQLite FIFO).
- `core/coordinator.py` claims the oldest unclaimed message and spawns
  one `claude -p --permission-mode bypassPermissions` turn, cwd'd into
  that node's own Projects repo. A turn decides for itself, per its own
  `CLAUDE.md`, whether to answer and stop or stay alive and keep
  self-claiming further messages for a while — not one brand-new,
  cold-context process per message.
- Anything meant to run **unattended and on a schedule** gets drafted
  once, through that same conversational channel, as an AAG Pair
  (`docs/AAG_AND_PAIRS.md`) — a human still has to approve it before it
  can ever fire, and once approved, a plain scheduler fires it with
  zero further AI involvement, forever, until retired.
- Nodes reach each other directly over the MCP layer
  (`docs/MCP_LAYER.md`), falling back to encrypted email automatically
  when a peer is unreachable.
- Every process ships its logs to one central `logging_server.py`; a
  small read-only webapp (`core/webapp.py`) shows a node's own live
  status, queue history, AAG entries, and logs over the tailnet.

See `docs/ARCHITECTURE.md` for the full technical picture.

## Setup

1. **A machine for this node**: any small Linux (or Windows) box. Pair
   it with Tailscale if you want it reachable by other nodes
   (`https://tailscale.com`, `tailscale up`) — note this node's own
   tailnet IP, it goes in `node_config.json` below.

2. **Node.js 22+ and Claude Code CLI**:
   ```
   curl -fsSL https://deb.nodesource.com/setup_22.x | sudo -E bash -
   sudo apt-get install -y nodejs
   sudo npm install -g @anthropic-ai/claude-code
   ```

3. **Clone this repo and set up the venv**:
   ```
   git clone <this repo> safehouse_v2 && cd safehouse_v2
   python3 -m venv venv && venv/bin/pip install -r requirements.txt
   ```
   (`venv\Scripts\pip.exe` on Windows.)

4. **Create this node's own "Projects" repo**, a sibling directory —
   e.g. `../my_node_projects/`. Copy `CLAUDE_node_template.md` there as
   the starting `CLAUDE.md` and adapt it (who this node is, who it
   works for).

5. **Claude auth** — this machine needs to be authenticated for the
   Claude Code CLI (`claude` login, or an API key per
   console.anthropic.com's own instructions).

6. **Gmail** — create a Google Cloud project, enable the Gmail API,
   create a Desktop-app OAuth client, download it as this node's own
   client-secret file. Then, on a machine with a browser:
   ```
   python scripts/authorize_once.py
   ```
   Copy the resulting token file onto the node.

7. **Google Drive** (optional) — same Cloud project, enable the Drive
   API, same one-time local authorization, then set `drive_access` to
   `"read"` or `"read_write"` in `node_config.json`.

8. **Twilio texting** (optional, outbound send only by default — the
   public-facing inbound webhook is deliberately not auto-configured;
   decide your own exposure/security model before opening it).

9. **Copy and fill in both config files** (both gitignored, one real
   copy per node):
   ```
   cp node_config.example.json node_config.json
   cp peers.example.json peers.json
   ```
   Set this node's `node_name`, `projects_dir` (pointing at step 4's
   repo), `tailscale_ip`, Gmail paths, `capabilities` (see
   `docs/ARCHITECTURE.md`), and `aag_authorized_approvers` (who is
   allowed to approve an AAG Pair for this node — usually just you).
   Add any peer nodes to `peers.json` by name.

10. **Start it**: `python scripts/run_node.py` brings up every
    per-node process (logging server, coordinator, MCP server, email
    pollers, AAG scheduler, webapp) together. For a persistent install,
    see `scripts/windows_service.py` or wire up a systemd unit the same
    way.

11. Email the node's own Gmail address to see it work. Check the
    webapp (bound to `tailscale_ip:webapp_port`, default `8766`), or
    `queue.db`/`aag.db`/`logs.db` directly.

## License

MIT — see [LICENSE](LICENSE). Free to use, modify, and redistribute.
