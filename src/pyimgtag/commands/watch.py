"""Handler for the ``watch`` subcommand: continuous incremental tagging.

``watch`` is a polling loop around the exact ``run`` pipeline: every
``--interval`` seconds it re-scans the source, waits for files to be
*stable* (same size + mtime across two consecutive polls, so half-copied
imports are never tagged), and feeds only the files that are new or changed
into :func:`pyimgtag.commands.run._tag` with ``--skip-existing``
semantics. Nominatim rate limiting, write-back gating, dedup, and the
dashboard therefore behave exactly as in ``run`` — this module adds the
loop, the stability gate, a single-instance lock, and graceful shutdown.
"""

from __future__ import annotations

import argparse
import contextlib
import errno
import os
import signal
import sys
import time
from collections.abc import Iterator
from contextlib import ExitStack
from pathlib import Path
from typing import Any

from pyimgtag import run_registry
from pyimgtag.commands import run as _run
from pyimgtag.geocoder import ReverseGeocoder
from pyimgtag.models import ImageResult
from pyimgtag.progress_db import ProgressDB
from pyimgtag.prompt_template import PromptTemplateError
from pyimgtag.run_session import RunSession
from pyimgtag.vocabulary import Vocabulary, VocabularyError

__all__ = ["WatchLock", "WatchLockHeld", "cmd_watch", "lock_path_for_db"]

Signature = tuple[int, float]


# --- single-instance lock --------------------------------------------------


class WatchLockHeld(RuntimeError):
    """Another live ``watch`` process owns the lock."""

    def __init__(self, path: Path, pid: int) -> None:
        super().__init__(f"another pyimgtag watch (pid {pid}) is already using this DB: {path}")
        self.path = path
        self.pid = pid


def _pid_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    if sys.platform == "win32":
        # On Windows, os.kill(pid, 0) sends CTRL_C_EVENT instead of probing
        # liveness. Query the process exit code via Win32 OpenProcess instead.
        import ctypes

        PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
        STILL_ACTIVE = 259
        kernel32 = ctypes.windll.kernel32  # type: ignore[attr-defined]
        handle = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, int(pid))
        if not handle:
            # ERROR_ACCESS_DENIED (5) means the process exists under another user.
            return bool(ctypes.get_last_error() == 5 or kernel32.GetLastError() == 5)
        try:
            exit_code = ctypes.c_ulong()
            if not kernel32.GetExitCodeProcess(handle, ctypes.byref(exit_code)):
                return False
            return exit_code.value == STILL_ACTIVE
        finally:
            kernel32.CloseHandle(handle)
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True  # exists, owned by someone else
    except OSError:
        return False
    return True


def lock_path_for_db(db_path: str | Path | None) -> Path:
    """``progress.db`` -> ``progress.db.watch.lock`` (default DB when ``None``)."""
    if db_path is None:
        db_path = Path.home() / ".cache" / "pyimgtag" / "progress.db"
    p = Path(db_path).expanduser()
    return p.with_name(p.name + ".watch.lock")


#: Errors of a file system that has no file locks.
_NO_LOCK_SUPPORT = {errno.ENOLCK, errno.ENOSYS, errno.EINVAL, errno.ENOTSUP, errno.EOPNOTSUPP}
#: Windows locks a byte range for reading too, so lock one far behind the PID.
_LOCK_OFFSET = 1 << 30


def _lock_file(fd: int) -> bool | None:
    """Lock *fd* until it is closed. None when the file system cannot lock."""
    try:
        if sys.platform == "win32":
            import msvcrt

            os.lseek(fd, _LOCK_OFFSET, os.SEEK_SET)
            msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
        else:
            import fcntl

            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError as exc:
        if exc.errno in _NO_LOCK_SUPPORT:
            return None
        if isinstance(exc, (BlockingIOError, PermissionError)) or exc.errno == errno.EDEADLK:
            return False
        raise
    return True


