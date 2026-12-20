Ask another safehouse_v2 node a natural-language question directly,
over Tailscale MCP (the primary, synchronous transport -- security
comes from Tailscale's own WireGuard layer and each node's hardcoded
peer addresses in peers.json, no extra app-level encryption on this
path). Takes two required arguments: `peer` (the target node's name
exactly as it appears as a key in this node's own peers.json, e.g.
"ted", "bill", "rufus") and `question` (the natural-language question
to ask). Returns the peer's own reply text directly.

Optionally takes a third argument, `file_path`, to attach a file (any
type -- read as raw bytes, not decoded as text) along with the
question. `file_path` must point to a real file somewhere within THIS
node's own directory tree (relative to its Projects repo root) --
resolving outside that tree, or a path that doesn't exist, raises an
error rather than silently sending nothing. There is no explicit size
limit enforced here; a very large file may simply fail at the MCP
transport layer rather than being rejected up front, so this hasn't
been tested past ordinary-sized files (a few MB).

This calls core/outbound.py's send(), which is also meant to fall back
automatically to the Fernet-encrypted peer email channel if the peer is
unreachable over MCP (asleep, off-tailnet, Tailscale down) -- same
secure-queued-message-from-a-named-peer shape as the existing Ted
Protocol channel. That fallback is not fully wired up yet on this path
(it needs a real authenticated Gmail client this Pair doesn't have
access to, and separately needs each peer's own fernet key file
actually present on disk, which is a known, separately-tracked gap) --
today this only succeeds while the named peer is reachable over
Tailscale MCP. An unreachable peer raises an error rather than silently
pretending to have asked. If `file_path` is given AND the peer is
unreachable over MCP, the file is NOT sent via the email fallback
either (that path has no attachment support at all) -- this raises a
clear error rather than silently dropping the file.

Optional fourth argument, `timeout_seconds` (default 180): how long to
wait for the peer's own reply before giving up and reporting "still
processing." A slower exchange -- most commonly a file attachment,
since the receiving node has to actually process it -- can need more
than the default. If this still returns "still processing (queue id
N) -- call check_result(N)," use the separate CheckPeerResult Pair
(same `peer`, plus that `queue_id`) to poll for the real answer rather
than assuming the request failed.
