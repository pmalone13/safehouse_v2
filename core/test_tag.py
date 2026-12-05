"""Shared TEST-tag detection -- lets Paul test against the real
production number/inbox without a separate test account. Two
independent tag syntaxes (either is sufficient on its own):

  1. Body-prefix: a message body starting with the literal "TEST"
     immediately followed by one or more uppercase letters (no
     separator required), e.g. "TESTABC are you up?" -> tag "ABC",
     remaining text "are you up?".
  2. Gmail plus-addressing: mail sent to <account>+TESTABC@<domain>
     surfaces the tag via the Delivered-To/To header, detectable
     without opening the body -- useful when the body text itself is
     part of what's being tested.

Agreed cross-system with Ted (2026-12-04, Paul's change request,
relayed through the Ted Protocol) so a tag means the same thing on
both sides -- legacy Ted's own test_tag.py diverts any message
matching either convention away from its own queue, specifically so
safehouse_v2 is the one that answers it.
"""
import re

_PREFIX_RE = re.compile(r"^TEST([A-Z]+)(.*)$", re.DOTALL)
_PLUS_RE = re.compile(r"\+TEST([A-Z]+)@", re.IGNORECASE)


def detect_prefix(text: str) -> tuple[str, str] | None:
    """Returns (tag, remaining_text) if text starts with TEST<TAG>."""
    m = _PREFIX_RE.match(text.strip())
    if not m:
        return None
    return m.group(1), m.group(2).strip()


def detect_plus_address(address: str) -> str | None:
    """Returns the tag if address is of the form local+TESTTAG@domain."""
    m = _PLUS_RE.search(address or "")
    return m.group(1).upper() if m else None


def detect(text: str, address: str | None = None) -> tuple[str, str] | None:
    """Checks both conventions. A body-prefix tag (if present) also
    determines the remaining text; a plus-address tag alone is
    sufficient even when the body doesn't start with TEST, in which
    case the full original text is returned unchanged."""
    prefix_result = detect_prefix(text)
    if prefix_result:
        return prefix_result
    plus_tag = detect_plus_address(address)
    if plus_tag:
        return plus_tag, text
    return None