#: Seconds to wait for another ``watch`` that is just taking the lock.
_CLAIM_WAIT = 5.0


class WatchLock:
    """A lock file that the operating system frees when its process ends.

    The PID in it is for the message only: after a crash or a restart the same
    number can belong to another program. Just where the file system has no
    locks, a live PID counts as a holder.
    """

    def __init__(self, path: Path) -> None:
        self.path = path
        self._fd: int | None = None

    def acquire(self) -> None:
        """Take the lock.

        Raises:
            WatchLockHeld: Another live process has it.
            OSError: The lock file cannot be written.
        """
        self.path.parent.mkdir(parents=True, exist_ok=True)
        for _attempt in range(100):
            fd = os.open(self.path, os.O_RDWR | os.O_CREAT, 0o600)
            try:
                locked = _lock_file(fd)
                with self._claimed() if locked is None else contextlib.nullcontext():
                    taken = self._take(fd, locked)
            except BaseException:
                os.close(fd)
                raise
            if taken:
                self._fd = fd
                return
            os.close(fd)
        raise OSError(f"cannot lock {self.path}: it is replaced all the time")

    def _take(self, fd: int, locked: bool | None) -> bool:
        """Write our PID. False when the last holder removed this file just now."""
        holder = self._read_pid()
        if locked is None:
            held = holder not in (None, os.getpid()) and _pid_alive(holder or 0)
        else:
            held = not locked
        if held:
            raise WatchLockHeld(self.path, holder or -1)
        if not self._is_current(fd):
            return False
        os.ftruncate(fd, 0)
        os.lseek(fd, 0, os.SEEK_SET)
        os.write(fd, str(os.getpid()).encode())
        return True

    @contextlib.contextmanager
    def _claimed(self) -> Iterator[None]:
        """Let one process at a time look at the PID and replace it.

        Every file system can create a file exclusively. It is there for a
        moment only, so one that stays was left by a crash in that moment. It is
        not removed here: two processes could do that after each other.
        """
        claim = self.path.with_name(self.path.name + ".claim")
        deadline = time.monotonic() + _CLAIM_WAIT
        while True:
            try:
                os.close(os.open(claim, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600))
                break
            except (FileExistsError, PermissionError) as exc:
                if isinstance(exc, PermissionError) and sys.platform != "win32":
                    raise  # Windows says this while the file is being removed
                if time.monotonic() > deadline:
                    raise OSError(
                        f"cannot lock {self.path}: {claim} is in the way. Delete it if no "
                        "other watch is starting"
                    ) from None
                time.sleep(0.05)
        try:
            yield
        finally:
            claim.unlink(missing_ok=True)

    def _is_current(self, fd: int) -> bool:
        if sys.platform == "win32":
            # Nobody can remove a file that is open there, and fstat() and stat()
            # do not always give the same ids.
            return True
        try:
            return os.path.samestat(os.fstat(fd), os.stat(self.path))
        except FileNotFoundError:
            return False

    def _read_pid(self) -> int | None:
        try:
            return int(self.path.read_text(encoding="utf-8").strip() or "0")
        except (OSError, ValueError):
            return None

    def release(self) -> None:
        if self._fd is None:
            return
        fd, self._fd = self._fd, None
        ours = self._read_pid() == os.getpid()
        if sys.platform == "win32":
            os.close(fd)  # an open file cannot be removed there
        if ours:
            # On Windows the next holder may have it open already: then it stays.
            with contextlib.suppress(FileNotFoundError, PermissionError):
                self.path.unlink()
        if sys.platform != "win32":
            os.close(fd)

    def __enter__(self) -> WatchLock:
        self.acquire()
        return self

    def __exit__(self, *exc: object) -> None:
        self.release()


# --- helpers -----------------------------------------------------------------


def _signature(path: Path) -> Signature | None:
    try:
        st = path.stat()
    except OSError:
        return None
    return (st.st_size, st.st_mtime)


