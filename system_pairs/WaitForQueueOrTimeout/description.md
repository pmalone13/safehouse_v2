Wait for new work to show up on this node's own queue, up to a bounded
amount of time, so a live conversational turn doesn't have to poll in a
tight loop or sit in a single very-long-running Bash call. Takes one
argument, `max_seconds` -- how long to wait this one time -- but ALWAYS
caps the actual wait at 240 seconds (4 minutes) regardless of what's
requested, so a single call can never block indefinitely. Returns
whether something was found before the wait ended, and how long it
actually waited. A turn wanting to wait longer than 4 minutes total
calls this repeatedly, checking its own remaining time budget between
calls -- which also gives Paul a natural way to tell the turn is still
alive and working, since each call is a fresh opportunity to log a
heartbeat.
