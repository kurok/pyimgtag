"""Edit page: bulk-delete photos marked ``cleanup_class='delete'`` from Photos.

The page hosts a single destructive action — ask Apple Photos to delete
every photo whose progress-DB row has ``cleanup_class='delete'`` and whose
file is an original of a Photos library. Any other marked file is left out,
with its row: pyimgtag knows only its name, and Photos can have a different
photo of that name. Photos
moves them to *Recently Deleted* automatically, where they sit
recoverable for 30 days, so the action is reversible. The UI still
demands explicit confirmation (a checkbox the user must tick) before the
button is enabled.

Implementation notes:

- One job at a time. ``_JOB_LOCK`` plus a single module-level ``_JOB``
  reject overlapping ``POST /edit/api/run`` calls with HTTP 400 and a
  stable ``error="job_already_running"`` so the JS can surface a clean
  message.
- Errors from the AppleScript layer are mapped onto a small fixed set of
  category strings (mirroring ``routes_review.open_in_photos`` after
  PR #160). The verbose ``osascript`` stderr is logged server-side and
  never returned to the browser.
- A job deletes what the page showed and nothing else. ``GET /edit/api/marked``
  returns a digest of the files, the start sends it back, and other marks by
  then mean HTTP 409 with ``error="marked_changed"``. A mark that is taken away
  while the job runs is honoured: each row is read again before its delete.
- Ordering matters: the row is removed from ``processed_images`` only
  **after** Photos confirms the delete. A failed AppleScript call leaves
  the row alone so the user can retry without losing track.
"""

from __future__ import annotations

import asyncio
import hashlib
import itertools
import logging
import threading
import time
import uuid
from collections import deque
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from pyimgtag.progress_db import ProgressDB

# Upper bound for the Photos membership probe behind ``GET /edit/api/drift``.
# The CLI's ``cleanup-drift`` keeps the probe's 30-minute default; a browser
# request should give up long before that and report it.
WEB_DRIFT_PROBE_TIMEOUT_SECONDS = 60

logger = logging.getLogger(__name__)

try:
    from pydantic import BaseModel as _BaseModel

    class _RunBody(_BaseModel):
        confirm: bool = False
        digest: str = ""

    class _PruneBody(_BaseModel):
        confirm: bool = False

except ImportError:  # pragma: no cover — exercised in minimal envs only
    _RunBody = None  # type: ignore[assignment,misc]
    _PruneBody = None  # type: ignore[assignment,misc]


# How many recent per-photo events to retain for the live status panel.
_RECENT_LIMIT = 25

# How many file names ``GET /edit/api/marked`` returns per list.
_MARKED_SAMPLE = 20


@dataclass
class _Job:
    """In-process state for a single Edit run.

    The dataclass is deliberately tiny — just enough fields for the
    ``GET /edit/api/status`` poller to render its panel. Mutated only
    while the job is running; published via the snapshot helper.
    """

    job_id: str
    state: str = "idle"  # idle | running | done | error
    total: int = 0
    done: int = 0
    ok: int = 0
    failed: int = 0
    skipped: int = 0
    started_at: float | None = None
    finished_at: float | None = None
    last_error: str | None = None
    recent: deque = field(default_factory=lambda: deque(maxlen=_RECENT_LIMIT))


# Module-level singletons. ``check_same_thread=False`` on the underlying
# sqlite connection means the worker thread can hit the DB directly.
_JOB_LOCK = threading.Lock()
_JOB: _Job = _Job(job_id="", state="idle")


def _categorise_applescript_error(err: str) -> str:
    """Return the stable category for a Photos error (see ``categorise_error``).

    Kept as a name for callers and tests; the one mapping lives in
    :func:`pyimgtag.applescript_writer.categorise_error`, shared with the
    Review page's open-in-Photos endpoint.
    """
    from pyimgtag.applescript_writer import categorise_error

    return categorise_error(err)


