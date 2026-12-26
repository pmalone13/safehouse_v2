Originate a brand-new email -- to Paul, or to another safehouse_v2 node
-- with zero or more real file attachments. This is the piece that was
missing entirely: notify() can only ever reach one fixed address with
no attachment support, and ask_peer()'s own email fallback only fires
automatically when a peer is unreachable over MCP, never on request.
EmailPeer is the first way to just send an email, on demand, from any
node.

Takes two required arguments: `peer` (the target, either the literal
string "paul" to reach Paul at this node's own configured
`aag_notify_address`, or another node's name exactly as it appears as a
key in this node's own peers.json, e.g. "ted", "bill", "rufus") and
`message` (the plain-text message body).

Optional third argument, `attachment_paths` -- a list of file paths, each
resolved relative to (and required to stay within) this node's own
Projects repo root, same trust boundary already enforced for
ask_peer()'s own `file_path`. Each path is read as raw bytes and sent as
its own real attachment. A path that resolves outside this node's own
directory tree, or that doesn't exist, raises an error rather than
silently sending the message without it.

Optional fourth argument, `subject` -- only meaningful when `peer` is
"paul" (defaults to "Message from <this node's name>" if omitted); a
node-to-node email to a real peer has no visible subject at all, since
its whole content (including this function's own `message` argument)
travels gzip-then-Fernet-encrypted inside the attachment, never in the
plaintext subject/body Gmail itself sees.

Behavior differs by target, since these are two genuinely different
channels:
  - `peer="paul"`: sends a plain, readable email -- this node's own
    Gmail account is both the sender and (implicitly) the one Paul
    already reads replies from on every other channel. Requires this
    node's `aag_notify_address` to be configured; raises a clear error
    if it isn't.
  - any other `peer`: sends a gzip-then-Fernet-encrypted email over the
    SAME node-to-node peer-email channel transports/email_transport.py's
    ingest()/deliver_pending_replies() already use for replies -- this
    is the missing "originate a new one" counterpart to those two.
    Requires that peer to have both `email_address` and
    `fernet_key_path` configured in this node's own peers.json (not
    every peer does yet -- check with `list`/`status` style
    introspection, or just try it and read the error, before assuming
    it will work for a given peer name).

This never goes over Tailscale MCP at all, unlike AskPeer -- it is
unconditionally async (store-and-forward, no reply waited for) and
always uses email, even if the target peer is reachable over MCP right
now. Use AskPeer instead for anything that wants a synchronous answer;
use EmailPeer specifically when email -- its attachment support, or its
store-and-forward delivery to someone not currently online -- is what's
actually wanted.
