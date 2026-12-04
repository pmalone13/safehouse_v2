"""Shared fixed-command grammar -- used identically by every inbound
transport (email, MCP) so the same message means the same thing
regardless of how it arrived. Anything that doesn't parse here is
free-form and goes to ask() instead.
"""

FIXED_COMMANDS = {"ping", "status", "help"}


def parse(text: str) -> tuple[str, str | None] | None:
    """Returns (command, arg) for a recognized fixed command, else None."""
    first_line = text.strip().splitlines()[0] if text.strip() else ""
    parts = first_line.split()
    if not parts:
        return None
    word = parts[0].lower()
    if word in FIXED_COMMANDS:
        return (word, None)
    if word == "run_action" and len(parts) >= 2:
        return ("run_action", parts[1])
    return None
