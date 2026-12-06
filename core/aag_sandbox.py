"""Restricted Python execution for AAG entries -- ported from bayhouse's
own snippets/engine.py (near-identical shape, same threat model stated
there verbatim: NOT a security sandbox against a hostile author, this
guards against accidents on the assumption every entry's author is
either Paul himself or Claude translating his own words during the
text-authoring flow, not an adversary who already has access).

NO TIMEOUT ENFORCEMENT, same caveat as bayhouse's own engine.py --
Windows has no signal.alarm()-style interrupt mechanism. Keep AAG
entry code short and side-effect-oriented.

Context functions are injected as already-bound callables (never
importable modules) -- the restricted __builtins__ excludes
__import__, so an entry's code literally cannot `import` anything; it
can only use whatever this module hands it directly. This is the exact
same pattern bayhouse uses for notify()/set_device_state()/json.
"""
import json as _json_module
import re as _re_module
import time
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

from core import store
from core.logging_setup import get_logger

log = get_logger("core.aag_sandbox")

SAFE_BUILTINS = {
    "len": len, "range": range, "str": str, "int": int, "float": float,
    "bool": bool, "list": list, "dict": dict, "set": set, "tuple": tuple,
    "min": min, "max": max, "sum": sum, "sorted": sorted, "enumerate": enumerate,
    "zip": zip, "abs": abs, "round": round, "isinstance": isinstance,
    "True": True, "False": False, "None": None,
}

HTTP_GET_TIMEOUT_SECONDS = 15
HTTP_GET_MAX_BYTES = 2_000_000  # 2MB -- plenty for an HTML search-results page, bounds a runaway response


class AagSandboxError(Exception):
    """Raised when an AAG entry's code fails to compile or raises during execution."""


def _http_get(url: str) -> str:
    req = urllib.request.Request(url, headers={"User-Agent": "safehouse_v2-AAG/1.0"})
    with urllib.request.urlopen(req, timeout=HTTP_GET_TIMEOUT_SECONDS) as resp:
        data = resp.read(HTTP_GET_MAX_BYTES)
    return data.decode("utf-8", errors="replace")


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _build_context(entry_name: str, log_buffer: list, notify_fn) -> dict:
    state_prefix = f"aag:{entry_name}:"

    def get_state(key: str):
        raw = store.get(state_prefix + key)
        return _json_module.loads(raw.decode("utf-8")) if raw is not None else None

    def set_state(key: str, value) -> None:
        store.put(state_prefix + key, _json_module.dumps(value).encode("utf-8"))

    def entry_log(message: str) -> None:
        log_buffer.append(str(message))

    def notify(subject: str, body: str) -> None:
        notify_fn(subject, body)
        log_buffer.append(f"notify() sent: {subject!r}")

    return {
        "http_get": _http_get,
        "get_state": get_state,
        "set_state": set_state,
        "log": entry_log,
        "notify": notify,
        "now_iso": _now_iso,
        "sleep": lambda seconds: time.sleep(min(seconds, 5)),  # bounded -- see NO TIMEOUT ENFORCEMENT above
        "json": _json_module,
        "re": _re_module,
    }


def run(code: str, entry_name: str, notify_fn) -> tuple[dict, list[str]]:
    """Executes `code` under a restricted __builtins__ with the context
    above. Returns (namespace, log_lines) -- log_lines is whatever the
    entry's own log()/notify() calls recorded, for the caller to persist
    as this firing's audit-log output. Raises AagSandboxError on any
    compile or runtime failure."""
    log_buffer: list[str] = []
    namespace = _build_context(entry_name, log_buffer, notify_fn)
    namespace["__builtins__"] = SAFE_BUILTINS
    try:
        compiled = compile(code, f"<aag:{entry_name}>", "exec")
        exec(compiled, namespace)
    except Exception as exc:
        log.warning("AAG entry %r execution failed: %s", entry_name, exc)
        raise AagSandboxError(str(exc)) from exc
    return namespace, log_buffer
