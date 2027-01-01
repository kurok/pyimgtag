"""Handler for the ``judge`` subcommand — photo quality scoring."""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import TYPE_CHECKING, Any

from pyimgtag import run_registry
from pyimgtag.applescript_writer import write_to_photos
from pyimgtag.cloud_clients import CloudClientError, ImageClient, make_image_client
from pyimgtag.concurrent_pipeline import (
    resolve_jobs,
    resolve_max_rps,
    run_pipeline,
    set_global_rate_limit,
)
from pyimgtag.exit_codes import exit_code_for
from pyimgtag.judge_scorer import compute_scores
from pyimgtag.models import JudgeResult, JudgeScores
from pyimgtag.ollama_client import DEFAULT_OLLAMA_MODEL, OllamaClient
from pyimgtag.output_writer import output_path_problem
from pyimgtag.preflight import check_ollama, check_ollama_model
from pyimgtag.scanner import scan_directory, scan_photos_library
from pyimgtag.webapp.bootstrap import start_dashboard_for

if TYPE_CHECKING:
    pass


def _score_label(score: int) -> str:
    if score >= 9:
        return "outstanding"
    if score >= 8:
        return "strong"
    if score >= 7:
        return "solid"
    if score >= 5:
        return "acceptable"
    return "weak"


def _print_brief(result: JudgeResult, idx: int, total: int) -> None:
    """Single line per image. The model's natural-language ``reason`` is
    intentionally NOT printed here — it's only for ``--verbose`` and the
    web UI, never tags or EXIF."""
    label = _score_label(result.weighted_score)
    print(f"[{idx}/{total}] {result.file_name} → {result.weighted_score}/10 {label}")


def _print_verbose(result: JudgeResult, idx: int, total: int) -> None:
    print(f"[{idx}/{total}] {result.file_name}")
    print(f"  Score:   {result.weighted_score}/10")
    if result.scores.reason:
        print(f"  Reason:  {result.scores.reason}")
    elif result.scores.verdict:
        print(f"  Verdict: {result.scores.verdict}")


def _result_to_dict(result: JudgeResult) -> dict[str, Any]:
    scores = result.scores
    return {
        "file_path": result.file_path,
        "file_name": result.file_name,
        "score": scores.score,
        "weighted_score": result.weighted_score,
        "core_score": result.core_score,
        "visible_score": result.visible_score,
        "verdict": scores.verdict,
        "reason": scores.reason,
    }


_JudgeItem = tuple[int, Path]


def _judge_concurrent(
    files: list[Path],
    client: ImageClient,
    jobs: int,
    session: Any,
    skip_judged: bool,
    db: Any,
    finalize: Callable[[int, Path, JudgeScores | None, str | None], None],
    args: Any = None,
    tally: dict[str, int] | None = None,
) -> bool:
    """Score ``files`` with ``jobs`` in-flight model calls. True if interrupted.

    Workers only call ``judge_image``; the already-judged DB lookup, the score
    persistence, the write-back, and the printing all stay on this thread, and
    the pipeline hands results back in scan order so ``[i/N]`` lines and DB
    writes match a serial run.
    """

    def _items() -> Iterator[_JudgeItem]:
        for idx, file_path in enumerate(files, start=1):
            if skip_judged and db.get_judge_result(str(file_path)) is not None:
                if session is not None:
                    session.increment("skipped_already_judged")
                if tally is not None:
                    tally["already_judged"] += 1
                continue
            yield idx, file_path

    def _prepare(item: _JudgeItem) -> tuple[int, Path, JudgeScores | None, str | None]:
        # The reason is read on the worker thread that made the call:
        # clients keep ``last_error`` per thread.
        return (item[0], item[1], *_judge_path(client, item[1], args))

    def _finalize(
        _seq: int, _item: _JudgeItem, done: tuple[int, Path, JudgeScores | None, str | None]
    ) -> None:
        finalize(*done)

    def _on_interrupt() -> None:
        if session is not None:
            session.mark_interrupted()
        print("\nInterrupted.", file=sys.stderr)

    return run_pipeline(
        _items(),
        _prepare,
        _finalize,
        jobs=jobs,
        session=session,
        on_interrupt=_on_interrupt,
        describe=lambda item: str(item[1]),
    )


