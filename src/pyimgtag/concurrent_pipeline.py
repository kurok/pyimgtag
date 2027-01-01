"""Bounded, order-preserving worker pool for the tagging and judging loops.

The pipeline exists so that ``run`` and ``judge`` can issue several model
requests at once without giving up any of the guarantees the serial loop
provides:

* **Single writer.** Worker threads only *compute* (EXIF read, HEIC/resize,
  geocode, model call). Every SQLite write, progress print, and output-file
  append happens on the calling (main) thread, exactly as before.
* **Scan order.** Results are handed to ``finalize`` in submission order via a
  reorder buffer keyed by sequence number, so JSON/CSV/JSONL rows and EXIF
  write-back stay deterministic and diffable at any ``-j``.
* **Bounded memory.** At most ``2 * jobs`` items are in flight; a 50k-image
  library never materialises 50k futures.
* **Cooperative pause / interrupt.** The pause gate is honoured before every
  *new* submission (in-flight calls finish, no new ones start), and
  Ctrl-C (see :class:`_CtrlC`) cancels everything still queued, drains what is
  already running, finalizes it, and reports ``interrupted=True``.

The module is deliberately free of pyimgtag domain types so it can be tested
with plain fakes.
"""

from __future__ import annotations

import contextlib
import logging
import math
import os
import signal
import threading
import time
from collections.abc import Callable, Iterable, Iterator
from concurrent.futures import FIRST_COMPLETED, Future, ThreadPoolExecutor, wait
from typing import Any, TypeVar

logger = logging.getLogger(__name__)

T = TypeVar("T")
R = TypeVar("R")

#: Auto (``-j 0``) concurrency for a local/remote Ollama server. Ollama
#: serialises requests per model unless ``OLLAMA_NUM_PARALLEL`` is raised, so a
#: modest default avoids queueing requests that only add latency.
AUTO_JOBS_OLLAMA = 2

#: Upper bound for auto (``-j 0``) concurrency on hosted APIs.
AUTO_JOBS_CLOUD_CAP = 8


class _Skipped:
    """Sentinel for a sequence slot that must not reach ``finalize``."""

    __slots__ = ()


_SKIPPED = _Skipped()


def resolve_jobs(value: Any, backend: str | None = None) -> int:
    """Turn a raw ``--jobs`` value into an effective worker count.

    Args:
        value: The parsed ``--jobs`` value. ``0`` means auto; anything that is
            not a plain ``int`` (e.g. a ``MagicMock`` from a test namespace)
            falls back to ``1`` so the serial path stays the default.
        backend: Vision backend name; ``"ollama"`` gets a smaller auto default
            than the hosted APIs.

    Returns:
        The number of worker threads to use (always ``>= 1``).
    """
    if isinstance(value, bool) or not isinstance(value, int):
        return 1
    if value == 0:
        if backend == "ollama":
            return AUTO_JOBS_OLLAMA
        return min(AUTO_JOBS_CLOUD_CAP, os.cpu_count() or 1)
    return max(1, value)


