"""Fires the CURRENTLY PUBLISHED, certified snapshot of a named AAG
entry -- shared by scripts/aag_cli.py's manual `run` command and
scripts/aag_scheduler.py's cron sweep, so both go through the exact
same path (no separate "preview run" logic that could drift from what
the scheduler actually executes).

Pure Python at firing time -- no LLM call anywhere in this path. The
AI only ever reasons once, at draft/evaluation time; every firing after
that replays the same frozen, already-certified code deterministically.
"""
from core import aag_db
from core.aag_sandbox import AagSandboxError, run as sandbox_run
from core.logging_setup import get_logger

log = get_logger("core.aag_runner")


def _make_notify_fn(notify_address: str | None):
    def notify_fn(subject: str, body: str) -> None:
        if not notify_address:
            log.warning("notify() called but no aag_notify_address configured -- dropped: %r", subject)
            return
        from core.config import load_config
        from transports import google_client
        config = load_config()
        if not config.gmail_client_secret_path or not config.gmail_token_path:
            log.warning("notify() called but no Gmail credentials configured -- dropped: %r", subject)
            return
        service = google_client.get_client(config.gmail_client_secret_path, config.gmail_token_path)
        service.users().messages().send(userId="me", body=_build_raw_message(notify_address, subject, body)).execute()
    return notify_fn


def _build_raw_message(to: str, subject: str, body: str) -> dict:
    import base64
    from email.mime.text import MIMEText
    msg = MIMEText(body)
    msg["to"] = to
    msg["subject"] = subject
    return {"raw": base64.urlsafe_b64encode(msg.as_bytes()).decode("utf-8")}


def run_entry(name: str, actor: str, trigger_type: str, notify_address: str | None = None) -> dict:
    """Returns {"outcome": "done"|"blocked"|"error", "log_output": str}.
    Always records an aag_executions row, regardless of outcome -- a
    blocked/errored firing is still part of the audit trail, same
    "outcome='blocked' is the gate working as designed" convention
    bayhouse's own Pairing conditions use."""
    entry = aag_db.get_active(name)
    if entry is None:
        outcome, log_output = "blocked", f"no published/active snapshot for AAG entry {name!r}"
        aag_db.record_execution(name, trigger_type, actor, outcome, log_output)
        return {"outcome": outcome, "log_output": log_output}

    notify_fn = _make_notify_fn(notify_address)
    try:
        _namespace, log_lines = sandbox_run(entry["python_code"], name, notify_fn, trigger_type=trigger_type)
        outcome = "done"
        log_output = "\n".join(log_lines) if log_lines else "(no log output)"
    except AagSandboxError as exc:
        outcome = "error"
        log_output = str(exc)

    aag_db.record_execution(name, trigger_type, actor, outcome, log_output)
    log.info("fired AAG entry %r trigger=%s actor=%s outcome=%s", name, trigger_type, actor, outcome)
    return {"outcome": outcome, "log_output": log_output}


def call_entry(name: str, actor: str, args: dict, projects_dir, legacy_project_dir=None,
                notify_address: str | None = None) -> dict:
    """Added 2026-12-18 -- the parameterized counterpart to run_entry()
    above, for a Pair that needs caller-supplied input (e.g.
    CommitAllAndPush's own commit message, QueueMarkDone's id+reply).
    Same certified-snapshot-only path as run_entry() (get_active(), never
    a live draft), same audit trail (every call still records an
    aag_executions row) -- the only real difference is threading `args`/
    `projects_dir` into the sandbox and additionally surfacing whatever
    the entry's own code assigned to a module-level `result` variable.
    Returns {"outcome": "done"|"blocked"|"error", "log_output": str,
    "result": <JSON-serializable or None>}."""
    entry = aag_db.get_active(name)
    if entry is None:
        outcome, log_output = "blocked", f"no published/active snapshot for AAG entry {name!r}"
        aag_db.record_execution(name, "call", actor, outcome, log_output)
        return {"outcome": outcome, "log_output": log_output, "result": None}

    notify_fn = _make_notify_fn(notify_address)
    result_value = None
    try:
        namespace, log_lines = sandbox_run(entry["python_code"], name, notify_fn, trigger_type="call",
                                            args=args, projects_dir=projects_dir,
                                            legacy_project_dir=legacy_project_dir)
        outcome = "done"
        log_output = "\n".join(log_lines) if log_lines else "(no log output)"
        result_value = namespace.get("result")
    except AagSandboxError as exc:
        outcome = "error"
        log_output = str(exc)

    aag_db.record_execution(name, "call", actor, outcome, log_output)
    log.info("called AAG entry %r actor=%s outcome=%s", name, actor, outcome)
    return {"outcome": outcome, "log_output": log_output, "result": result_value}
