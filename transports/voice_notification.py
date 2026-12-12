"""Google Voice SMS notification parsing -- added 2026-12-12 so
paul_email_transport.py can handle Paul's real texts directly, as part
of cutting this node over to be the sole poller for his texts (legacy
bayhouse's text_monitor.py is being retired in the same change). Ported
from that file's own _extract_voice_message_text()/SUBJECT_SENDER_RE/
_is_authorized_responder() -- same regexes, same behavior, proven
against real notification mail there already; just split out as small
pure functions a transport can call conditionally, rather than this
being baked into a dedicated always-on monitor process.

A Voice notification's real SMS text lives inside Google's own
notification wrapper (stripped by extract_sms_text below), and the
real sender's phone number is only ever in the Subject line -- never
the From header, which is always Voice's own txt.voice.google.com
relay address for that specific conversation. That relay address is
still the *correct* thing to reply to (paul_email_transport.py already
does, unchanged) -- replying to this exact notification email, with
the right thread_id/In-Reply-To, is what Google Voice recognizes as
"deliver this as a real SMS back into that same conversation."

AUTHORIZED_PHONE_DIGITS is intentionally hardcoded, matching legacy's
own AUTHORIZED_RESPONSE_PHONE convention (also hardcoded there, not
config-driven) -- Paul's own number, the only sender this node will
ever compose and send a real reply to. A real SMS can arrive from
anyone who has Paul's number; every sender still gets logged by the
caller, but only Paul himself ever gets a reply synthesized and sent
back as his own texts.
"""
import re

AUTHORIZED_PHONE_DIGITS = "2026181308"

_SUBJECT_SENDER_RE = re.compile(r"new text message from (.+)$", re.IGNORECASE)
_RESPOND_BOILERPLATE_RE = re.compile(
    r"\s*To respond to this text message, reply to this email or visit Google Voice\.\s*$",
    re.IGNORECASE,
)


def is_voice_notification(detail: dict) -> bool:
    return "txt.voice.google.com" in (detail.get("sender") or "").lower()


def normalize_phone(raw: str | None) -> str:
    return re.sub(r"\D", "", raw or "")


def extract_sender_phone(subject: str | None) -> str | None:
    m = _SUBJECT_SENDER_RE.search((subject or "").strip())
    return normalize_phone(m.group(1)) if m else None


def is_authorized(sender_phone_digits: str | None) -> bool:
    return bool(sender_phone_digits) and sender_phone_digits == AUTHORIZED_PHONE_DIGITS


def extract_sms_text(body_text: str) -> str:
    """The real message text lives between the `<https://voice.google.com>`
    line and the "YOUR ACCOUNT..." footer -- same parsing as legacy
    bayhouse's text_monitor.py's _extract_voice_message_text()."""
    lines = (body_text or "").replace("\r\n", "\n").split("\n")
    start_idx = None
    end_idx = None
    for i, line in enumerate(lines):
        stripped = line.strip()
        if start_idx is None and "voice.google.com" in stripped.lower():
            start_idx = i + 1
            continue
        if start_idx is not None and stripped.upper().startswith("YOUR ACCOUNT"):
            end_idx = i
            break
    if start_idx is None or end_idx is None:
        return _RESPOND_BOILERPLATE_RE.sub("", (body_text or "")).strip()
    content_lines = [l.strip() for l in lines[start_idx:end_idx] if l.strip()]
    return _RESPOND_BOILERPLATE_RE.sub("", " ".join(content_lines)).strip()