def _failure_reason(client: Any) -> str:
    reason = getattr(client, "last_error", None)
    return reason if isinstance(reason, str) and reason else "unknown error"


def _judge_path(
    client: Any, file_path: Path, args: argparse.Namespace
) -> tuple[JudgeScores | None, str | None]:
    """Score one file, sampling a frame first when it is a clip.

    Returns ``(scores, None)`` on success, or ``(None, reason)`` with a short
    reason taken from the client's ``last_error``.

    v1 heuristic, and documented as one: the middle frame stands for the clip.
    A photo judge scores composition and exposure, which a single
    representative frame carries far better than an average over three would --
    averaging three compositions describes none of them.

    A clip that cannot be decoded scores as a normal failure (None) rather
    than taking the run down.
    """
    if not getattr(args, "include_video", False):
        return _judge_once(client, str(file_path))

    from pyimgtag.video import DEFAULT_VIDEO_EXTENSIONS, VideoToolError, extract_frames

    raw = getattr(args, "video_extensions", None)
    exts = (
        {e.strip().lstrip(".").lower() for e in raw.split(",") if e.strip()}
        if raw
        else DEFAULT_VIDEO_EXTENSIONS
    )
    if file_path.suffix.lstrip(".").lower() not in exts:
        return _judge_once(client, str(file_path))

    import shutil as _shutil

    temp_dir = None
    try:
        frames = extract_frames(file_path, count=1)
        temp_dir = frames[0].parent
        return _judge_once(client, str(frames[0]))
    except VideoToolError:
        return None, "clip could not be decoded"
    finally:
        if temp_dir is not None:
            _shutil.rmtree(temp_dir, ignore_errors=True)


def _judge_once(client: Any, path: str) -> tuple[JudgeScores | None, str | None]:
    scores = client.judge_image(path)
    if scores is None:
        return None, _failure_reason(client)
    return scores, None


