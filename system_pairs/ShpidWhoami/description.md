Find this live conversational turn's own real OS process id -- the
same pid Paul would see running tasklist/Get-Process/ps on this
machine, by walking up this call's own process ancestry until it finds
the actual `claude` process hosting the turn. Takes no arguments. A
turn needs this once, at the start of its SHPID PROTOCOL usage, to know
which shpid file is its own.