def _log(msg: str) -> None:
    print(f"[watch] {msg}", file=sys.stderr, flush=True)


def _validate_watch_args(args: argparse.Namespace, parser: argparse.ArgumentParser) -> None:
    if getattr(args, "dry_run", False):
        parser.error("watch needs the progress DB; --dry-run is not supported")
    if getattr(args, "no_cache", False):
        parser.error("watch needs the progress DB; --no-cache is not supported")
    if args.interval <= 0:
        parser.error("--interval must be > 0 seconds")
    if args.max_cycles < 0:
        parser.error("--max-cycles must be >= 0")


class _Watcher:
    """One ``watch`` invocation: owns the poll loop and per-cycle state."""

    def __init__(
        self,
        args: argparse.Namespace,
        session: RunSession,
        prompt_builder: Any,
        extensions: set[str],
        vocabulary: Vocabulary | None = None,
        video_extensions: set[str] | None = None,
    ) -> None:
        self.args = args
        self.session = session
        self.prompt_builder = prompt_builder
        self.extensions = extensions
        self.vocabulary = vocabulary
        self.video_extensions = video_extensions or set()
        self.previous: dict[str, Signature] = {}
        # Files that errored, keyed by the signature that errored — skipped
        # until they change so a persistently failing file does not hit the
        # model every cycle.
        self.failed: dict[str, Signature] = {}
        self.cycles = 0
        self.interrupted = False

    def _candidates(self, files: list[Path]) -> tuple[list[Path], int]:
        """Return ``(stable_new_or_changed, pending_unstable_count)``."""
        snapshot: dict[str, Signature] = {}
        stable: list[Path] = []
        pending = 0
        for f in files:
            sig = _signature(f)
            if sig is None:
                continue
            key = str(f)
            snapshot[key] = sig
            if self.previous.get(key) == sig:
                stable.append(f)
            else:
                pending += 1
        self.previous = snapshot
        # Drop failure memory for files that vanished or changed.
        self.failed = {k: s for k, s in self.failed.items() if snapshot.get(k) == s}

        todo: list[Path] = []
        # Opening can wait a long time for another process; a stop ends it.
        with ProgressDB(db_path=self.args.db, stop_requested=self.session.is_stop_requested) as db:
            for f in stable:
                key = str(f)
                if key in self.failed:
                    continue
                if not db.is_complete_cached(f):
                    todo.append(f)
        return todo, pending

    def _tag(self, todo: list[Path], source_type: str, total: int) -> dict[str, int]:
        client = _run._create_image_client(self.args, self.args.backend, self.prompt_builder)
        stats = _run._new_stats(total)
        if client is None:
            stats["model_failures"] = len(todo)
            return stats
        results: list[ImageResult] = []
        # This cycle created the client, geocoder and database, so it closes
        # them, exactly once, whatever happens in between.
        with ExitStack() as owned:
            owned.callback(client.close)
            geocoder = ReverseGeocoder(cache_dir=self.args.cache_dir)
            owned.callback(geocoder.close)
            progress_db = ProgressDB(
                db_path=self.args.db, stop_requested=self.session.is_stop_requested
            )
            owned.callback(progress_db.close)
            phash_map: dict[str, str] = {}
            skipped_dedup: set[str] = set()
            if self.args.dedup:
                phash_map, skipped_dedup = _run._compute_dedup_map(todo, self.args.dedup_threshold)
            self.interrupted = _run._tag(
                _run._RunContext(
                    files=todo,
                    source_type=source_type,
                    args=self.args,
                    client=client,
                    geocoder=geocoder,
                    progress_db=progress_db,
                    phash_map=phash_map,
                    skipped_dedup=skipped_dedup,
                    results=results,
                    stats=stats,
                    session=self.session,
                    use_threaded=False,
                    vocabulary=self.vocabulary,
                )
            )
        for r in results:
            if r.processing_status != "ok":
                sig = self.previous.get(r.file_path)
                if sig is not None:
                    self.failed[r.file_path] = sig
        return stats

    def cycle(self) -> bool:
        """Run one poll cycle. Returns ``False`` when the loop should end."""
        self.cycles += 1
        scan = _run._scan_files(self.args, self.extensions)
        if isinstance(scan, int):
            _log(f"cycle {self.cycles}: scan failed (see error above); retrying next interval")
            self.session.set_counter("cycles", self.cycles)
            return True
        source_type, files = scan
        video_exts = getattr(self, "video_extensions", None)
        if video_exts:
            from pyimgtag.scanner import partition_media

            images, videos = partition_media(files, video_extensions=video_exts)
            files = images + videos
        if getattr(self.args, "newest_first", False) and files:
            _run._sort_newest_first(files)
        todo, pending = self._candidates(files)
        stats = self._tag(todo, source_type, len(files)) if todo else _run._new_stats(len(files))
        summary = {
            "cycles": self.cycles,
            "checked": len(files),
            "pending": pending,
            "new": len(todo),
            "tagged": stats["processed"],
            "errors": stats["model_failures"],
        }
        writes = ""
        if _run._writes_requested(self.args):
            summary["written"] = (
                stats["metadata_written"] + stats["sidecars_written"] + stats["written_back"]
            )
            summary["write_failures"] = (
                stats["metadata_write_failures"] + stats["write_back_failures"]
            )
            writes = f" · written {summary['written']} · write failures {summary['write_failures']}"
        for k, v in summary.items():
            self.session.set_counter(k, v)
        self.session.set_current(None)
        _log(
            f"cycle {summary['cycles']}: checked {summary['checked']:,} · "
            f"pending {summary['pending']} · new {summary['new']} · "
            f"tagged {summary['tagged']} · errors {summary['errors']}{writes}"
        )
        if self.interrupted or self.session.is_stop_requested():
            return False
        return not (self.args.max_cycles and self.cycles >= self.args.max_cycles)


