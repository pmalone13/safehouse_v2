"""Per-node local configuration -- loaded once from node_config.json and
peers.json, both gitignored files sitting at this repo's own root (one
real copy per clone/instance, never shared or synced). See
node_config.example.json / peers.example.json for the schema each
node's real files must follow.

This is deliberately the ONLY place a node's identity/capabilities/
peer list come from -- every other module reads through here rather
than hardcoding a node name or address, so the same code runs on Bill,
Ted, Rufus, or the phone with no source changes, just a different
local config file.
"""
import json
from dataclasses import dataclass
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
CONFIG_PATH = REPO_ROOT / "node_config.json"
PEERS_PATH = REPO_ROOT / "peers.json"

# Google Drive access, added 2026-12-27 per the design proposal filed at
# projects/safehouseV2Design/drive_access_proposal.md (origin: queue id
# 1603, Ted relaying Paul's ask). Deliberately its own three-valued
# field rather than a boolean entry in core/capabilities.py's
# CAPABILITIES set -- same reasoning already applied to gmail_account/
# gmail_client_secret_path/gmail_token_path sitting outside that set:
# this needs its own credential-path fields alongside the access level,
# and folding a three-valued feature into a strictly-boolean set would
# split its real state across two places with no single source of
# truth. "none" (absent/default) = zero behavior change, matching every
# other "feature absent until configured" field in this file.
DRIVE_ACCESS_LEVELS = {"none", "read", "read_write"}


@dataclass
class NodeConfig:
    node_name: str
    projects_dir: Path
    capabilities: set
    tailscale_ip: str
    mcp_port: int
    webapp_port: int
    log_server_host: str
    log_server_port: int
    gmail_account: str | None
    gmail_client_secret_path: Path | None
    gmail_token_path: Path | None
    paul_email_ingest_query: str
    paul_email_ingest_mode: str
    paul_email_source_label: str | None
    paul_email_processed_label: str | None
    aag_authorized_approvers: set
    aag_notify_address: str | None
    aag_scheduler_poll_seconds: int
    twilio_keys_path: Path | None
    twilio_config_path: Path | None
    twilio_auth_token_path: Path
    twilio_webhook_port: int | None
    twilio_webhook_url: str | None
    twilio_allowed_sender_digits: str | None
    legacy_queue_db_path: Path | None
    legacy_project_dir: Path | None
    email_routing_mode_path: Path
    peer_email_processed_label: str | None
    drive_access: str
    drive_client_secret_path: Path | None
    drive_token_path: Path | None
    drive_account: str | None
    photo_inbox_dir: Path


