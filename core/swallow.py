"""Visible record of exceptions that are deliberately not re-raised.

`except Exception: pass` keeps the app alive but hides why something did not
work. Call note() instead of pass: behaviour is the same (nothing is raised),
but the first time each call site fails it is printed once and kept in a small
ring buffer that diagnostics and tests can read.
"""
from __future__ import annotations

import sys
import threading
import time
from collections import deque

_LOCK = threading.Lock()
_SEEN: dict[tuple, int] = {}
_RECENT: deque = deque(maxlen=200)


def note(module: str, exc: BaseException) -> None:
    """Record a swallowed exception. Never raises."""
    try:
        tb = exc.__traceback__
        while tb is not None and tb.tb_next is not None:
            tb = tb.tb_next
        where = (module, tb.tb_lineno if tb else 0, type(exc).__name__)
        # The frame that swallowed it is the caller; use it for the site key.
        caller = sys._getframe(1)
        site = (module, caller.f_lineno, type(exc).__name__)
        with _LOCK:
            count = _SEEN.get(site, 0) + 1
            _SEEN[site] = count
            _RECENT.append({"ts": time.time(), "module": module, "line": caller.f_lineno,
                            "error": f"{type(exc).__name__}: {exc}", "origin_line": where[1]})
        if count == 1:
            print(f"[swallowed] {module}:{caller.f_lineno} {type(exc).__name__}: {exc}")
    except Exception:
        return


def recent(limit: int = 50) -> list[dict]:
    with _LOCK:
        return list(_RECENT)[-limit:]


def counts() -> dict[str, int]:
    with _LOCK:
        return {f"{m}:{ln} {t}": n for (m, ln, t), n in _SEEN.items()}


def reset() -> None:
    with _LOCK:
        _SEEN.clear()
        _RECENT.clear()
