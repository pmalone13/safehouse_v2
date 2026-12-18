"""The CLI a spawned conversational turn invokes (via its own Bash
tool) to interact with the AAG lifecycle -- this is the actual
mechanism behind "ask Ted' to add a job... that should end up in AAG
via TEXT, and I should be able to approve it via TEXT": the spawned
turn translates Paul's English into a `draft` call, and a later
approving reply into a `publish` call. The turn itself never writes
directly to aag.db or runs entry code itself -- every mutation goes
through this CLI, which is where the actual deterministic/certification
logic (core/aag_analyzer.py, core/aag_evaluator.py) and the approval
gate (below) live.

Commands:
  draft <name> --description-file PATH --code-file PATH --created-by EMAIL
               [--trigger-type cron --cron-expr "0 9,18 * * *"]
  publish <name> --requested-by EMAIL
  unpublish <name> --requested-by EMAIL   (stops firing; code stays certified, re-publish anytime)
  delete <name> --requested-by EMAIL      (full removal, not reversible)
  run <name> [--actor EMAIL] [--trigger-type manual]
  call <name> --args-file PATH [--actor EMAIL]
               (parameterized invocation -- see core/aag_runner.py's
               call_entry(); prints {"outcome", "log_output", "result"}
               as JSON, for a caller to parse, rather than the
               human-prose `run` prints)
  list
  status <name>

Every command prints a short, human-readable summary to stdout -- this
is deliberately meant to be relayed near-verbatim as part of the
calling turn's own reply to Paul, not just a machine-readable blob.
`call` is the one exception -- its output is JSON, meant to be parsed,
not relayed verbatim.
"""
import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from core import aag_cron, aag_db, aag_evaluator, aag_runner, capabilities
from core.aag_analyzer import ReadabilityError, analyze_readability
from core.config import load_config


def cmd_draft(args) -> int:
    config = load_config()
    if not capabilities.has_capability(config, "python_exec"):
        print("REJECTED: this node does not have the 'python_exec' capability granted -- "
              "AAG entries execute Python code, so this is a hard prerequisite. Nothing drafted.")
        return 1
    if args.trigger_type == "cron" and not capabilities.has_capability(config, "cron"):
        print("REJECTED: this node does not have the 'cron' capability granted -- "
              "a cron-triggered entry needs it. Nothing drafted.")
        return 1

    description = Path(args.description_file).read_text(encoding="utf-8")
    code = Path(args.code_file).read_text(encoding="utf-8")

    if args.trigger_type == "cron":
        if not args.cron_expr:
            print(f"ERROR: --trigger-type cron requires --cron-expr")
            return 1
        try:
            aag_cron.parse_cron(args.cron_expr)
        except aag_cron.CronParseError as exc:
            print(f"ERROR: invalid cron expression: {exc}")
            return 1
        trigger_config = {"cron_expression": args.cron_expr}
    else:
        trigger_config = {}

    # Deterministic safety check -- runs BEFORE anything is stored, same
    # "reject the save outright" convention bayhouse's own Pairing save
    # path uses. Never skippable, regardless of what comes later.
    try:
        analyze_readability(code, description)
    except ReadabilityError as exc:
        print(f"REJECTED at the deterministic safety check (not stored, no evaluation run): {exc}")
        return 1

    aag_db.draft(args.name, description, code, args.created_by, args.trigger_type, trigger_config)
    print(f"Drafted AAG entry {args.name!r} (passed deterministic safety check). Evaluating...")

    try:
        verdict_obj = aag_evaluator.evaluate(args.name, description, code)
    except RuntimeError as exc:
        print(f"Draft saved, but evaluation failed to run: {exc}")
        print("Entry remains in 'draft' status -- re-run draft (same name) to retry evaluation.")
        return 1

    aag_db.set_evaluation(args.name, verdict_obj["verdict"], verdict_obj["message"])
    print(f"Evaluation verdict: {verdict_obj['verdict']}")
    print(f"Evaluator's note: {verdict_obj['message']}")
    if verdict_obj["verdict"] == "disabled":
        print(f"Entry {args.name!r} is DISABLED -- cannot be published until re-drafted and re-evaluated.")
    else:
        print(f"Entry {args.name!r} is ready to publish (verdict={verdict_obj['verdict']}). "
              f"Needs an explicit approval from an authorized approver before it will ever run.")
    return 0


