"""Syncs SYSTEM Pairs (see core/aag_db.py's own 'origin' column
docstring) from this repo's own versioned source
(safehouse_v2/system_pairs/<name>/) into this node's local aag.db --
run as a step in scripts/redeploy.py, right after `git pull`, so every
node (Ted, Rufus, Bill') picks up the same already-reviewed, already-
approved set automatically on its next redeploy. No live LLM
evaluation and no --requested-by approval check happen here -- the
review/approval already happened once, directly in this repo, by Paul
and the bayhouse architect session together, before a system_pairs/
folder was ever committed. The deterministic safety check
(core.aag_analyzer.analyze_readability) still always runs, same as any
other draft -- that check is never skippable for any Pair, System or
Local.

Each system_pairs/<name>/ folder holds:
  description.md   -- the Pair's description (required)
  code.py           -- the Pair's python code (required)

Safety: a 'system' sync NEVER overwrites an entry whose current
`origin` is 'local' -- that would silently clobber a human/live-
authored Pair that happens to share a name. It's skipped with a loud
warning instead; a real name collision needs a human decision
(rename one side), not an automatic resolution.

Reconciliation: any aag_entries row with origin='system' whose name no
longer has a matching system_pairs/<name>/ folder (removed in a later
safehouse_v2 commit) gets retired -- same as a human explicitly
unpublishing it, so an obsolete System Pair doesn't keep firing/being
callable forever on a node that hasn't picked up its removal.
"""
from pathlib import Path

from core import aag_db
from core.aag_analyzer import ReadabilityError, analyze_readability
from core.logging_setup import get_logger

log = get_logger("core.aag_system_sync")

SYSTEM_PAIRS_DIR = Path(__file__).resolve().parent.parent / "system_pairs"
CREATED_BY = "safehouse_v2:system_pairs"
EVALUATION_MESSAGE = (
    "System Pair -- reviewed and approved directly in safehouse_v2's own "
    "repo (system_pairs/), not live-evaluated by a per-node spawn."
)


def sync() -> dict:
    """Returns {"synced": [names], "skipped_collision": [names], "retired": [names]}."""
    synced: list[str] = []
    skipped: list[str] = []
    retired: list[str] = []

    current_names: set[str] = set()
    if SYSTEM_PAIRS_DIR.is_dir():
        for folder in sorted(SYSTEM_PAIRS_DIR.iterdir()):
            if not folder.is_dir():
                continue
            name = folder.name
            description_path = folder / "description.md"
            code_path = folder / "code.py"
            if not description_path.exists() or not code_path.exists():
                log.warning("system_pairs/%s/ is missing description.md or code.py -- skipping", name)
                continue
            current_names.add(name)

            existing = aag_db.get(name)
            if existing is not None and existing.get("origin") == "local":
                log.warning(
                    "system_pairs/%s/ collides with an existing LOCAL Pair of the same name -- "
                    "NOT overwriting it. Rename one side to resolve.", name,
                )
                skipped.append(name)
                continue

            description = description_path.read_text(encoding="utf-8")
            code = code_path.read_text(encoding="utf-8")
            try:
                analyze_readability(code, description)
            except ReadabilityError as exc:
                log.error(
                    "system_pairs/%s/ FAILED the deterministic safety check -- not synced: %s",
                    name, exc,
                )
                continue

            aag_db.draft(name, description, code, CREATED_BY, trigger_type="", trigger_config={},
                          origin="system")
            aag_db.set_evaluation(name, "enabled", EVALUATION_MESSAGE)
            aag_db.publish(name)
            synced.append(name)
            log.info("synced system Pair %r", name)

    for entry in aag_db.list_by_origin("system"):
        if entry["name"] not in current_names and entry["verification_status"] == "published":
            aag_db.retire(entry["name"])
            retired.append(entry["name"])
            log.info("retired system Pair %r -- no longer present in system_pairs/", entry["name"])

    return {"synced": synced, "skipped_collision": skipped, "retired": retired}
