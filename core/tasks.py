"""Keep references to fire-and-forget asyncio tasks.

asyncio only holds a weak reference to a running task. A task nobody else
references can be garbage-collected before it finishes, and if it fails the
error is never seen. keep() holds the task until it is done and logs failures.
"""
from __future__ import annotations

import asyncio

_LIVE: set = set()


def _done(task: "asyncio.Future") -> None:
    _LIVE.discard(task)
    if task.cancelled():
        return
    exc = task.exception()
    if exc is not None:
        print(f"[tasks] background task failed: {type(exc).__name__}: {exc}")


def keep(task):
    """Hold `task` until it finishes; returns it unchanged."""
    _LIVE.add(task)
    task.add_done_callback(_done)
    return task


def live_count() -> int:
    return len(_LIVE)