def _snapshot(job: _Job) -> dict[str, Any]:
    """Return a JSON-safe snapshot of ``job`` for the status endpoint."""
    return {
        "job_id": job.job_id,
        "state": job.state,
        "total": job.total,
        "done": job.done,
        "ok": job.ok,
        "failed": job.failed,
        "skipped": job.skipped,
        "started_at": job.started_at,
        "finished_at": job.finished_at,
        "last_error": job.last_error,
        "recent": list(job.recent),
    }


def _marked_rows(db: ProgressDB) -> tuple[list[dict], list[dict]]:
    """Return the rows marked ``delete``: those Photos is asked about, and the rest."""
    from pyimgtag.applescript_writer import library_original

    rows = db.get_images(
        limit=10_000_000,  # effectively "all"
        offset=0,
        cleanup_class="delete",
    )
    targets: list[dict] = []
    left_out: list[dict] = []
    for row in rows:
        (targets if library_original(row["file_path"]) else left_out).append(row)
    return targets, left_out


def _digest(rows: list[dict]) -> str:
    """Name the files of *rows*, in any order, with one short text."""
    paths = "\0".join(sorted(row["file_path"] for row in rows))
    return hashlib.sha256(paths.encode("utf-8", "surrogatepass")).hexdigest()


def _run_job(db: ProgressDB, job: _Job, targets: list[dict], left_out: list[dict]) -> None:
    """Ask Photos to delete the file of each row in *targets*.

    Both lists come from :func:`_marked_rows`; *left_out* is only counted and
    listed. A target that is not marked ``delete`` any more is skipped.

    Runs in a worker thread. On success, the row is removed from
    ``processed_images``; on any AppleScript error the row stays put so
    the user can retry. Concurrency is enforced by the caller — this
    function assumes it owns ``job`` exclusively.
    """
    # Imported lazily so the module can be imported on non-macOS hosts
    # for testing without dragging Photos.app dependencies along.
    from pyimgtag.applescript_writer import delete_from_photos

    with _JOB_LOCK:
        job.total = len(targets) + len(left_out)
        job.skipped = job.done = len(left_out)
        # First, so that they do not push the real results out of the list.
        for row in left_out:
            name = row.get("file_name") or row["file_path"]
            job.recent.append(
                {"file_name": name, "status": "skipped", "error": "not_in_photos_library"}
            )

    for row in targets:
        path = row["file_path"]
        name = row.get("file_name") or path
        try:
            now = db.get_image(path)
        except Exception:  # noqa: BLE001
            logger.exception("edit job: failed to read the DB row for %s", path)
            with _JOB_LOCK:
                job.failed += 1
                job.done += 1
                job.recent.append({"file_name": name, "status": "error", "error": "db_error"})
            continue
        if now is None or now["cleanup_class"] != "delete":
            with _JOB_LOCK:
                job.skipped += 1
                job.done += 1
                job.recent.append(
                    {"file_name": name, "status": "skipped", "error": "no_longer_marked"}
                )
            continue
        err = delete_from_photos(path)
        if err is None:
            # Delete from DB only after Photos confirms — a failed
            # AppleScript leaves the DB row in place so retrying is safe.
            try:
                db.delete_image(path)
            except Exception:  # noqa: BLE001
                logger.exception("edit job: failed to delete DB row for %s", path)
                with _JOB_LOCK:
                    job.failed += 1
                    job.done += 1
                    job.recent.append({"file_name": name, "status": "error", "error": "db_error"})
                continue
            with _JOB_LOCK:
                job.ok += 1
                job.done += 1
                job.recent.append({"file_name": name, "status": "ok"})
        else:
            logger.warning("edit job: delete_from_photos failed for %s: %s", path, err)
            category = _categorise_applescript_error(err)
            with _JOB_LOCK:
                job.failed += 1
                job.done += 1
                job.last_error = category
                job.recent.append({"file_name": name, "status": "error", "error": category})

    with _JOB_LOCK:
        job.state = "done"
        job.finished_at = time.time()


