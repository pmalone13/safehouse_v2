Ask another safehouse_v2 node a natural-language question directly,
over Tailscale MCP (the primary, synchronous transport -- security
comes from Tailscale's own WireGuard layer and each node's hardcoded
peer addresses in peers.json, no extra app-level encryption on this
path). Takes two arguments: `peer` (the target node's name exactly as
it appears as a key in this node's own peers.json, e.g. "ted", "bill",
"rufus") and `question` (the natural-language question to ask).
Returns the peer's own reply text directly.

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
pretending to have asked.
