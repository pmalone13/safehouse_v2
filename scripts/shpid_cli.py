"""An out-of-band side channel between a live, spawned conversational
turn (core/coordinator.py's stay-alive `claude -p` process) and anyone
with a shell on this machine -- Paul, over an SSH session, in
particular. The message queue (queue_db.py/queue_cli.py) only reaches a
turn through whatever transport originated a message (email, MCP
`ask()`); there's no transport-level way to interrupt or even just
observe a turn that's already mid-session. This CLI is the only
sanctioned way to touch `shpids/` -- same "the CLI is the only mutation
path" precedent as queue_cli.py/aag_cli.py's own relationship to their
databases.

Commands:
  whoami                          prints this turn's own real OS pid
  log <pid> <message>             appends one timestamped line to this
                                   pid's own running activity file
  check_input <pid>               reads+consumes a pending operator
                                   message for this pid, if any
  cleanup <pid>                   deletes this pid's own activity file
                                   (the turn's last act before exiting)

See CLAUDE_node_template.md's SHPID PROTOCOL section for how a
spawned turn is expected to use these four commands.

A thin CLI wrapper, 2026-12-18 -- the actual mechanics now live in
core/shpid.py (a plain importable module) so core/aag_sandbox.py can
call them directly as a ShpidWhoami/ShpidLog/ShpidCheckInput/
ShpidCleanup system Pair, without a second CLI subprocess on top of
whatever already invoked it. This file's own CLI interface/behavior is
unchanged by that refactor.
"""
import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from core import shpid


def cmd_whoami(args) -> int:
    print(shpid.whoami())
    return 0


def cmd_log(args) -> int:
    shpid.log(args.pid, args.message)
    return 0


def cmd_check_input(args) -> int:
    message = shpid.check_input(args.pid)
    print(json.dumps({"message": message} if message is not None else None))
    return 0


def cmd_cleanup(args) -> int:
    removed = shpid.cleanup(args.pid)
    if removed:
        print(f"shpid {args.pid}: activity file removed.")
    else:
        print(f"shpid {args.pid}: activity file already absent, nothing to remove.")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)

    p_whoami = sub.add_parser("whoami")
    p_whoami.set_defaults(func=cmd_whoami)

    p_log = sub.add_parser("log")
    p_log.add_argument("pid", type=int)
    p_log.add_argument("message")
    p_log.set_defaults(func=cmd_log)

    p_check_input = sub.add_parser("check_input")
    p_check_input.add_argument("pid", type=int)
    p_check_input.set_defaults(func=cmd_check_input)

    p_cleanup = sub.add_parser("cleanup")
    p_cleanup.add_argument("pid", type=int)
    p_cleanup.set_defaults(func=cmd_cleanup)

    args = parser.parse_args()
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