def cmd_publish(args) -> int:
    config = load_config()
    if args.requested_by not in config.aag_authorized_approvers:
        print(f"REJECTED: {args.requested_by!r} is not a configured AAG authorized approver on this node. "
              f"Nothing published.")
        return 1

    entry = aag_db.get(args.name)
    if entry is None:
        print(f"ERROR: no such AAG entry: {args.name!r}")
        return 1
    if entry["verification_status"] not in ("enabled", "warn", "retired"):
        print(f"REJECTED: entry {args.name!r} has verification_status={entry['verification_status']!r} "
              f"-- only 'enabled', 'warn', or 'retired' entries can be published. "
              f"('retired' re-publishes the same already-certified snapshot with no re-evaluation needed.)")
        return 1
    # Re-checked here too, not just at draft time -- capabilities can
    # change between drafting and publishing, and publish is the step
    # that actually lets this code start running unattended.
    if not capabilities.has_capability(config, "python_exec"):
        print(f"REJECTED: this node's 'python_exec' capability was revoked since {args.name!r} was drafted. "
              f"Nothing published.")
        return 1
    if entry["trigger_type"] == "cron" and not capabilities.has_capability(config, "cron"):
        print(f"REJECTED: this node's 'cron' capability was revoked since {args.name!r} was drafted. "
              f"Nothing published.")
        return 1

    aag_db.publish(args.name)
    print(f"Published AAG entry {args.name!r} (approved by {args.requested_by}). "
          f"It will now fire on its configured trigger -- {entry['trigger_type']!r} "
          f"({entry['trigger_config']})." if entry["trigger_type"] else
          f"Published AAG entry {args.name!r} (approved by {args.requested_by}). "
          f"No trigger configured -- it will only ever fire via a manual 'run'.")
    return 0


def cmd_unpublish(args) -> int:
    """Added 2026-12-06 after Ted found there was no way to stop a
    published cron entry at all short of hand-editing sqlite directly.
    Same hard approval-gate as publish -- turning OFF someone else's
    monitoring job is just as sensitive as turning one on."""
    config = load_config()
    if args.requested_by not in config.aag_authorized_approvers:
        print(f"REJECTED: {args.requested_by!r} is not a configured AAG authorized approver on this node. "
              f"Nothing unpublished.")
        return 1
    entry = aag_db.get(args.name)
    if entry is None:
        print(f"ERROR: no such AAG entry: {args.name!r}")
        return 1
    if entry["verification_status"] != "published":
        print(f"REJECTED: entry {args.name!r} has verification_status={entry['verification_status']!r} "
              f"-- only a currently 'published' entry can be unpublished.")
        return 1
    aag_db.retire(args.name)
    print(f"Unpublished (retired) AAG entry {args.name!r} (requested by {args.requested_by}). "
          f"It will no longer fire, scheduled or manual. The certified code is still on file -- "
          f"'publish {args.name}' again re-activates it immediately, no re-evaluation needed.")
    return 0


def cmd_delete(args) -> int:
    """Added 2026-12-06, same request as unpublish -- full removal
    rather than just stopping firing. Same approval gate. Works on an
    entry in any status (draft/evaluating/enabled/warn/disabled/
    published/retired) -- deleting a never-published draft is ordinary
    cleanup and needs no special-casing."""
    config = load_config()
    if args.requested_by not in config.aag_authorized_approvers:
        print(f"REJECTED: {args.requested_by!r} is not a configured AAG authorized approver on this node. "
              f"Nothing deleted.")
        return 1
    entry = aag_db.get(args.name)
    if entry is None:
        print(f"ERROR: no such AAG entry: {args.name!r}")
        return 1
    aag_db.delete(args.name)
    print(f"Deleted AAG entry {args.name!r} (requested by {args.requested_by}), including its execution "
          f"history. This is not reversible.")
    return 0


def cmd_run(args) -> int:
    config = load_config()
    result = aag_runner.run_entry(args.name, args.actor or "manual", args.trigger_type,
                                   notify_address=config.aag_notify_address)
    print(f"outcome: {result['outcome']}")
    print(f"log:\n{result['log_output']}")
    return 0 if result["outcome"] == "done" else 1