def load_config(path: Path = CONFIG_PATH) -> NodeConfig:
    if not path.exists():
        raise FileNotFoundError(
            f"{path} not found -- copy node_config.example.json to "
            f"node_config.json next to this repo and fill in this node's "
            f"real settings before running anything."
        )
    raw = json.loads(path.read_text(encoding="utf-8"))
    _drive_access = raw.get("drive_access", "none") or "none"
    if _drive_access not in DRIVE_ACCESS_LEVELS:
        raise ValueError(
            f"node_config.json drive_access={raw.get('drive_access')!r} is not one of "
            f"{sorted(DRIVE_ACCESS_LEVELS)}"
        )
    return NodeConfig(
        node_name=raw["node_name"],
        projects_dir=(REPO_ROOT / raw["projects_dir"]).resolve(),
        capabilities=set(raw.get("capabilities", [])),
        tailscale_ip=raw["tailscale_ip"],
        mcp_port=raw.get("mcp_port", 8765),
        # Node companion webapp (read-only status/AAG/queue/logs view) --
        # tailnet-bound same as mcp_port, no separate port config needed
        # per node beyond this since nothing else on the box competes
        # for it.
        webapp_port=raw.get("webapp_port", 8766),
        log_server_host=raw.get("log_server_host", "127.0.0.1"),
        log_server_port=raw.get("log_server_port", 9020),
        gmail_account=raw.get("gmail_account"),
        gmail_client_secret_path=(
            REPO_ROOT / raw["gmail_client_secret_path"]
        ) if raw.get("gmail_client_secret_path") else None,
        gmail_token_path=(
            REPO_ROOT / raw["gmail_token_path"]
        ) if raw.get("gmail_token_path") else None,
        paul_email_ingest_query=raw.get("paul_email_ingest_query", "in:inbox"),
        # "poll" (default) = this node polls Gmail for inbound itself,
        # correct for a genuinely dedicated account. "disabled" = a
        # sibling production process on the SAME machine is the sole
        # poller of a SHARED account and hands matching mail off via a
        # direct local queue_db write instead (see bayhouse's
        # stub_handoff.py for the production-side half of this) -- this
        # node's own ingest() loop must not also poll, or the two would
        # race/double-process the same inbox. deliver_pending_replies()
        # is unaffected either way -- it never polls, just sends, so
        # there's nothing to race.
        paul_email_ingest_mode=raw.get("paul_email_ingest_mode", "poll"),
        # Gmail LABEL HANDOFF, added 2026-12-13 -- see
        # transports/paul_email_transport.py's own comment above
        # _move_to_processed() for the full design. Both None/absent
        # (default) = this node doesn't use label-based routing/marking
        # at all, same as a dedicated single-purpose account. Set only
        # paul_email_processed_label for an add-only "mark processed"
        # node (e.g. Bill's "billinbox/done"); set BOTH for a real
        # move-on-processed node (e.g. Ted's "tedinbox" ->
        # "tedinbox/done").
        paul_email_source_label=raw.get("paul_email_source_label"),
        paul_email_processed_label=raw.get("paul_email_processed_label"),
        # The hard, code-level enforcement point for "who is allowed to
        # certify/publish an AAG entry" -- deliberately a plain config
        # list checked inside scripts/aag_cli.py's publish command
        # itself, never something a spawned conversational turn is
        # merely instructed (via its own prompt) to respect. A prompt
        # telling the LLM "only publish if the sender is approved" is
        # not a security boundary on its own; this is.
        aag_authorized_approvers=set(raw.get("aag_authorized_approvers", [])),
        aag_notify_address=raw.get("aag_notify_address"),
        aag_scheduler_poll_seconds=raw.get("aag_scheduler_poll_seconds", 30),
        # Twilio send credentials -- unlike gmail_*_path above, these
        # default to $HOME/.keys/..., NOT a repo-relative path. Matches
        # legacy Ted's own twilio_client.py convention exactly (never
        # even in the repo's sibling tree, only under the account's own
        # home directory) -- deliberately NOT changed here, since that's
        # a real, already-reviewed security posture for this specific
        # credential, not an arbitrary inconsistency to "fix." An
        # explicit path in node_config.json still overrides it.
        twilio_keys_path=(
            Path(raw["twilio_keys_path"]) if raw.get("twilio_keys_path")
            else Path.home() / ".keys" / "twilioKeys"
        ),
        twilio_config_path=(
            Path(raw["twilio_config_path"]) if raw.get("twilio_config_path")
            else Path.home() / ".keys" / "twilioConfig"
        ),
        # The classic Account Auth Token (NOT the API Key/Secret pair
        # above -- a different credential) used only to verify Twilio's
        # own webhook signature on an INBOUND request. Same
        # $HOME/.keys/... convention and reasoning as twilio_keys_path.
        twilio_auth_token_path=(
            Path(raw["twilio_auth_token_path"]) if raw.get("twilio_auth_token_path")
            else Path.home() / ".keys" / "twilioAuthToken"
        ),
        # Twilio INBOUND webhook -- the one piece this repo's own
        # CLAUDE.md flagged as "deliberately NOT built," pending Paul
        # making the public-facing security-model decision himself. All
        # three of these must be set for transports/twilio_webhook.py to
        # bind at all (see its own main()) -- absent-by-default is the
        # safe posture for the one genuinely public-facing surface in
        # this whole architecture, same "feature absent until
        # configured" convention as legacy_queue_db_path below.
        #   twilio_webhook_port: local port this node's webhook listens
        #     on (127.0.0.1 only -- reached via a reverse proxy, same
        #     binding convention as legacy Ted's own gunicorn webhook).
        #   twilio_webhook_url: the exact public URL actually registered
        #     with Twilio (e.g. "https://idealfed.com/twilio/inbound-sms")
        #     -- used for signature verification, never derived from
        #     request headers, so no proxy-header trust is needed.
        #   twilio_allowed_sender_digits: Paul's own number, digits only
        #     -- the sender allowlist. No default: an unconfigured node
        #     must never guess whose texts to trust.
        twilio_webhook_port=raw.get("twilio_webhook_port"),
        twilio_webhook_url=raw.get("twilio_webhook_url"),
        twilio_allowed_sender_digits=raw.get("twilio_allowed_sender_digits"),
        # Both None/absent = this node isn't relaying to a legacy
        # transactor at all (core/legacy_relay.py's caller must check
        # for None and skip relay logic entirely, same "feature absent
        # until configured" posture as the Gmail/Twilio fields above).
        # Absolute path, NOT resolved relative to REPO_ROOT -- this
        # points at a DIFFERENT repo's own queue.db on the same machine.
        legacy_queue_db_path=(
            Path(raw["legacy_queue_db_path"]) if raw.get("legacy_queue_db_path") else None
        ),
        # A THIRD cold-start orientation file, added 2026-12-12 per
        # Paul's direct instruction (originally hand-written into
        # Bill's own projects/CLAUDE.md, generalized here into real
        # config so every node gets it the same way): this node's own
        # pre-safehouse_v2 legacy repo, if one still exists on this
        # machine -- e.g. Ted's old `/home/ubuntu/safehouse`, Bill's
        # old bayhouse checkout. None/absent = feature off, same
        # "feature absent until configured" posture as
        # legacy_queue_db_path right above -- fully backward
        # compatible, no behavior change for an already-migrated node
        # with nothing left to point at. Absolute path, NOT resolved
        # relative to REPO_ROOT, same reasoning as legacy_queue_db_path:
        # this points at a DIFFERENT repo on the same machine.
        legacy_project_dir=(
            Path(raw["legacy_project_dir"]) if raw.get("legacy_project_dir") else None
        ),
        # Read fresh on every poll by core.legacy_relay.email_routing_mode()
        # -- never cached here or anywhere else, so Paul can flip modes
        # with a single SSH'd `echo`, no restart, no deploy.
        email_routing_mode_path=(
            Path(raw["email_routing_mode_path"]) if raw.get("email_routing_mode_path")
            else REPO_ROOT / ".email_routing_mode"
        ),
        # Added 2026-12-26 for transports/email_transport.py's own
        # post-ingest archiving -- the node-to-node peer channel never
        # removed a processed message from Inbox or marked it any way,
        # unlike paul_email_transport.py's own _move_to_processed(), so
        # every encrypted peer .bin email just piled up in Inbox forever.
        # Defaults to the literal "safehousepeer" (NOT None/off like
        # paul_email_processed_label above) per Paul's own plan: one
        # shared label name, created by hand in every node's Gmail
        # account, needing no per-node node_config.json edit to turn on.
        # google_client.get_label_id() is lookup-only (never creates a
        # label), so a node whose account doesn't have this label yet
        # just no-ops until Paul creates it there too -- same "feature
        # absent until the label actually exists" posture already used
        # for paul_email_source_label/paul_email_processed_label.
        peer_email_processed_label=raw.get("peer_email_processed_label", "safehousepeer"),
        # Google Drive, added 2026-12-27 -- see DRIVE_ACCESS_LEVELS above
        # for the full reasoning. Validated here, at load time, rather
        # than left to fail confusingly deep inside transports/
        # drive_client.py the first time something reads this field --
        # a typo'd value (e.g. "readwrite" instead of "read_write") must
        # surface immediately as a config error, not as a silently
        # downgraded "none". drive_client_secret_path/drive_token_path
        # follow the exact same optional, repo-relative "feature absent
        # until configured" pattern as gmail_client_secret_path/
        # gmail_token_path right above. drive_account is Paul's own
        # account being accessed (e.g. "pmalone13@gmail.com"), NOT this
        # node's own Gmail identity -- logging/documentation only, never
        # read by drive_client.py itself, same role gmail_account plays
        # relative to the OAuth files that actually drive authentication.
        drive_access=_drive_access,
        drive_client_secret_path=(
            REPO_ROOT / raw["drive_client_secret_path"]
        ) if raw.get("drive_client_secret_path") else None,
        drive_token_path=(
            REPO_ROOT / raw["drive_token_path"]
        ) if raw.get("drive_token_path") else None,
        drive_account=raw.get("drive_account"),
        # Picture-only MCP ask() hook, added 2027-01-01 (queue id 1741,
        # Rufus/Paul's ask, reviewed in projects/safehouseV2Design/
        # photo_inbox_proposal.md). Unlike every other optional field
        # above, this one is NOT "absent by default" -- Paul's own
        # framing was that he wants the option of sending pictures to
        # any node (Ted, Rufus, Bill alike) via the camera/SafeHouse-app
        # tool, so every node gets a real, working default without
        # needing its own node_config.json touched. "data/photos" (a
        # sibling of projects_dir, same REPO_ROOT-relative resolution)
        # is deliberately NOT under received_files/ -- that directory is
        # gitignored the same way (no directory literally named "data"
        # is covered by any of this repo's own !-unignore rules, so
        # nothing under it is ever tracked regardless of extension),
        # but semantically this is a different kind of folder: one
        # meant to be browsed/tailed live by Paul or the node's own
        # human, not an internal audit-trail store like received_files/.
        # Override per node (e.g. a different drive/mount) by setting
        # "photo_inbox_dir" in that node's own node_config.json.
        photo_inbox_dir=(REPO_ROOT / raw.get("photo_inbox_dir", "data/photos")).resolve(),
    )


