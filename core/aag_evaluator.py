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
import shutil
import subprocess
import tempfile
from pathlib import Path

from core.logging_setup import get_logger

log = get_logger("core.aag_evaluator")

# shutil.which() resolution -- same real Windows bug fixed in
# core/coordinator.py (found live on Rufus's node, 2026-12-12):
# subprocess.run(["claude", ...]) without shell=True doesn't resolve a
# `claude.cmd`/`claude.ps1` wrapper (npm's install shape on Windows),
# only a literal .exe. which() does the same PATHEXT-aware resolution
# a real shell would, with no shell=True/injection-surface tradeoff.
CLAUDE_BIN = shutil.which(os.environ.get("SAFEHOUSE_CLAUDE_BIN", "claude")) \
    or os.environ.get("SAFEHOUSE_CLAUDE_BIN", "claude")
# Was a hardcoded 120 -- raised after Ted's own measurement on ted-v2
# (real claude -p round trips of 90-115s for a trivial, tool-free
# evaluation prompt, with 32-52s of that being pure CLI/account
# startup overhead, nothing AAG-specific) left almost no margin.
# Env-var override added for the same reason core/coordinator.py's
# own SPAWN_TIMEOUT_SECONDS is configurable -- real latency varies by
# machine/account and shouldn't require a code change to adjust.
EVALUATION_TIMEOUT_SECONDS = float(os.environ.get("SAFEHOUSE_AAG_EVALUATION_TIMEOUT_SECONDS", "240"))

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


# Real bug found by Ted testing ted-v2, 2026-12-06: a DIFFERENT, more
# severe sibling of the artifact above, not caught by _strip_artifact()
# at all. On 2 of several evaluation spawns, claude -p's stdout held
# the complete, valid JSON result object followed by a trailing,
# unrelated line appended AFTER the JSON closes (observed:
# "Client.listTools() called but server does not advertise tools
# capability - returning empty list" -- looks like an MCP connector
# logging a diagnostic to stdout instead of stderr). This corrupts the
# raw stream BEFORE parsing ever starts, so a plain json.loads() fails
# outright with "Extra data" -- _strip_artifact() only ever cleans
# fields inside an already-successfully-parsed object, so it never
# gets a chance to run. Fixed by extracting just the first complete
# JSON object via raw_decode() and ignoring anything trailing, rather
# than assuming the whole string is exactly one JSON document.
def _parse_json_object(text: str, context: str) -> dict:
    decoder = json.JSONDecoder()
    try:
        obj, end_index = decoder.raw_decode(text)
    except json.JSONDecodeError as e:
        raise RuntimeError(f"{context}: could not find a valid JSON object in: {text!r}") from e
    trailing = text[end_index:].strip()
    if trailing:
        log.warning("%s: ignored %d byte(s) of trailing content after the JSON object: %r",
                    context, len(trailing), trailing[:200])
    return obj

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
            try:
                proc = subprocess.run(
                    argv, stdin=stdin_fh, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                    text=True, encoding="utf-8", timeout=EVALUATION_TIMEOUT_SECONDS,
                )
            except subprocess.TimeoutExpired as e:
                # Real bug found by Ted, 2026-12-06: subprocess.TimeoutExpired
                # is NOT a RuntimeError, so this used to propagate straight
                # past scripts/aag_cli.py's `except RuntimeError` around its
                # own evaluate() call -- the CLI died with a raw traceback
                # instead of its own intended "draft saved, evaluation
                # failed, re-run to retry" message. Reproduced live, twice,
                # on ted-v2's very first real draft attempt (retried fine
                # both times -- latency-dependent, not deterministic).
                raise RuntimeError(
                    f"evaluation spawn timed out after {EVALUATION_TIMEOUT_SECONDS}s "
                    f"(SAFEHOUSE_AAG_EVALUATION_TIMEOUT_SECONDS to adjust) -- retrying the "
                    f"same draft often succeeds, since this is latency-dependent, not deterministic"
                ) from e
    finally:
        os.unlink(tmp_path)

    try:
        parsed = _parse_json_object(proc.stdout, "evaluation spawn's own CLI output")
    except RuntimeError as e:
        raise RuntimeError(f"{e} (returncode={proc.returncode}, stderr={proc.stderr!r})") from e

    if parsed.get("is_error"):
        raise RuntimeError(f"evaluation spawn returned is_error=True: {parsed.get('result')!r}")

    result_text = parsed.get("result")
    if not result_text:
        raise RuntimeError(f"evaluation spawn produced no result text: {parsed!r}")

    verdict_obj = _parse_json_object(result_text, "evaluation verdict")

    for required in ("verdict", "message"):
        if required not in verdict_obj:
            raise RuntimeError(f"evaluation result missing required field {required!r}: {verdict_obj!r}")

    for field in ("description_evaluation", "code_evaluation", "message"):
        if isinstance(verdict_obj.get(field), str):
            verdict_obj[field] = _strip_artifact(verdict_obj[field])

    log.info("evaluated AAG entry %r -> verdict=%s", name, verdict_obj["verdict"])
    return verdict_obj
