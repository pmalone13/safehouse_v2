Claim the oldest unclaimed message on this node's own queue, so a live
conversational turn can self-claim and handle it during its STAY-ALIVE
PROTOCOL loop instead of waiting for a fresh spawn. Takes one argument,
`claimed_by` -- a short label identifying who/what is claiming it (e.g.
this node's own name). Returns the claimed message as-is, or nothing if
the queue was actually empty by the time this ran (a `has_pending` check
can race with another claimer in theory).