@dataclass
class Peer:
    name: str
    tailscale_ip: str | None
    mcp_port: int
    email_address: str | None
    fernet_key_path: Path | None  # this peer's own key, for the email transport only
    # Added 2026-12-26 per Paul's own distinction (Rufus never
    # proactively originates a peer email, since he shares Paul's own
    # pmalone13@gmail.com address) -- NOT currently used to gate
    # anything in email_transport.py. It originally made ingest() skip
    # scanning this peer's address entirely, which seemed right but
    # turned out to be wrong: a real, Fernet-decryptable REPLY from
    # Rufus's own node (responding to something Bill sent him) got
    # misrouted into the Paul-facing channel instead, since the gate
    # never even looked for it. ingest()'s own query now excludes
    # Paul's real mail by subject marker instead (see
    # google_client.PEER_EMAIL_SUBJECT), which correctly handles a
    # receive-only peer's legitimate replies too -- this field is kept
    # as documentation of that distinction, not as an active gate.
    can_send: bool = True


def load_peers(path: Path = PEERS_PATH) -> dict[str, Peer]:
    if not path.exists():
        return {}
    raw = json.loads(path.read_text(encoding="utf-8"))
    peers = {}
    for name, p in raw.items():
        peers[name] = Peer(
            name=name,
            tailscale_ip=p.get("tailscale_ip"),
            mcp_port=p.get("mcp_port", 8765),
            email_address=p.get("email_address"),
            fernet_key_path=(REPO_ROOT / p["fernet_key_path"]) if p.get("fernet_key_path") else None,
            can_send=p.get("can_send", True),
        )
    return peers
