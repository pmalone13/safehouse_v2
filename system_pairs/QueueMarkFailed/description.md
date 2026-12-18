Mark one of this node's own queue messages as failed -- used when a
message genuinely cannot be handled. Takes two arguments: `id` (the
message's own queue id) and `reason` (a short explanation, may be
empty). Terminal: a failed message is not automatically retried.
