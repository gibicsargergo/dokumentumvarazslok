"""Brute-force protection for the login endpoint.

Failed attempts are counted per key (the e-mail address and the client IP are
tracked separately). Once a key reaches ``max_failures`` within ``window``, it
is locked for ``lockout``. State is in memory: it resets on restart and is per
process, which fits the single-process deployment of this app.
"""

from __future__ import annotations

import threading
import time
from dataclasses import dataclass, field

MAX_FAILURES = 5
WINDOW_SECONDS = 15 * 60
LOCKOUT_SECONDS = 15 * 60


@dataclass
class _Entry:
    failures: list[float] = field(default_factory=list)
    locked_until: float = 0.0


class LoginThrottle:
    def __init__(
        self,
        max_failures: int = MAX_FAILURES,
        window: float = WINDOW_SECONDS,
        lockout: float = LOCKOUT_SECONDS,
    ) -> None:
        self.max_failures = max_failures
        self.window = window
        self.lockout = lockout
        self._entries: dict[str, _Entry] = {}
        self._lock = threading.Lock()

    def retry_after(self, *keys: str, now: float | None = None) -> int:
        """Seconds until every key may try again (0 = allowed now)."""
        now = time.monotonic() if now is None else now
        with self._lock:
            waits = [
                entry.locked_until - now
                for key in keys
                if (entry := self._entries.get(key)) is not None
            ]
        longest = max(waits, default=0.0)
        return int(longest) + 1 if longest > 0 else 0

    def record_failure(self, *keys: str, now: float | None = None) -> None:
        now = time.monotonic() if now is None else now
        with self._lock:
            self._prune(now)
            for key in keys:
                entry = self._entries.setdefault(key, _Entry())
                entry.failures = [t for t in entry.failures if now - t < self.window]
                entry.failures.append(now)
                if len(entry.failures) >= self.max_failures:
                    entry.locked_until = now + self.lockout
                    entry.failures.clear()

    def reset(self, *keys: str) -> None:
        """Forget a key's failures (call after a successful login)."""
        with self._lock:
            for key in keys:
                self._entries.pop(key, None)

    def _prune(self, now: float) -> None:
        """Drop idle entries so the table cannot grow without bound."""
        stale = [
            key
            for key, entry in self._entries.items()
            if entry.locked_until <= now
            and all(now - t >= self.window for t in entry.failures)
        ]
        for key in stale:
            del self._entries[key]
