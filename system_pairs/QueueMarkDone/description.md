Mark one of this node's own queue messages as done, delivering the real
reply text back to whoever is waiting on it (e.g. an MCP `ask()` caller
blocked on this exact message). Takes two arguments: `id` (the message's
own queue id) and `reply` (the actual answer text). This is the ONLY
thing that actually delivers an answer back to whoever asked -- a live
conversational turn must call this for every message it handles, its own
originating one included.