def cmd_call(args) -> int:
    """Added 2026-12-18 -- the parameterized counterpart to `run`, for
    the System Pairs replacing this node's raw Bash calls to
    queue_cli.py/shpid_cli.py/git (CommitAllAndPush, QueueClaimNext,
    etc.) -- see core/aag_runner.py's call_entry(). Unlike every other
    command here, output is JSON meant to be parsed by the calling
    turn, not relayed verbatim to Paul."""
    config = load_config()
    try:
        call_args = json.loads(Path(args.args_file).read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        print(json.dumps({"outcome": "error", "log_output": f"could not read/parse --args-file: {exc}",
                           "result": None}))
        return 1
    result = aag_runner.call_entry(args.name, args.actor or "manual", call_args,
                                    config.projects_dir, legacy_project_dir=config.legacy_project_dir,
                                    notify_address=config.aag_notify_address)
    try:
        print(json.dumps(result))
    except TypeError:
        # The entry's own code assigned something non-JSON-serializable
        # to `result` -- surface that as a loud, explicit error rather
        # than silently dropping the call's own outcome/log_output.
        print(json.dumps({"outcome": "error",
                           "log_output": f"{result['log_output']}\n(additionally: this entry's "
                                         f"own `result` value was not JSON-serializable)",
                           "result": None}))
        return 1
    return 0 if result["outcome"] == "done" else 1


def cmd_list(args) -> int:
    entries = aag_db.list_entries()
    if not entries:
        print("No AAG entries on this node.")
        return 0
    for e in entries:
        print(f"{e['name']}: {e['verification_status']} (trigger={e['trigger_type'] or 'none'}, "
              f"origin={e['origin']})")
    return 0


def cmd_status(args) -> int:
    entry = aag_db.get(args.name)
    if entry is None:
        print(f"ERROR: no such AAG entry: {args.name!r}")
        return 1
    print(f"name: {entry['name']}")
    print(f"origin: {entry['origin']}")
    print(f"verification_status: {entry['verification_status']}")
    print(f"description: {entry['description']}")
    print(f"trigger_type: {entry['trigger_type']} {entry['trigger_config']}")
    print(f"evaluation_verdict: {entry['evaluation_verdict']}")
    print(f"evaluation_message: {entry['evaluation_message']}")
    print(f"activated_at: {entry['activated_at']}")
    print(f"last_fired_at: {entry['last_fired_at']}")
    executions = aag_db.get_executions(args.name, limit=5)
    print(f"recent executions ({len(executions)}):")
    for ex in executions:
        print(f"  {ex['fired_at']} trigger={ex['trigger_type']} actor={ex['actor']} outcome={ex['outcome']}")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)

    p_draft = sub.add_parser("draft")
    p_draft.add_argument("name")
    p_draft.add_argument("--description-file", required=True)
    p_draft.add_argument("--code-file", required=True)
    p_draft.add_argument("--created-by", required=True)
    p_draft.add_argument("--trigger-type", default="")
    p_draft.add_argument("--cron-expr", default="")
    p_draft.set_defaults(func=cmd_draft)

    p_publish = sub.add_parser("publish")
    p_publish.add_argument("name")
    p_publish.add_argument("--requested-by", required=True)
    p_publish.set_defaults(func=cmd_publish)

    p_unpublish = sub.add_parser("unpublish")
    p_unpublish.add_argument("name")
    p_unpublish.add_argument("--requested-by", required=True)
    p_unpublish.set_defaults(func=cmd_unpublish)

    p_delete = sub.add_parser("delete")
    p_delete.add_argument("name")
    p_delete.add_argument("--requested-by", required=True)
    p_delete.set_defaults(func=cmd_delete)

    p_run = sub.add_parser("run")
    p_run.add_argument("name")
    p_run.add_argument("--actor", default="")
    p_run.add_argument("--trigger-type", default="manual")
    p_run.set_defaults(func=cmd_run)

    p_call = sub.add_parser("call")
    p_call.add_argument("name")
    p_call.add_argument("--args-file", required=True)
    p_call.add_argument("--actor", default="")
    p_call.set_defaults(func=cmd_call)

    p_list = sub.add_parser("list")
    p_list.set_defaults(func=cmd_list)

    p_status = sub.add_parser("status")
    p_status.add_argument("name")
    p_status.set_defaults(func=cmd_status)

    args = parser.parse_args()
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