# The panel and the prune job run in different threads. Two enumerations at once slow
# each other down until both hit the time limit.
_PHOTOS_PROBE_LOCK = threading.Lock()


def _web_photos_probe() -> tuple[set[str], str | None]:
    """Ask Photos for its photos, for at most ``WEB_DRIFT_PROBE_TIMEOUT_SECONDS``.

    Waits first while another thread asks.
    """
    from pyimgtag.applescript_writer import fetch_photos_membership

    with _PHOTOS_PROBE_LOCK:
        return fetch_photos_membership(timeout=WEB_DRIFT_PROBE_TIMEOUT_SECONDS)


def _run_drift_prune_job(db: ProgressDB, job: _Job) -> None:
    """Scan the DB for stale rows and delete the ones with missing files.

    Reuses the same ``_Job`` shape as the delete-from-Photos worker so
    the existing status poller renders this run with no extra glue —
    ``total`` is set to the ``disk_missing`` row count (the only category
    the web action prunes), ``done`` is set once after the single prune
    batch completes, and ``recent`` records up to ``_RECENT_LIMIT``
    pruned paths.

    Errors from the AppleScript probe are surfaced as a job-level
    ``last_error`` (categorised by :func:`_categorise_applescript_error`
    when applicable) but never abort the run: the disk-only fallback
    still removes the rows whose file is gone from an ordinary folder.
    """
    from pyimgtag.cleanup_drift import (
        CAT_DISK_MISSING,
        PLATFORM_UNSUPPORTED,
        prune_drift,
        scan_drift,
    )

    try:
        # Only ``disk_missing_paths`` are pruned by the web action, so skip
        # the expensive Photos.app AppleScript enumeration here. Only Photos can
        # tell a deleted original of its library from one that is in iCloud, so
        # ask when such a file is missing.
        report = scan_drift(db, fetch_membership=lambda: (set(), PLATFORM_UNSUPPORTED))
        if report.not_confirmed_paths:
            report = scan_drift(db, fetch_membership=_web_photos_probe)
    except Exception as exc:  # noqa: BLE001 — surface to the UI as job error
        logger.exception("drift job: scan failed")
        with _JOB_LOCK:
            job.state = "error"
            job.last_error = "scan_failed"
            job.finished_at = time.time()
        raise RuntimeError("drift scan failed") from exc

    # Only prune ``disk_missing`` rows (the file is genuinely gone). The
    # ``photos_missing`` category is a soft signal prone to false positives
    # (filename spelling, HEIC↔JPEG, or a partial Photos enumeration) and
    # pruning it from a one-click web action has wiped nearly-whole DBs, so it
    # is deliberately left for the explicit ``--prune-photos-missing`` CLI flag.
    prune_paths = report.disk_missing_paths
    with _JOB_LOCK:
        job.total = len(prune_paths)
        if (
            report.photos_probe_error is not None
            and report.photos_probe_error != PLATFORM_UNSUPPORTED
        ):
            # The AppleScript probe degraded — surface the category but
            # keep going. ``photos_missing`` and ``present`` collapse,
            # so only ``disk_missing`` rows will actually get pruned.
            job.last_error = report.photos_probe_error

    if not prune_paths:
        with _JOB_LOCK:
            job.state = "done"
            job.finished_at = time.time()
        return

    try:
        kept: list[str] = []
        deleted = prune_drift(
            db, prune_paths, still=CAT_DISK_MISSING, kept=kept, photos=report.photos
        )
    except Exception as exc:  # noqa: BLE001 — propagate as job error
        logger.exception("drift job: prune failed")
        with _JOB_LOCK:
            job.state = "error"
            job.last_error = "prune_failed"
            job.finished_at = time.time()
        raise RuntimeError("drift prune failed") from exc

    still_there = set(kept)
    with _JOB_LOCK:
        job.ok = deleted
        job.done = len(prune_paths)
        # Keep the deleted-row sample short so the events panel stays
        # readable on a 22 k-photo library.
        gone = (path for path in prune_paths if path not in still_there)
        for path in itertools.islice(gone, _RECENT_LIMIT):
            job.recent.append({"file_name": path, "status": "ok"})
        job.state = "done"
        job.finished_at = time.time()