_PATH_OPTIONS = (
    "--input-dir",
    "--photos-library",
    "--db",
    "--cache-dir",
    "--vocabulary",
    "--prompt-template",
    "--output-json",
    "--output-csv",
)


def _with_absolute_paths(argv: list[str], args: argparse.Namespace) -> list[str]:
    """Return *argv* with its relative paths and those with a ``~`` made absolute.

    A service does not start in the folder where it was installed: launchd uses
    ``/`` and systemd the home directory. And not every option expands a ``~``,
    which is then left to a shell that a service does not have.
    """

    def absolute(path: str) -> str:
        return os.path.abspath(os.path.expanduser(path))

    paths = {}
    for option in _PATH_OPTIONS:
        value = getattr(args, option[2:].replace("-", "_"), None)
        if value:
            paths[option] = value
    found = list(argv)
    for index, word in enumerate(argv):
        name, equals, value = word.partition("=")
        if not name.startswith("--") or len(name) < 3:
            continue
        # argparse accepts the beginning of an option too, such as --input.
        for option, wanted in paths.items():
            if not option.startswith(name):
                continue
            if equals and value == wanted:
                found[index] = f"{name}={absolute(wanted)}"
            elif not equals and argv[index + 1 : index + 2] == [wanted]:
                found[index + 1] = absolute(wanted)
    return found


