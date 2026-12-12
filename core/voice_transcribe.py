"""Shared audio-attachment transcription. Per Paul's direct instruction
(2026-12-12): if an inbound message consists of a single audio file,
convert it to text and handle it exactly like a typed message --
ported into the GENERAL safehouse_v2 system (not Twilio-specific, not
Ted-specific) so every transport (Twilio MMS, Paul-facing email, the
peer email channel) gets the same behavior from one shared place
instead of each one growing its own copy.

Closes the gap `transports/twilio_webhook.py` and `core/legacy_relay.py`
both explicitly flagged and deferred when first built (2026-12-11):
legacy Ted's own email_monitor.py/twilio_webhook.py already transcribe
audio via voice_transcribe.py (faster-whisper) before enqueueing; the
new safehouse_v2 transports never got the equivalent, on purpose, to
avoid adding a real new CPU-only ML dependency unreviewed during a
live-session fix. This module is that review -- same technique
bayhouse's own voice_monitor.py already proved out for real (local mic
capture), applied here to attachment bytes instead of a live mic
stream.

faster-whisper is imported LAZILY (inside transcribe(), never at
module import time) so a node that never receives audio doesn't need
it installed at all, and doesn't pay any model-load cost until it
actually transcribes something.
"""
import os
import tempfile
from pathlib import Path

# "tiny.en" matches bayhouse's own voice_monitor.py choice -- proven to
# run acceptably even on modest, no-AVX2 CPU hardware. Overridable per
# node (e.g. a node with real GPU/CPU headroom, or a non-English
# deployment) without a code change.
WHISPER_MODEL_SIZE = os.environ.get("SAFEHOUSE_WHISPER_MODEL", "tiny.en")

_model = None


def _get_model():
    """Lazy singleton -- loaded once per process, same reasoning
    bayhouse's own voice_monitor.py already documents ("loading
    faster-whisper tiny.en model (one-time, may take several
    seconds)")."""
    global _model
    if _model is None:
        from faster_whisper import WhisperModel
        _model = WhisperModel(WHISPER_MODEL_SIZE, device="cpu", compute_type="int8")
    return _model


AUDIO_MIME_PREFIX = "audio/"
# Covers the real formats actually seen across these transports: Twilio
# MMS voice messages (amr/3gp on older phones, ogg/opus on newer ones),
# a plain email voice-memo attachment (m4a/mp3/wav), and whatever a
# peer node might send. faster-whisper (via ffmpeg/PyAV) decodes any of
# these directly from a file path -- no format-specific handling needed
# beyond this extension/MIME check.
AUDIO_EXTENSIONS = {
    ".mp3", ".wav", ".ogg", ".oga", ".m4a", ".amr", ".opus",
    ".flac", ".aac", ".3gp", ".3gpp", ".webm",
}


def is_audio(mime_type: str | None, filename: str | None) -> bool:
    """MIME type checked first; filename extension is the fallback --
    not every transport reliably supplies a trustworthy MIME type for
    an attachment (confirmed real gap already noted in
    transports/google_client.py's own attachment parsing), so neither
    signal alone is treated as authoritative."""
    if mime_type and mime_type.lower().startswith(AUDIO_MIME_PREFIX):
        return True
    if filename:
        if Path(filename).suffix.lower() in AUDIO_EXTENSIONS:
            return True
    return False


def transcribe(audio_bytes: bytes, filename_hint: str = "audio") -> str:
    """Returns the transcript -- possibly an empty string if nothing
    recognizable was in the audio (a caller should treat that as "no
    usable message," not as an error). Raises RuntimeError on a
    genuine decode/model failure (corrupt file, unsupported codec,
    faster-whisper itself not installed) -- the caller decides whether
    that's worth logging and dropping versus surfacing further.

    Written to a real temp file rather than any in-memory decode --
    faster-whisper's own file-path input handles arbitrary container/
    codec formats via ffmpeg/PyAV; hand-rolling audio decoding here
    would just be reinventing that badly."""
    suffix = Path(filename_hint).suffix or ".bin"
    fd, tmp_path = tempfile.mkstemp(suffix=suffix)
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(audio_bytes)
        model = _get_model()
        segments, _ = model.transcribe(tmp_path, beam_size=1, vad_filter=False)
        return " ".join(seg.text.strip() for seg in segments).strip()
    except Exception as exc:
        raise RuntimeError(f"audio transcription failed: {exc}") from exc
    finally:
        os.unlink(tmp_path)
