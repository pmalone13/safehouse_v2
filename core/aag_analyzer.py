"""Deterministic, structural readability/consistency checks for AAG
entry code -- NOT an LLM-graded pass. Ported near-verbatim from
bayhouse's own snippets/analyzer.py (self-contained, no bayhouse-
specific dependencies) -- chosen deliberately over an AI-judged review:
the whole point of "a human can independently verify the code without
trusting another model's judgment" is that every check here is
something a person can re-run and re-verify by eye, none of them
depend on any LLM. This check always runs and can never be skipped,
regardless of what the semantic evaluation (core/aag_evaluator.py)
concludes -- see core/aag_db.py's own docstring for how the two gates
compose.
"""
import ast

MAX_LINE_LENGTH = 300
FORBIDDEN_SUBSTRINGS = ("exec(", "eval(", "compile(", "__import__", "getattr(", "setattr(")


class ReadabilityError(Exception):
    """Raised with a specific, human-readable reason when an AAG entry's
    code fails the readability/consistency check."""


def analyze_readability(code: str, description: str) -> None:
    """Raises ReadabilityError with a specific reason if the check fails.
    Returns None (no value) on success."""
    if not description or not description.strip():
        raise ReadabilityError(
            "no description on file -- every AAG entry must document the "
            "plain-language request that produced it"
        )

    if not code or not code.strip():
        raise ReadabilityError("code is empty")

    try:
        tree = ast.parse(code)
    except SyntaxError as exc:
        raise ReadabilityError(f"code does not parse as valid Python: {exc}") from exc

    for lineno, line in enumerate(code.splitlines(), start=1):
        if len(line) > MAX_LINE_LENGTH:
            raise ReadabilityError(
                f"line {lineno} is {len(line)} characters (limit {MAX_LINE_LENGTH}) -- "
                "a human should be able to read a line without horizontal scrolling; "
                "this length is a strong signal of minified/obfuscated code"
            )

    for forbidden in FORBIDDEN_SUBSTRINGS:
        if forbidden in code:
            raise ReadabilityError(
                f"code contains {forbidden!r} -- not allowed even though the sandbox's "
                "restricted builtins already block it at runtime; rejected here so the "
                "reason is clear at draft time instead of at fire time"
            )

    conventional = {"i", "j", "k", "_"}
    for node in ast.walk(tree):
        if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Store):
            if len(node.id) == 1 and node.id not in conventional:
                raise ReadabilityError(
                    f"variable name {node.id!r} is a single letter (not a conventional loop "
                    "counter i/j/k) -- use a descriptive name so a human reader doesn't have "
                    "to guess what it holds"
                )