def cmd_watch(args: argparse.Namespace, parser: argparse.ArgumentParser) -> int:
    """Execute the watch subcommand."""
    from pyimgtag import service_units

    if getattr(args, "uninstall_service", False):
        return service_units.uninstall_service()
    if getattr(args, "install_service", False):
        if not args.input_dir and not args.photos_library:
            parser.error("one of the arguments --input-dir --photos-library is required")
        raw_argv = getattr(args, "_argv", None)
        if not isinstance(raw_argv, list):
            raw_argv = sys.argv[1:]
        named_db = any(a == "--db" or a.startswith("--db=") for a in raw_argv)
        if args.db and not named_db:
            # The service will not see this shell's PYIMGTAG_DB: bake it in.
            raw_argv = [*raw_argv, "--db", args.db]
        raw_argv = _with_absolute_paths(raw_argv, args)
        return service_units.install_service(raw_argv, force=getattr(args, "force", False))

    _validate_watch_args(args, parser)
    if _run._validate_run_args(args, parser) is not None:
        return 1
    # watch is incremental by definition.
    args.skip_existing = True
    args.no_cache = False
    extensions = {e.strip().lstrip(".").lower() for e in args.extensions.split(",") if e.strip()}
    active_video_exts: set[str] = set()
    if getattr(args, "include_video", False):
        from pyimgtag.video import DEFAULT_VIDEO_EXTENSIONS, ffmpeg_available

        raw_video = getattr(args, "video_extensions", None)
        video_exts = (
            {e.strip().lstrip(".").lower() for e in raw_video.split(",") if e.strip()}
            if raw_video
            else set(DEFAULT_VIDEO_EXTENSIONS)
        )
        if ffmpeg_available():
            extensions |= video_exts
            active_video_exts = video_exts
        else:
            print(
                "Warning: --include-video needs ffmpeg and ffprobe on PATH; "
                "videos will be skipped. Install ffmpeg to tag them.",
                file=sys.stderr,
            )
    backend = getattr(args, "backend", "ollama")
    args.backend = backend if isinstance(backend, str) else "ollama"

    try:
        prompt_builder, vocabulary = _run._resolve_prompt_options(args)
    except (VocabularyError, PromptTemplateError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1

    lock = WatchLock(lock_path_for_db(args.db))
    try:
        lock.acquire()
    except (WatchLockHeld, OSError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1

    from pyimgtag.webapp.bootstrap import start_dashboard_for

    session, dashboard = start_dashboard_for(args, command="watch")
    if session is None:
        # No dashboard: still use a session so SIGTERM/SIGINT and the
        # stop button share one cooperative stop path between images.
        session = RunSession(command="watch")
        run_registry.set_current(session)
    session.mark_running()

    def _on_signal(signum: int, _frame: object) -> None:
        # Write directly to fd 2 (avoiding buffered sys.stderr reentrancy) and
        # set a plain flag: no lock, no Event, which could deadlock here.
        msg = f"[watch] received signal {signum}; finishing the in-flight image then exiting\n"
        try:
            os.write(2, msg.encode("utf-8", "replace"))
        except OSError:
            # stderr may be closed; the message is optional, stopping is not.
            pass
        session.request_stop_from_signal()

    previous_handlers: dict[int, Any] = {}
    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            previous_handlers[sig] = signal.signal(sig, _on_signal)
        except (ValueError, OSError):  # not on the main thread / unsupported
            pass

    watcher = _Watcher(
        args,
        session,
        prompt_builder,
        extensions,
        vocabulary,
        video_extensions=active_video_exts,
    )
    _log(
        f"watching {args.input_dir or args.photos_library} every {args.interval:g}s "
        f"(lock {lock.path})"
    )
    exit_code = 0
    try:
        while True:
            if session.is_stop_requested():
                break
            try:
                session.wait_if_paused()
                keep_going = watcher.cycle()
            except KeyboardInterrupt:
                keep_going = False
                watcher.interrupted = True
            if not keep_going:
                break
            deadline = time.monotonic() + args.interval
            while True:
                if session.is_stop_requested():
                    break
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    break
                time.sleep(min(0.5, remaining))
            if session.is_stop_requested():
                break
        if watcher.interrupted or session.is_stop_requested():
            session.mark_interrupted()
            _log("stopped")
        else:
            session.mark_completed()
    finally:
        for signum, handler in previous_handlers.items():
            try:
                signal.signal(signum, handler)
            except (ValueError, OSError):
                pass  # not on the main thread / unsupported; nothing to restore
        if dashboard is not None:
            dashboard.stop()
        run_registry.set_current(None)
        lock.release()
    return exit_code
