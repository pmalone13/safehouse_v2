Check whether this node's own message queue has any unclaimed message
waiting. Takes no arguments. Returns whether anything is pending, for a
live conversational turn deciding whether to self-claim more work during
its STAY-ALIVE PROTOCOL wait step.