def render_edit_html(api_base: str = "") -> str:
    """Return the Edit UI HTML with the given API base prefix."""
    from pyimgtag.webapp.nav import NAV_STYLES, render_nav
    from pyimgtag.webapp.templating import Markup, render

    return render(
        "edit.html",
        api_base=Markup(api_base),
        nav=Markup(render_nav("edit")),
        nav_styles=Markup(NAV_STYLES),
    )


def build_edit_router(db: ProgressDB, api_base: str = "") -> Any:
    """Build and return a FastAPI APIRouter exposing the Edit page + API.

    Args:
        db: An open ProgressDB instance.
        api_base: URL prefix inserted into the rendered HTML (e.g. ``"/edit"``).

    Returns:
        A configured APIRouter ready to be included in a FastAPI app.

    Raises:
        ImportError: If fastapi is not installed.
    """
    try:
        from fastapi import APIRouter, Body
        from fastapi.responses import HTMLResponse, JSONResponse
    except ImportError as exc:  # pragma: no cover — same guard as siblings
        raise ImportError(
            "fastapi and uvicorn are required for the edit UI. "
            "Install with: pip install 'pyimgtag[review]'"
        ) from exc

    router = APIRouter()

    @router.get("/", response_class=HTMLResponse)
    async def index() -> str:
        return render_edit_html(api_base)

    @router.get("/api/marked")
    async def get_marked() -> dict:
        """Return how many marked photos a run deletes and how many it leaves out.

        Each count comes with the first photos by path. The confirm card
        shows them, so the user can scan what's about to happen before
        ticking the checkbox. ``digest`` names all that a run would delete.
        """
        from pyimgtag.applescript_writer import library_original

        def name(row: dict) -> str:
            return row.get("file_name") or row["file_path"]

        targets, left_out = _marked_rows(db)
        sample = []
        for row in targets[:_MARKED_SAMPLE]:
            library, _photo_id = library_original(row["file_path"]) or ("", "")
            sample.append({"file_name": name(row), "library": library})
        return {
            "count": len(targets),
            "digest": _digest(targets),
            "sample": sample,
            "left_out": len(left_out),
            "left_out_sample": [name(row) for row in left_out[:_MARKED_SAMPLE]],
        }

    @router.post("/api/run")
    async def run_job(body: _RunBody = Body(...)) -> Any:
        """Spawn the background delete job. One job at a time.

        Rejects overlapping calls with HTTP 400 and a stable
        ``error="job_already_running"`` so the JS can show a clean
        message without parsing free-form text. Missing / false
        confirmation is rejected the same way. HTTP 409 means that other
        photos are marked now than those of ``digest``.
        """
        if not body.confirm:
            return JSONResponse(
                status_code=400,
                content={"ok": False, "error": "confirmation_required"},
            )

        global _JOB
        with _JOB_LOCK:
            if _JOB.state == "running":
                return JSONResponse(
                    status_code=400,
                    content={"ok": False, "error": "job_already_running"},
                )
            try:
                targets, left_out = _marked_rows(db)
            except Exception:  # noqa: BLE001 — surface any DB error to the UI
                logger.exception("edit job: failed to load delete targets")
                return JSONResponse(status_code=500, content={"ok": False, "error": "db_error"})
            if body.digest != _digest(targets):
                return JSONResponse(
                    status_code=409, content={"ok": False, "error": "marked_changed"}
                )
            new_job = _Job(
                job_id=uuid.uuid4().hex,
                state="running",
                started_at=time.time(),
            )
            _JOB = new_job

        def _runner() -> None:
            try:
                _run_job(db, new_job, targets, left_out)
            except Exception:  # noqa: BLE001 — a job left "running" would block the next one
                logger.exception("edit job: worker failed")
                with _JOB_LOCK:
                    new_job.state = "error"
                    new_job.last_error = "internal_error"
                    new_job.finished_at = time.time()

        threading.Thread(target=_runner, name="pyimgtag-edit-job", daemon=True).start()
        return {"ok": True, "job_id": new_job.job_id}

    @router.get("/api/status")
    async def get_status() -> dict:
        """Return a JSON snapshot of the current (or most recent) job."""
        with _JOB_LOCK:
            return _snapshot(_JOB)

    # One drift scan at a time per dashboard (a reload or second tab queues here and
    # takes no worker thread). The prune job queues at ``_PHOTOS_PROBE_LOCK``.
    drift_scan_lock = asyncio.Lock()

    @router.get("/api/drift")
    async def get_drift() -> dict:
        """Summarise stale ``processed_images`` rows for the panel.

        Runs the full drift scan in a worker thread — the panel pulls
        counts + a 20-row sample on page load. The bulk Photos.app probe
        is capped at ``WEB_DRIFT_PROBE_TIMEOUT_SECONDS`` (the CLI keeps its
        longer default) so a slow library call cannot hang the request.
        ``photos_probe_error`` (a timeout included) is forwarded unchanged
        so the UI can hint when the macOS-only signal degraded. Scans run
        one at a time: parallel Photos enumerations slow each other down
        until each one hits the cap.
        """
        from pyimgtag.cleanup_drift import DRIFT_SAMPLE_SIZE, scan_drift

        # The scan walks every row and the Photos probe shells out to
        # osascript: run both off the event loop so /health and the run
        # controls stay responsive while it works.
        async with drift_scan_lock:
            report = await asyncio.to_thread(scan_drift, db, fetch_membership=_web_photos_probe)
        return {
            "total": report.total,
            "disk_missing": report.disk_missing,
            "photos_missing": report.photos_missing,
            "in_icloud": report.in_icloud,
            # ``not_confirmed`` is the part of ``unreachable`` that is missing from
            # a Photos library without an answer of Photos.
            "unreachable": report.unreachable,
            "not_confirmed": len(report.not_confirmed_paths),
            "sample": report.sample(DRIFT_SAMPLE_SIZE),
            "photos_probe_error": report.photos_probe_error,
        }

    @router.post("/api/prune-drift")
    async def prune_drift_job(body: _PruneBody = Body(...)) -> Any:
        """Spawn the background drift-prune job. Shares the edit-job lock.

        The drift prune walks the same ``_JOB`` singleton + ``_JOB_LOCK``
        as the delete-from-Photos worker so the two destructive actions
        cannot run at the same time. Mirrors the response shape of
        ``POST /edit/api/run`` for the JS — ``{ok, job_id}`` on success,
        HTTP 400 + ``error="job_already_running"`` on overlap.
        """
        if not body.confirm:
            return JSONResponse(
                status_code=400,
                content={"ok": False, "error": "confirmation_required"},
            )

        global _JOB
        with _JOB_LOCK:
            if _JOB.state == "running":
                return JSONResponse(
                    status_code=400,
                    content={"ok": False, "error": "job_already_running"},
                )
            new_job = _Job(
                job_id=uuid.uuid4().hex,
                state="running",
                started_at=time.time(),
            )
            _JOB = new_job

        def _runner() -> None:
            try:
                _run_drift_prune_job(db, new_job)
            except Exception:  # noqa: BLE001 — already logged inside the worker
                logger.debug("drift job: worker exited with handled exception")

        threading.Thread(target=_runner, name="pyimgtag-drift-prune-job", daemon=True).start()
        return {"ok": True, "job_id": new_job.job_id}

    return router


def _reset_job_for_tests() -> None:
    """Reset the module-level job state. Test-only helper.

    The Edit job is a process-wide singleton, so every test that touches
    ``POST /edit/api/run`` must reset the lock or risk leaking state into
    the next test (xdist runs each module in its own worker, but tests
    inside a worker still share state).
    """
    global _JOB
    with _JOB_LOCK:
        _JOB = _Job(job_id="", state="idle")