def cmd_judge(args: argparse.Namespace, _db: Any) -> int:
    """Execute the judge subcommand (photo quality scoring).

    Args:
        args: Parsed CLI arguments.
        _db: Optional ``ProgressDB`` used to skip already-judged images and
            persist ``JudgeResult`` rows; ``None`` disables caching and
            persistence.

    Returns:
        Exit code: ``0`` on success (or nothing to do), ``1`` if interrupted
        or on a fatal scan, backend or output file error, ``3`` when every
        model call failed.
    """
    output = Path(args.output_json).expanduser() if args.output_json else None
    problem = output_path_problem(output) if output else None
    if problem:
        print(f"Error: {problem}", file=sys.stderr)
        return 1

    backend = getattr(args, "backend", "ollama")
    if not isinstance(backend, str):
        backend = "ollama"
    if backend == "ollama":
        # Same up-front checks and messages as `run`: server, then model.
        ok, msg = check_ollama(args.ollama_url)
        if ok:
            ok, msg = check_ollama_model(args.model or DEFAULT_OLLAMA_MODEL, args.ollama_url)
        if not ok:
            print(f"Error: {msg}", file=sys.stderr)
            return 1

    exts = {e.strip().lstrip(".").lower() for e in args.extensions.split(",") if e.strip()}
    video_extensions: set[str] = set()
    if getattr(args, "include_video", False):
        from pyimgtag.video import DEFAULT_VIDEO_EXTENSIONS, ffmpeg_available

        raw_video_exts = getattr(args, "video_extensions", None)
        video_extensions = (
            {e.strip().lstrip(".").lower() for e in raw_video_exts.split(",") if e.strip()}
            if raw_video_exts
            else set(DEFAULT_VIDEO_EXTENSIONS)
        )
        if not ffmpeg_available():
            print(
                "Warning: --include-video needs ffmpeg and ffprobe on PATH; "
                "videos will be skipped. Install ffmpeg to score them.",
                file=sys.stderr,
            )
            video_extensions = set()
        exts |= video_extensions

    if not getattr(args, "photos_library", None) and not getattr(args, "input_dir", None):
        print("Error: one of --input-dir or --photos-library is required", file=sys.stderr)
        return 1

    write_back = getattr(args, "write_back", False)
    write_back_mode = getattr(args, "write_back_mode", "overwrite")

    if getattr(args, "photos_library", None):
        try:
            files = scan_photos_library(
                args.photos_library,
                extensions=exts,
            )
        except (PermissionError, FileNotFoundError) as exc:
            print(f"Error scanning Photos library: {exc}", file=sys.stderr)
            return 1
    else:
        try:
            files = scan_directory(
                args.input_dir,
                extensions=exts,
                recursive=not getattr(args, "no_recursive", False),
            )
        except (PermissionError, FileNotFoundError) as exc:
            print(f"Error scanning directory: {exc}", file=sys.stderr)
            return 1

    if video_extensions and files:
        from pyimgtag.scanner import partition_media

        images, videos = partition_media(files, video_extensions=video_extensions)
        files = sorted([*images, *videos])

    if not files:
        print("No image files found.", file=sys.stderr)
        return 0

    if args.limit:
        files = files[: args.limit]

    try:
        ollama: ImageClient = make_image_client(
            backend,
            model=args.model,
            max_dim=args.max_dim,
            timeout=args.timeout,
            api_key=getattr(args, "api_key", None),
            api_base=args.ollama_url if backend == "ollama" else getattr(args, "api_base", None),
            # The name imported here, so tests patching it keep working.
            ollama_class=OllamaClient,
        )
    except CloudClientError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1

    results: list[JudgeResult] = []
    total = len(files)

    session, dashboard = start_dashboard_for(args, command="judge")
    jobs = resolve_jobs(getattr(args, "jobs", 1), backend)
    set_global_rate_limit(resolve_max_rps(getattr(args, "max_rps", None)))
    if jobs > 1:
        print(f"Concurrency: {jobs} in-flight model requests", file=sys.stderr)
    if session is not None:
        session.set_counter("scanned", total)
        session.set_counter("jobs", jobs)
        session.mark_running()

    if args.min_score is not None:
        # Every photo is judged; --min-score only hides the lower ones. So the
        # counter is the position among the judged photos, and its numbers
        # skip over what is hidden: say so once rather than leave gaps unexplained.
        print(
            f"Showing photos scoring {args.min_score:g} or more; [n/{total}] is the "
            f"position among all {total} judged.",
            file=sys.stderr,
        )

    attempts = {"called": 0, "failed": 0}
    tally = {"already_judged": 0, "below_min_score": 0}

    def _finalize(
        idx: int, file_path: Path, scores: JudgeScores | None, reason: str | None = None
    ) -> None:
        """Persist, filter, write back, and print one score — main thread only."""
        attempts["called"] += 1
        if scores is None:
            attempts["failed"] += 1
            reason = reason or "unknown error"
            print(
                f"  [{idx}/{total}] {file_path.name}: judge failed ({reason}), skipping",
                file=sys.stderr,
            )
            if session is not None:
                session.increment("judge_failed")
                session.record_item(str(file_path), "error", error=f"judge failed: {reason}")
            return

        weighted, core, visible = compute_scores(scores)
        result = JudgeResult(
            file_path=str(file_path),
            file_name=file_path.name,
            scores=scores,
            weighted_score=weighted,
            core_score=core,
            visible_score=visible,
        )

        # Persist every computed score — even below-threshold ones —
        # so --skip-judged reruns don't re-send filtered images to
        # the model. --min-score only filters display and write-back.
        if _db is not None:
            _db.save_judge_result(result)

        if args.min_score is not None and weighted < args.min_score:
            tally["below_min_score"] += 1
            if session is not None:
                session.increment("skipped_min_score")
            return

        results.append(result)

        if write_back and getattr(args, "photos_library", None):
            score_tag = f"score:{weighted}"
            err = write_to_photos(
                result.file_name,
                [score_tag],
                None,
                mode=write_back_mode,
            )
            if err:
                print(f"  Write-back failed: {err}", file=sys.stderr)

        if args.verbose:
            _print_verbose(result, idx, total)
        else:
            _print_brief(result, idx, total)

        if session is not None:
            session.record_item(str(file_path), "ok")
            session.increment("processed")

    interrupted = False
    try:
        # ``is True`` deliberately rejects MagicMock or stringy truthy values
        # so a test that builds args with MagicMock doesn't trigger this path
        # by accident.
        skip_judged = getattr(args, "skip_judged", False) is True and _db is not None

        if jobs > 1:
            interrupted = _judge_concurrent(
                files, ollama, jobs, session, skip_judged, _db, _finalize, args, tally
            )
        else:
            try:
                for idx, file_path in enumerate(files, start=1):
                    if session is not None:
                        session.wait_if_paused()
                        session.set_current(str(file_path))

                    if skip_judged and _db.get_judge_result(str(file_path)) is not None:
                        tally["already_judged"] += 1
                        if session is not None:
                            session.increment("skipped_already_judged")
                            session.set_current(None)
                        continue

                    _finalize(idx, file_path, *_judge_path(ollama, file_path, args))
                    if session is not None:
                        session.set_current(None)
            except KeyboardInterrupt:
                interrupted = True
                if session is not None:
                    session.mark_interrupted()
                print("\nInterrupted.", file=sys.stderr)

        if args.sort_by == "score":
            results.sort(key=lambda r: r.weighted_score, reverse=True)
        else:
            results.sort(key=lambda r: r.file_name)

        output_failed = False
        if output:
            try:
                output.write_text(
                    json.dumps([_result_to_dict(r) for r in results], indent=2),
                    encoding="utf-8",
                )
            except OSError as exc:
                output_failed = True
                print(f"Error: cannot write {output}: {exc}", file=sys.stderr)

        if session is not None and not interrupted:
            session.mark_completed()
    finally:
        closer = getattr(ollama, "close", None)
        if callable(closer):
            closer()
        if dashboard is not None:
            dashboard.stop()
        run_registry.set_current(None)

    _print_summary(
        scanned=total,
        judged=attempts["called"] - attempts["failed"],
        shown=len(results),
        already_judged=tally["already_judged"],
        below_min_score=tally["below_min_score"],
        failed=attempts["failed"],
        min_score=args.min_score,
        interrupted=interrupted,
    )
    if interrupted or output_failed:
        return 1
    return exit_code_for(attempts["called"], attempts["failed"])


def _print_summary(
    *,
    scanned: int,
    judged: int,
    shown: int,
    already_judged: int,
    below_min_score: int,
    failed: int,
    min_score: float | None,
    interrupted: bool = False,
) -> None:
    """Print the counters and a one-line verdict, so an empty result is explained.

    Goes to stderr, like ``run``'s summary: stdout keeps only the per-image
    lines, for piping.
    """
    print("\n--- Summary ---", file=sys.stderr)
    print(f"  Scanned:          {scanned}", file=sys.stderr)
    print(f"  Judged:           {judged}", file=sys.stderr)
    print(f"  Skipped (judged): {already_judged}", file=sys.stderr)
    if min_score is not None:
        print(f"  Below min score:  {below_min_score}", file=sys.stderr)
    print(f"  Model failures:   {failed}", file=sys.stderr)
    line = f"Judged {judged} photo(s)"
    if min_score is not None:
        # --min-score is a float; print 7 rather than 7.0.
        line += f": {shown} at or above {min_score:g}"
    if failed:
        line += f"; {failed} model call(s) failed"
    if interrupted:
        line += " (interrupted)"
    print(line + ".", file=sys.stderr)
