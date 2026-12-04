"""The actual (tiny, deterministic, zero-Claude) handlers for each
fixed command -- shared by every transport so 'ping' means the same
thing over email and over MCP. Deliberately never touches the queue
and never spawns anything: that's the whole point of a fixed command.
"""
import json

from core import actions
from core.logging_setup import get_logger

log = get_logger("core.dispatch")


def handle(command: str, arg: str | None, node_name: str) -> str:
    if command == "ping":
        result = "pong"
    elif command == "status":
        result = json.dumps({"node": node_name, "status": "ok", "actions": actions.list_actions()})
    elif command == "help":
        result = "Fixed commands: ping, status, help, run_action <name>. Anything else is a free-form ask()."
    elif command == "run_action":
        try:
            result = json.dumps({"action": arg, "result": actions.run(arg)})
        except KeyError as exc:
            result = f"error: {exc}"
    else:
        raise ValueError(f"unhandled fixed command: {command!r}")
    log.info("fixed command %r (arg=%r) -> %r", command, arg, result)
    return result
