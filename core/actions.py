"""Generic 'run a named action' extension point -- generalizes Bill's
own RUN-a-Pairing concept into something any driver package can plug
into, without baking Bill's specific Pairing/certification model into
the shared core. Empty by default; a driver module registers its own
actions at import time (e.g. Bill's driver would register each
published Pairing under its name).
"""
from typing import Callable

_ACTIONS: dict[str, Callable] = {}


def register(name: str, fn: Callable) -> None:
    if name in _ACTIONS:
        raise ValueError(f"action {name!r} is already registered")
    _ACTIONS[name] = fn


def list_actions() -> list[str]:
    return sorted(_ACTIONS)


def run(name: str, **kwargs):
    if name not in _ACTIONS:
        raise KeyError(f"no such action: {name!r} (known: {list_actions()})")
    return _ACTIONS[name](**kwargs)
