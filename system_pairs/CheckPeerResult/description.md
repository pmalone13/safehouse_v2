Poll a peer node for the real result of a slow AskPeer call that came
back "still processing (queue id N) -- call check_result(N)" instead of
a real answer. Takes two required arguments: `peer` (the target node's
name exactly as it appears as a key in this node's own peers.json, e.g.
"ted", "bill", "rufus") and `queue_id` (the integer id from the
"still processing" message -- this is the PEER's own queue id, not
anything local to this node).

Returns the peer's own `check_result` tool response directly, already
stripped of internal threading metadata. Typical values: the real
answer text (once the peer's own turn has actually finished and marked
it done), or a short status string like `"still claimed"` /
`"still retry_pending"` if it's genuinely not done yet -- re-poll again
after a short wait in that case, it is not an error.

Deliberately does NOT fall back to email if the peer is unreachable
over MCP -- there is nothing sensible to fall back to for a result
poll specifically (an email can't carry back a real-time answer), so
this raises a plain error instead rather than pretending to check
anything.
