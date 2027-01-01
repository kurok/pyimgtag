"""Live run session state shared between CLI workers and the dashboard HTTP server."""

from __future__ import annotations

import threading
import time
import uuid
from collections import deque
from datetime import datetime, timezone
from enum import Enum
from typing import Any

_RECENT_CAPACITY = 25


class RunState(str, Enum):
    """Lifecycle of a run: STARTING -> RUNNING -> (PAUSING -> PAUSED -> RUNNING).

    COMPLETED, FAILED, and INTERRUPTED are terminal (see ``_TERMINAL``). The
    PAUSING -> PAUSED move happens lazily inside ``wait_if_paused``, not in
    ``request_pause``.
    """

    STARTING = "starting"
    RUNNING = "running"
    PAUSING = "pausing"
    PAUSED = "paused"
    COMPLETED = "completed"
    FAILED = "failed"
    INTERRUPTED = "interrupted"


_TERMINAL: frozenset[RunState] = frozenset(
    {RunState.COMPLETED, RunState.FAILED, RunState.INTERRUPTED}
)


def _new_run_id() -> str:
    stamp = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H-%M-%SZ")
    return f"{stamp}-{uuid.uuid4().hex[:6]}"


def _utcnow_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


#: Seconds between two looks at the stop flag while paused.
_STOP_POLL = 0.5


class RunSession:
    """Process-local state of a single CLI run.

    All state mutations go through ``_lock``; the pause gate uses a separate
    ``threading.Event`` so HTTP handlers never block the lock while a worker
    is paused.
    """

    def __init__(
        self,
        command: str,
        *,
        run_id: str | None = None,
        web_url: str | None = None,
    ) -> None:
        self.run_id = run_id or _new_run_id()
        self.command = command
        self.started_at = _utcnow_iso()
        self.web_url = web_url
        self._lock = threading.Lock()
        self._resume_event = threading.Event()
        self._resume_event.set()
        self._state = RunState.STARTING
        self._counters: dict[str, int] = {}
        self._current_item: str | None = None
        self._last_error: str | None = None
        self._recent: deque[dict[str, Any]] = deque(maxlen=_RECENT_CAPACITY)
        self._stop_requested: bool = False

    # -- state transitions -------------------------------------------------

    def mark_running(self) -> None:
        with self._lock:
            if self._state != RunState.STARTING:
                return
            self._state = RunState.RUNNING

    def mark_completed(self) -> None:
        with self._lock:
            if self._state in _TERMINAL:
                return
            self._state = RunState.COMPLETED
            self._resume_event.set()

    def mark_failed(self, err: str) -> None:
        with self._lock:
            if self._state in _TERMINAL:
                return
            self._state = RunState.FAILED
            self._last_error = err
            self._resume_event.set()

    def mark_interrupted(self) -> None:
        with self._lock:
            if self._state in _TERMINAL:
                return
            self._state = RunState.INTERRUPTED
            self._resume_event.set()

    # -- pause gate --------------------------------------------------------

    def request_pause(self) -> None:
        with self._lock:
            if (
                self._stop_requested
                or self._state in _TERMINAL
                or self._state
                in {
                    RunState.PAUSING,
                    RunState.PAUSED,
                }
            ):
                return
            self._state = RunState.PAUSING
            self._resume_event.clear()

    def resume(self) -> None:
        with self._lock:
            if self._stop_requested or self._state in _TERMINAL:
                return
            self._state = RunState.RUNNING
            self._resume_event.set()

    def request_stop(self) -> None:
        """Signal workers to stop after the current item finishes.

        Unblocks any paused worker so it can raise ``KeyboardInterrupt`` on its
        next check. Not for signal handlers, see
        :meth:`request_stop_from_signal`.
        """
        self._stop_requested = True
        self._resume_event.set()

    def request_stop_from_signal(self) -> None:
        """:meth:`request_stop` for a signal handler: takes no lock at all.

        ``Event.set`` is not safe there. The handler runs in the main thread,
        which may be inside ``wait`` of that event and hold its lock.
        """
        self._stop_requested = True

    def is_stop_requested(self) -> bool:
        return self._stop_requested

    def wait_if_paused(self, timeout: float | None = None) -> None:
        """Block while the session is paused; raise KeyboardInterrupt on stop.

        Call before starting any expensive work unit. Returns when the
        session is running, completed, failed, or interrupted. Raises
        ``KeyboardInterrupt`` when a stop has been requested so the existing
        ``except KeyboardInterrupt`` paths in each command handle clean
        shutdown. If ``timeout`` is given and expires while paused, returns
        without changing state so callers can re-check cancellation flags.
        """
        while True:
            with self._lock:
                if self._stop_requested:
                    raise KeyboardInterrupt
                if self._state == RunState.PAUSING:
                    self._state = RunState.PAUSED
                state = self._state
            if state != RunState.PAUSED:
                return
            # In slices: a signal handler sets only the flag and wakes nobody.
            deadline = None if timeout is None else time.monotonic() + timeout
            while not self._stop_requested:
                left = _STOP_POLL if deadline is None else deadline - time.monotonic()
                if left <= 0 or self._resume_event.wait(timeout=min(_STOP_POLL, left)):
                    break
            with self._lock:
                if self._stop_requested:
                    raise KeyboardInterrupt
            if timeout is not None:
                return

    # -- counters & progress ---------------------------------------------

    def set_counter(self, key: str, value: int) -> None:
        """Set the named counter to an absolute value."""
        with self._lock:
            self._counters[key] = value

    def increment(self, key: str, by: int = 1) -> None:
        """Add ``by`` to the named counter, defaulting it to 0 if unset."""
        with self._lock:
            self._counters[key] = self._counters.get(key, 0) + by

    def set_current(self, path: str | None) -> None:
        """Record the item currently being processed, or ``None`` when idle."""
        with self._lock:
            self._current_item = path

    def record_item(
        self,
        path: str,
        status: str,
        error: str | None = None,
        detail: str | None = None,
    ) -> None:
        """Append a processed item to the recent ring buffer, tracking errors."""
        entry: dict[str, Any] = {
            "path": path,
            "status": status,
            "at": _utcnow_iso(),
        }
        if error:
            entry["error"] = error
        if detail:
            entry["detail"] = detail
        with self._lock:
            self._recent.append(entry)
            if error:
                self._last_error = error

    # -- snapshot ---------------------------------------------------------

    def snapshot(self) -> dict[str, Any]:
        """Return a consistent copy of the session for the dashboard JSON.

        Keys: ``run_id``, ``command``, ``state``, ``counters``,
        ``current_item``, ``started_at``, ``last_error``, ``web_url``,
        ``recent``.
        """
        with self._lock:
            return {
                "run_id": self.run_id,
                "command": self.command,
                "state": self._state.value,
                "stop_requested": self._stop_requested,
                "counters": dict(self._counters),
                "current_item": self._current_item,
                "started_at": self.started_at,
                "last_error": self._last_error,
                "web_url": self.web_url,
                "recent": list(self._recent),
            }
