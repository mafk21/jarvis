"""Per-client failure limiter for the remote dashboard's pairing endpoints."""
from __future__ import annotations

import threading
import time


class FailureLimiter:
    """Lock a client out after too many failed attempts in a time window."""

    def __init__(self, max_failures: int = 5, window: float = 60.0, lockout: float = 300.0):
        self.max_failures = max_failures
        self.window = window
        self.lockout = lockout
        self._fails: dict[str, list[float]] = {}
        self._locked: dict[str, float] = {}
        self._lock = threading.Lock()

    def retry_after(self, client: str, now: float | None = None) -> int:
        """Seconds until `client` may try again; 0 when it is allowed."""
        now = time.time() if now is None else now
        with self._lock:
            until = self._locked.get(client, 0.0)
            if until > now:
                return int(until - now) + 1
            if until:
                self._locked.pop(client, None)
            return 0

    def record_failure(self, client: str, now: float | None = None) -> None:
        now = time.time() if now is None else now
        with self._lock:
            recent = [t for t in self._fails.get(client, []) if now - t < self.window]
            recent.append(now)
            if len(recent) >= self.max_failures:
                self._locked[client] = now + self.lockout
                recent = []
            self._fails[client] = recent
            if len(self._fails) > 2048:  # bound memory
                for k in list(self._fails)[:512]:
                    self._fails.pop(k, None)

    def record_success(self, client: str) -> None:
        with self._lock:
            self._fails.pop(client, None)
            self._locked.pop(client, None)
