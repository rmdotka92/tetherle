"""A tiny per-process TTL cache for read-mostly data that is identical for
every player: each day's puzzle with the admin's word corrections applied
(daily.puzzle_for). Copied from City Wordle.

"Per-process" matters: each uvicorn worker has its own copy, filled on its
first request. A write (the admin's word checklist) clears only the
copy in the worker that handled it — the other workers pick the change up
when their entry's TTL runs out. That's why the TTL is short, and why this
holds only data that changes rarely and is never per-player. A shared cache
(Redis) would remove that window.

Thread-safe: FastAPI runs the sync routes on a thread pool, so every access
goes through a lock. The worst case without it would only be two threads
filling the same key, but the lock keeps `clear()` and pruning simple.
"""

import threading
import time
from typing import Any, Callable, Hashable

_MISSING = object()


class TTLCache:
    def __init__(self, ttl_seconds: float, max_entries: int = 10_000):
        self.ttl_seconds = ttl_seconds
        self.max_entries = max_entries
        self._data: dict[Hashable, tuple[float, Any]] = {}
        self._lock = threading.Lock()

    def get(self, key: Hashable, default: Any = None) -> Any:
        with self._lock:
            entry = self._data.get(key)
            if entry is None:
                return default
            expires_at, value = entry
            if expires_at <= time.monotonic():
                del self._data[key]
                return default
            return value

    def set(self, key: Hashable, value: Any) -> None:
        with self._lock:
            if len(self._data) >= self.max_entries:
                self._prune()
            self._data[key] = (time.monotonic() + self.ttl_seconds, value)

    def get_or_load(self, key: Hashable, loader: Callable[[], Any]) -> Any:
        """The cached value, or `loader()` stored and returned. The loader runs
        outside the lock, so a slow DB query never blocks other keys."""
        value = self.get(key, _MISSING)
        if value is _MISSING:
            value = loader()
            self.set(key, value)
        return value

    def delete(self, key: Hashable) -> None:
        with self._lock:
            self._data.pop(key, None)

    def clear(self) -> None:
        with self._lock:
            self._data.clear()

    def __len__(self) -> int:
        with self._lock:
            return len(self._data)

    def _prune(self) -> None:
        # Caller holds the lock. Drop expired entries; if that frees nothing
        # (everything still live), drop it all rather than grow unbounded.
        now = time.monotonic()
        for key in [k for k, (exp, _) in self._data.items() if exp <= now]:
            del self._data[key]
        if len(self._data) >= self.max_entries:
            self._data.clear()
