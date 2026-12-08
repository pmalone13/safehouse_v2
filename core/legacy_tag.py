"""LEGACY-tag detection -- lets Paul route one specific message to the
old (legacy) Ted transactor instead of Ted', once Ted' has become the
primary Gmail poller/receiver. Deliberately a SEPARATE detector from
core/test_tag.py, not nested inside its TEST<TAG> grammar, even though
the two conventions (body-prefix, Gmail plus-address) are the same
shape: a TEST<TAG>-matched message gets a visible "[TEST:tag] " prefix
automatically applied to its reply (core/coordinator.py's
process_one()) -- correct for a controlled test, WRONG for LEGACY,
since a LEGACY-tagged message is a real message Paul wants answered by
the legacy system specifically, not something that should look like a
test artifact in his real history.

Two independent conventions (either is sufficient on its own):
  1. Body-prefix: a message body starting with the literal "LEGACY"
     (case-insensitive), e.g. "LEGACY what's my calendar look like" ->
     remaining text "what's my calendar look like".
  2. Gmail plus-addressing: mail sent to <account>+LEGACY@<domain>
     surfaces it via the Delivered-To/To header -- detectable without
     opening the body, same convention core/test_tag.py already uses.
"""
import re

_PREFIX_RE = re.compile(r"^LEGACY\s*(.*)$", re.DOTALL | re.IGNORECASE)
_PLUS_RE = re.compile(r"\+LEGACY@", re.IGNORECASE)


def detect_prefix(text: str) -> str | None:
    """Returns the remaining text (with the LEGACY prefix stripped) if
    text starts with it, else None."""
    m = _PREFIX_RE.match(text.strip())
    return m.group(1).strip() if m else None


def detect_plus_address(address: str) -> bool:
    return bool(_PLUS_RE.search(address or ""))


def detect(text: str, address: str | None = None) -> tuple[bool, str]:
    """Checks both conventions. Returns (is_legacy_tagged, remaining_text) --
    remaining_text has the body-prefix stripped if that's how it matched,
    otherwise the original text unchanged (e.g. a plus-address-only match)."""
    prefix_result = detect_prefix(text)
    if prefix_result is not None:
        return True, prefix_result
    if detect_plus_address(address):
        return True, text
    return False, text
