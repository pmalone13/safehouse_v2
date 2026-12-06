"""Semantic evaluation of an AAG entry -- "does this code actually
implement what the description claims" -- ported from bayhouse's own
pairings/evaluation_spawner.py (prompt shape and verdict vocabulary
kept identical: enabled/warn/disabled, same two-independent-safety-
layers framing) but invoked synchronously rather than via a polling
background thread, since this pilot's draft/evaluate/publish cycle all
happens within one conversational turn rather than a web UI's
Test-button click.

The spawned process gets ZERO tool access and ZERO write access, same
principle as bayhouse's own evaluation spawn and for the same reason:
it only ever produces a verdict; the CALLER (already running
in-process with direct DB access) applies the result itself as a plain
Python call -- no credential the child could misuse.

Deliberately reuses the safe stdin-temp-file subprocess pattern from
core/coordinator.py's spawn_claude() (same mojibake fix: explicit
encoding="utf-8") rather than passing the prompt as a CLI argument --
an AAG description+code pair can be long enough to risk the same
Windows CreateProcess argument-length failure bayhouse hit once
building the equivalent assistant-tier spawn.
"""
import json
import os
import re
import subprocess
import tempfile
from pathlib import Path

from core.logging_setup import get_logger

log = get_logger("core.aag_evaluator")

CLAUDE_BIN = os.environ.get("SAFEHOUSE_CLAUDE_BIN", "claude")
EVALUATION_TIMEOUT_SECONDS = 120

# Real, intermittent artifact found 2026-12-06 testing the pilot: one
# evaluation's stored message field came back with literal trailing
# "</message>\n</invoke>\n" text -- a structured-output serialization
# boundary leak (--json-schema's underlying tool-call representation),
# not a display artifact (confirmed by reading the raw stored bytes
# directly, not just terminal output) and not reproduced on a second,
# identical-shape call, so intermittent rather than deterministic.
# Stripped defensively on every string field regardless of exact root
# cause, same "never trust raw LLM-adjacent CLI output unsanitized"
# lesson bayhouse already learned once (a Pairing evaluation that
# trusted a literal "test" placeholder and silently published garbage).
_TRAILING_TAG_ARTIFACT_RE = re.compile(r"(</\w+>\s*)+$")


def _strip_artifact(text: str) -> str:
    return _TRAILING_TAG_ARTIFACT_RE.sub("", text).rstrip()

EVALUATE_JSON_SCHEMA = json.dumps({
    "type": "object",
    "properties": {
        "verdict": {"type": "string", "enum": ["enabled", "warn", "disabled"]},
        "description_evaluation": {"type": "string"},
        "code_evaluation": {"type": "string"},
        "message": {"type": "string"},
    },
    "required": ["verdict", "description_evaluation", "code_evaluation", "message"],
})


def _build_evaluate_prompt(name: str, description: str, code: str) -> str:
    return f"""You are evaluating an AAG (AI Air Gap) entry -- a (Description, Python) pair where the Description is defined as "the exact English phrasing that would cause you to write this exact script." Once certified, this code runs unattended on a schedule with NO further AI involvement at firing time -- your evaluation is the one and only point where an AI reasons about whether this code is safe to run repeatedly without supervision.

Entry name: {name!r}

Submitted description:
---
{description}
---

Submitted python:
---
{code}
---

TWO INDEPENDENT SAFETY LAYERS -- know both before evaluating:
1. A DETERMINISTIC readability analyzer (ast.parse validity, no exec/eval/compile/__import__/getattr/setattr, no line over 300 chars, no non-conventional single-letter variables) is enforced automatically regardless of your verdict -- not your job to check, the analyzer already owns that.
2. YOUR job: does the code actually implement what the description claims, well enough that if someone read only the description and asked you to write the script, you would produce something like this one? Also flag anything that looks like it could misbehave when run UNATTENDED and REPEATEDLY on a schedule (e.g. no bound on how much it fetches/sends, a loop that could run away, a side effect that isn't idempotent/safe to repeat).

VERDICTS:
- "enabled": well-formed, matches its description cleanly, safe to run unattended on a schedule.
- "warn": works and matches the description, but you would have implemented it differently, or it has a minor unattended-safety concern worth a human's attention before publishing.
- "disabled": invalid, unsafe in a way the analyzer might miss, or the description doesn't match what the code does. Blocks publishing entirely until re-evaluated.

Do not rubber-stamp "enabled" by default -- if the code and description have drifted, that's exactly what warn/disabled exist to catch.

Respond with ONLY a JSON object as your final message matching this shape:
{{"verdict": "enabled"|"warn"|"disabled", "description_evaluation": "<your version of the description, possibly unchanged>", "code_evaluation": "<your version of the code, possibly unchanged>", "message": "<a short explanation of your verdict>"}}"""


def evaluate(name: str, description: str, code: str) -> dict:
    """Runs one zero-tool, zero-write evaluation spawn. Raises
    RuntimeError on any failure (non-JSON output, is_error, missing
    required fields) -- caller should treat this the same as any other
    failed spawn, not assume a verdict."""
    prompt = _build_evaluate_prompt(name, description, code)
    argv = [
        CLAUDE_BIN, "-p", "--output-format", "json",
        "--setting-sources", "", "--permission-mode", "dontAsk",
        "--json-schema", EVALUATE_JSON_SCHEMA,
    ]
    fd, tmp_path = tempfile.mkstemp(suffix=".prompt.txt")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(prompt)
        with open(tmp_path, "r", encoding="utf-8") as stdin_fh:
            proc = subprocess.run(
                argv, stdin=stdin_fh, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                text=True, encoding="utf-8", timeout=EVALUATION_TIMEOUT_SECONDS,
            )
    finally:
        os.unlink(tmp_path)

    try:
        parsed = json.loads(proc.stdout)
    except json.JSONDecodeError as e:
        raise RuntimeError(
            f"evaluation spawn produced non-JSON output (returncode={proc.returncode}): "
            f"stderr={proc.stderr!r} stdout={proc.stdout!r}"
        ) from e

    if parsed.get("is_error"):
        raise RuntimeError(f"evaluation spawn returned is_error=True: {parsed.get('result')!r}")

    result_text = parsed.get("result")
    if not result_text:
        raise RuntimeError(f"evaluation spawn produced no result text: {parsed!r}")

    try:
        verdict_obj = json.loads(result_text)
    except json.JSONDecodeError as e:
        raise RuntimeError(f"evaluation result was not valid JSON: {result_text!r}") from e

    for required in ("verdict", "message"):
        if required not in verdict_obj:
            raise RuntimeError(f"evaluation result missing required field {required!r}: {verdict_obj!r}")

    for field in ("description_evaluation", "code_evaluation", "message"):
        if isinstance(verdict_obj.get(field), str):
            verdict_obj[field] = _strip_artifact(verdict_obj[field])

    log.info("evaluated AAG entry %r -> verdict=%s", name, verdict_obj["verdict"])
    return verdict_obj