def resolve_max_rps(value: Any) -> float | None:
    """Return a finite positive requests-per-second cap, or ``None`` for unlimited."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    rate = float(value)
    return rate if math.isfinite(rate) and rate > 0 else None


class RateLimiter:
    """Thread-safe token bucket used as the process-wide ``--max-rps`` valve."""

    def __init__(self, rate: float, burst: float | None = None) -> None:
        """Create a limiter allowing ``rate`` acquisitions per second.

        Args:
            rate: Sustained requests per second; must be finite and positive.
            burst: Bucket capacity; must be finite and positive when provided.
                Defaults to ``max(1.0, rate)``.
        """
        if isinstance(rate, bool) or not math.isfinite(rate) or rate <= 0:
            raise ValueError("rate must be a finite positive number")
        self._rate = float(rate)
        if burst is not None:
            if isinstance(burst, bool) or not math.isfinite(burst) or burst <= 0:
                raise ValueError("burst must be a finite positive number")
            self._capacity = float(burst)
        else:
            self._capacity = max(1.0, self._rate)
        self._tokens = self._capacity
        self._updated = time.monotonic()
        self._lock = threading.Lock()

    def acquire(self, tokens: float = 1.0) -> float:
        """Block until ``tokens`` are available; return the seconds slept."""
        if (
            isinstance(tokens, bool)
            or not math.isfinite(tokens)
            or tokens < 0
            or tokens > self._capacity
        ):
            raise ValueError("tokens must be finite and between 0 and burst capacity")
        if tokens == 0:
            return 0.0
        slept = 0.0
        while True:
            with self._lock:
                now = time.monotonic()
                self._tokens = min(
                    self._capacity, self._tokens + (now - self._updated) * self._rate
                )
                self._updated = now
                if self._tokens >= tokens:
                    self._tokens -= tokens
                    return slept
                delay = (tokens - self._tokens) / self._rate
            time.sleep(delay)
            slept += delay


_global_limiter: RateLimiter | None = None
_global_limiter_lock = threading.Lock()


def set_global_rate_limit(rps: float | None) -> None:
    """Install (or clear, with ``None``) the process-wide model-request limiter.

    Called once per ``run``/``judge`` invocation from the parsed ``--max-rps``.
    Every vision client acquires from this bucket before its HTTP call, so the
    cap holds across all worker threads regardless of ``-j``.
    """
    global _global_limiter
    with _global_limiter_lock:
        _global_limiter = (
            RateLimiter(rps)
            if rps is not None and not isinstance(rps, bool) and math.isfinite(rps) and rps > 0
            else None
        )


def get_global_rate_limit() -> RateLimiter | None:
    """Return the installed process-wide limiter, if any."""
    with _global_limiter_lock:
        return _global_limiter


def acquire_global_rate_limit() -> None:
    """Block until the process-wide limiter allows one more request."""
    limiter = get_global_rate_limit()
    if limiter is not None:
        limiter.acquire()


def _publish(session: Any, in_flight: int, jobs: int) -> None:
    if session is None:
        return
    session.set_counter("in_flight", in_flight)
    session.set_counter("jobs", jobs)


class _CtrlC:
    """Holds back Ctrl-C while the main thread shares locks with the workers.

    A ``KeyboardInterrupt`` can be raised right after such a lock was taken and
    leave it taken, and then no worker can ever report its result. So the first
    Ctrl-C only sets a flag that :meth:`check` turns into the exception. It is
    raised at once inside :meth:`allowed`, and the second time anywhere.

    Does nothing off the main thread or when the program has its own handler.
    """

    def __init__(self) -> None:
        self._pressed = False
        self._allowed = False
        self._installed = False

    def __enter__(self) -> _CtrlC:
        if (
            threading.current_thread() is threading.main_thread()
            and signal.getsignal(signal.SIGINT) is signal.default_int_handler
        ):
            signal.signal(signal.SIGINT, self._handle)
            self._installed = True
        return self

    def __exit__(self, *exc: object) -> None:
        if self._installed:
            signal.signal(signal.SIGINT, signal.default_int_handler)

    def _handle(self, _signum: int, _frame: object) -> None:
        again, self._pressed = self._pressed, True
        if again or self._allowed:
            raise KeyboardInterrupt

    def check(self) -> None:
        """Raise the ``KeyboardInterrupt`` that was held back, if any."""
        if self._pressed:
            raise KeyboardInterrupt

    @contextlib.contextmanager
    def allowed(self) -> Iterator[None]:
        """Let Ctrl-C through at once: no lock is shared with a worker here."""
        self._allowed = True
        try:
            yield
        finally:
            self._allowed = False


#: Seconds between two looks at a held back Ctrl-C while waiting for a result.
_INTERRUPT_POLL = 0.2


def run_pipeline(
    items: Iterable[T],
    prepare: Callable[[T], R | None],
    finalize: Callable[[int, T, R], None],
    *,
    jobs: int,
    session: Any = None,
    on_interrupt: Callable[[], None] | None = None,
    should_stop: Callable[[], bool] | None = None,
    remaining_budget: Callable[[], int] | None = None,
    describe: Callable[[T], str] | None = None,
) -> bool:
    """Run ``prepare`` over ``items`` concurrently, ``finalize`` them in order.

    Args:
        items: Work items, consumed lazily in scan order.
        prepare: Worker-side callable. Must not touch the progress DB or print
            progress. Returning ``None`` means "filtered out" — the item's
            sequence slot is retired without calling ``finalize``.
        finalize: Main-thread callable invoked as ``finalize(seq, item, result)``
            strictly in submission order for every non-``None`` result.
        jobs: Worker-thread count (values below 1 are clamped to 1).
        session: Optional :class:`~pyimgtag.run_session.RunSession`. Its pause
            gate is consulted before each new submission and the ``in_flight``
            / ``jobs`` counters are published for the dashboard.
        on_interrupt: Called once when ``KeyboardInterrupt`` reaches the loop,
            before pending futures are cancelled.
        should_stop: Consulted before each new submission; when it returns
            ``True`` no further items are submitted (already in-flight items
            still complete and are finalized).
        describe: Maps an item to the label published via ``set_current``.

    Returns:
        ``True`` if the run was interrupted, ``False`` if it drained normally.
    """
    jobs = max(1, jobs)
    max_pending = jobs * 2
    iterator = iter(items)
    pending: dict[Future, int] = {}
    items_by_seq: dict[int, T] = {}
    buffer: dict[int, Any] = {}
    next_seq = 0
    submit_seq = 0
    exhausted = False
    interrupted = False

    def _flush(draining: bool = False) -> None:
        # ``next_seq`` advances *before* the callback so a KeyboardInterrupt
        # raised inside ``finalize`` can neither re-run it nor wedge the buffer.
        nonlocal next_seq
        while next_seq in buffer:
            if not draining:
                ctrl_c.check()  # before the result is taken, so none is lost
            result = buffer.pop(next_seq)
            item = items_by_seq.pop(next_seq)
            seq = next_seq
            next_seq += 1
            if result is not _SKIPPED and result is not None:
                with contextlib.nullcontext() if draining else ctrl_c.allowed():
                    finalize(seq, item, result)

    ctrl_c = _CtrlC()
    executor = ThreadPoolExecutor(max_workers=jobs, thread_name_prefix="pyimgtag-worker")
    with ctrl_c:
        try:
            try:
                while True:
                    while not exhausted:
                        if should_stop is not None and should_stop():
                            exhausted = True
                            break
                        in_flight = len(pending) + sum(
                            1 for v in buffer.values() if v is not _SKIPPED and v is not None
                        )
                        cap = max_pending
                        if remaining_budget is not None:
                            budget = remaining_budget()
                            if budget <= 0:
                                exhausted = True
                                break
                            cap = min(cap, budget)
                        if in_flight >= cap:
                            break
                        try:
                            with ctrl_c.allowed():
                                ctrl_c.check()
                                if session is not None:
                                    session.wait_if_paused()
                                item = next(iterator)
                        except StopIteration:
                            exhausted = True
                            break
                        if session is not None and describe is not None:
                            session.set_current(describe(item))
                        pending[executor.submit(prepare, item)] = submit_seq
                        items_by_seq[submit_seq] = item
                        submit_seq += 1
                    if not pending:
                        ctrl_c.check()
                        break
                    _publish(session, len(pending), jobs)
                    done: set[Future] = set()
                    while not done:
                        ctrl_c.check()
                        done, _ = wait(
                            list(pending), timeout=_INTERRUPT_POLL, return_when=FIRST_COMPLETED
                        )
                    for future in done:
                        buffer[pending.pop(future)] = future.result()
                    _flush()
            except KeyboardInterrupt:
                interrupted = True
                if on_interrupt is not None:
                    on_interrupt()
                # Drop everything still queued, let running calls land, then
                # finalize every result that did complete so the DB and the output
                # files agree on exactly what was processed.
                executor.shutdown(wait=True, cancel_futures=True)
                for future, seq in pending.items():
                    if future.cancelled():
                        buffer[seq] = _SKIPPED
                        continue
                    try:
                        buffer[seq] = future.result()
                    except Exception as exc:  # noqa: BLE001 — save completed siblings before exiting
                        logger.warning("Worker failed while draining after interrupt: %s", exc)
                        buffer[seq] = _SKIPPED
                pending.clear()
                _flush(draining=True)
        finally:
            executor.shutdown(wait=True)
            _publish(session, 0, jobs)
            if session is not None:
                session.set_current(None)
    return interrupted
