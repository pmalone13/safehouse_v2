Remove this live conversational turn's own running activity log file,
as its last act before it actually exits -- a stale file left behind
would wrongly tell Paul this turn is still alive and working. Takes one
argument, `pid` (this turn's own shpid, from ShpidWhoami).
