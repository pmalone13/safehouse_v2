"""One-time migration tool: copies a legacy Safehouse instance's prose
project-memory (`<legacy_repo>/projects/<name>/CLAUDE.md`) into a
safehouse_v2 node's own Projects repo (`<projects_dir>/projects/<name>/
CLAUDE.md`), so a new node isn't starting cold on topics its legacy
predecessor already has real history on.

Deliberately NOT run from here against anyone's real data -- this
machine has no access to Ted's actual project-memory content (it's
gitignored on the legacy side and lives only on that node's own disk +
Google Drive, per that repo's own CLAUDE.md "Projects" section -- some
of it has held genuinely sensitive personal detail in the past). This
script ships as code; whoever owns both the source and destination
directories (Ted, on his own box) runs it themselves.

Scope, deliberately narrow: ONLY the prose CLAUDE.md files, not the
legacy queue/message database (different schema, and that data is
operational scaffolding whose real value is already captured in these
same CLAUDE.md files). Never deletes or modifies the source -- a plain,
reversible, one-way copy, same "robocopy /E, not /MIR" caution already
used elsewhere in this family of repos for exactly this reason.

Usage:
    python scripts/migrate_legacy_projects.py \
        --source /path/to/legacy_repo/projects \
        --dest   /path/to/this_nodes_projects_dir/projects \
        [--dry-run] [--force]

--dry-run: report what WOULD happen, copy nothing.
--force:   overwrite a destination CLAUDE.md that already exists
           (default: skip it, never silently clobber something that
           may have already been edited on the new side).
"""
import argparse
import shutil
import sys
from pathlib import Path


def migrate(source: Path, dest: Path, dry_run: bool, force: bool) -> None:
    if not source.is_dir():
        print(f"ERROR: source directory does not exist: {source}")
        sys.exit(1)

    copied, skipped_exists, skipped_empty = [], [], []
    for entry in sorted(source.iterdir()):
        if not entry.is_dir():
            continue
        src_file = entry / "CLAUDE.md"
        if not src_file.is_file():
            skipped_empty.append(entry.name)
            continue
        dest_file = dest / entry.name / "CLAUDE.md"
        if dest_file.exists() and not force:
            skipped_exists.append(entry.name)
            continue
        copied.append(entry.name)
        if not dry_run:
            dest_file.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src_file, dest_file)

    verb = "Would copy" if dry_run else "Copied"
    print(f"{verb} {len(copied)} project(s): {', '.join(copied) or '(none)'}")
    if skipped_exists:
        print(f"Skipped {len(skipped_exists)} (destination already has a CLAUDE.md, "
              f"use --force to overwrite): {', '.join(skipped_exists)}")
    if skipped_empty:
        print(f"Skipped {len(skipped_empty)} (no CLAUDE.md found at source): {', '.join(skipped_empty)}")
    if dry_run:
        print("Dry run -- nothing was actually written. Re-run without --dry-run to apply.")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", required=True, help="legacy repo's projects/ directory")
    parser.add_argument("--dest", required=True, help="this node's own projects/ directory")
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--force", action="store_true")
    args = parser.parse_args()
    migrate(Path(args.source), Path(args.dest), args.dry_run, args.force)
    return 0


if __name__ == "__main__":
    sys.exit(main())
