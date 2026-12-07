"""The CLI a spawned, stay-alive conversational turn invokes (via its
own Bash tool) to self-claim further queued messages without a fresh
`core/coordinator.py` spawn for each one -- same "the CLI is the only
sanctioned mutation path" precedent as scripts/aag_cli.py's relationship
to aag.db, applied here to queue.db instead.

Commands:
  has_pending
  claim_next --claimed-by NAME
  mark_done <id> --reply-file PATH
  mark_failed <id> [--reason TEXT]

`claim_next`/`has_pending` print JSON; `mark_done`/`mark_failed` print a
short human-readable confirmation line. Reply text goes through a file
(--reply-file), never a raw CLI argument -- the same reasoning
aag_cli.py's draft command already applies to --description-file/
--code-file: a real reply can be long enough to risk a CLI
argument-length failure, and shell-escaping a multi-line string on the
command line is its own hazard.
"""
import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from core import queue_db


def cmd_has_pending(args) -> int:
    print(json.dumps(queue_db.has_pending()))
    return 0


def cmd_claim_next(args) -> int:
    msg = queue_db.claim_next(args.claimed_by)
    print(json.dumps(msg))
    return 0


def cmd_mark_done(args) -> int:
    reply = Path(args.reply_file).read_text(encoding="utf-8")
    queue_db.mark_done(args.id, reply)
    print(f"message id={args.id} marked done ({len(reply)} char reply).")
    return 0


def cmd_mark_failed(args) -> int:
    queue_db.mark_failed(args.id, args.reason or "")
    print(f"message id={args.id} marked failed.")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)

    p_has_pending = sub.add_parser("has_pending")
    p_has_pending.set_defaults(func=cmd_has_pending)

    p_claim_next = sub.add_parser("claim_next")
    p_claim_next.add_argument("--claimed-by", required=True)
    p_claim_next.set_defaults(func=cmd_claim_next)

    p_mark_done = sub.add_parser("mark_done")
    p_mark_done.add_argument("id", type=int)
    p_mark_done.add_argument("--reply-file", required=True)
    p_mark_done.set_defaults(func=cmd_mark_done)

    p_mark_failed = sub.add_parser("mark_failed")
    p_mark_failed.add_argument("id", type=int)
    p_mark_failed.add_argument("--reason", default="")
    p_mark_failed.set_defaults(func=cmd_mark_failed)

    args = parser.parse_args()
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
