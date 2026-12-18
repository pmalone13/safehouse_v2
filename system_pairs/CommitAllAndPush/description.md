Commit every change in one of this node's two allowed git directories
and push it to its own remote, on whatever branch is currently checked
out. Takes two arguments: `message` (the real, specific commit message
to use -- never a placeholder like "update") and `target`, either
`"private"` (this node's own private Projects repo -- the default) or
`"legacy"` (this node's pre-safehouse_v2 legacy repo, only if one is
configured for this node). If there is genuinely nothing to commit (a
clean working tree), does nothing and says so rather than failing.
Never creates or switches branches. These are the ONLY two directories
this Pair will ever touch -- never the shared safehouse_v2 runtime, and
never any arbitrary caller-supplied path.
