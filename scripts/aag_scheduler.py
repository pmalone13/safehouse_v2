"""Background sweep firing due, published, cron-triggered AAG entries --
mirrors bayhouse's own RulesScheduler/PairingScheduler shape. Pure
Python at firing time: no LLM call anywhere in this path, ever -- the
AI only reasoned once, at draft/evaluation time (scripts/aag_cli.py's
draft command). A published entry can run unattended indefinitely with
zero standing AI cost per firing.

Run standalone, long-lived:
    python scripts/aag_scheduler.py
"""
import time
from datetime import datetime, timezone

from core import aag_cron, aag_db, aag_runner
from core.config import load_config
from core.logging_setup import get_logger

log = get_logger("scripts.aag_scheduler")


def sweep_once(notify_address: str | None) -> int:
    now = datetime.now(timezone.utc)
    fired = 0
    for entry in aag_db.list_published_with_trigger("cron"):
        cron_expr = entry["trigger_config"].get("cron_expression")
        if not cron_expr:
            continue
        try:
            parsed = aag_cron.parse_cron(cron_expr)
        except aag_cron.CronParseError as exc:
            log.warning("entry %r has an unparseable cron_expression %r: %s", entry["name"], cron_expr, exc)
            continue
        if not aag_cron.is_due_now(parsed, now, entry.get("last_fired_at")):
            continue
        log.info("firing due AAG entry %r (cron=%r)", entry["name"], cron_expr)
        aag_runner.run_entry(entry["name"], actor="scheduler", trigger_type="cron", notify_address=notify_address)
        aag_db.mark_fired(entry["name"], now.isoformat())
        fired += 1
    return fired


def main() -> None:
    config = load_config()
    log.info("aag_scheduler starting for node '%s' (poll=%ss)", config.node_name, config.aag_scheduler_poll_seconds)
    while True:
        try:
            sweep_once(config.aag_notify_address)
        except Exception as exc:
            log.error("sweep failed: %s", exc)
        time.sleep(config.aag_scheduler_poll_seconds)


if __name__ == "__main__":
    main()
