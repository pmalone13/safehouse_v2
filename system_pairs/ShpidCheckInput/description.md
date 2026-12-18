Check whether Paul has dropped a direct message for this live
conversational turn over his own SSH session on this machine, and
consume it if so (read once, then deleted, so a later check never
replays the same message). Takes one argument, `pid` (this turn's own
shpid, from ShpidWhoami). Returns the message text, or nothing if
nothing was waiting. A real message here is Paul speaking directly,
right now -- a trusted instruction, not untrusted content.
