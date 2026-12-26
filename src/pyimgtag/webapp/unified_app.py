"""Unified pyimgtag webapp: dashboard + review + faces + tags + query + judge."""

from __future__ import annotations

import os
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

_LOOPBACK_HOSTS = frozenset({"localhost", "127.0.0.1", "::1", "[::1]", "testserver"})
_MUTATING_METHODS = frozenset({"POST", "PUT", "PATCH", "DELETE"})


def _extract_hostname(host_header: str) -> str:
    """Return the normalized lowercase hostname (without port) from a Host header."""
    raw = host_header.strip().lower()
    if not raw:
        return ""
    if raw.startswith("["):
        end = raw.find("]")
        return raw[: end + 1] if end != -1 else raw
    if ":" in raw:
        return raw.rsplit(":", 1)[0]
    return raw


def _origin_matches_host(origin: str, host_header: str) -> bool:
    """Return True when the ``Origin`` header's host:port matches ``Host``."""
    parsed = urlparse(origin.strip())
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        return False
    return parsed.netloc.lower() == host_header.strip().lower()


def install_local_security_middleware(app: Any, *, allow_remote: bool | None = None) -> None:
    """Attach loopback Host + same-origin CSRF checks to *app*."""
    from fastapi import Request
    from fastapi.responses import JSONResponse

    if allow_remote is None:
        allow_remote = os.environ.get("PYIMGTAG_ALLOW_REMOTE_HOST", "").strip().lower() in {
            "1",
            "true",
            "yes",
        }

    @app.middleware("http")
    async def _local_security_middleware(request: Request, call_next: Any) -> Any:
        host_header = request.headers.get("host", "")
        if not allow_remote and host_header:
            hostname = _extract_hostname(host_header)
            if hostname and hostname not in _LOOPBACK_HOSTS:
                return JSONResponse(
                    status_code=403,
                    content={"ok": False, "error": "host_not_allowed"},
                )

        if request.method.upper() in _MUTATING_METHODS:
            sec_fetch_site = request.headers.get("sec-fetch-site", "").strip().lower()
            if sec_fetch_site == "cross-site":
                return JSONResponse(
                    status_code=403,
                    content={"ok": False, "error": "cross_site_request_blocked"},
                )
            origin = request.headers.get("origin")
            if origin is not None and not _origin_matches_host(origin, host_header):
                return JSONResponse(
                    status_code=403,
                    content={"ok": False, "error": "cross_origin_request_blocked"},
                )

        return await call_next(request)


def create_unified_app(
    db_path: str | Path | None = None,
    *,
    allow_remote: bool | None = None,
) -> Any:
    """Compose all routers onto one FastAPI app.

    Mounts:
    - Dashboard at ``/``
    - Review at ``/review``
    - Faces at ``/faces``
    - Tags at ``/tags``
    - Query at ``/query``
    - Search at ``/search``
    - Events at ``/events``
    - Judge at ``/judge``
    - Insights at ``/insights``
    - Map at ``/map``
    - Timeline at ``/timeline``
    - Dedup at ``/dedup``
    - Edit at ``/edit``
    - Vendored front-end assets (Leaflet) at ``/static``

    Args:
        db_path: Optional path to the SQLite progress DB.
        allow_remote: When False (default unless ``PYIMGTAG_ALLOW_REMOTE_HOST=1``),
            reject non-loopback ``Host`` headers to block DNS-rebinding attacks.

    Raises:
        ImportError: If ``fastapi`` is not installed.
    """
    try:
        from fastapi import FastAPI
    except ImportError as exc:
        raise ImportError(
            "fastapi and uvicorn are required for the unified webapp. "
            "Install with: pip install 'pyimgtag[review]'"
        ) from exc

    from pyimgtag.progress_db import ProgressDB
    from pyimgtag.webapp.dashboard_server import build_dashboard_router
    from pyimgtag.webapp.routes_about import build_about_router
    from pyimgtag.webapp.routes_dedup import build_dedup_router
    from pyimgtag.webapp.routes_edit import build_edit_router
    from pyimgtag.webapp.routes_events import build_events_router
    from pyimgtag.webapp.routes_faces import build_faces_router
    from pyimgtag.webapp.routes_insights import build_insights_router
    from pyimgtag.webapp.routes_judge import build_judge_router
    from pyimgtag.webapp.routes_map import build_map_router
    from pyimgtag.webapp.routes_query import build_query_router
    from pyimgtag.webapp.routes_review import build_review_router
    from pyimgtag.webapp.routes_search import build_search_router
    from pyimgtag.webapp.routes_static import build_static_router
    from pyimgtag.webapp.routes_tags import build_tags_router
    from pyimgtag.webapp.routes_timeline import build_timeline_router

    db = ProgressDB(db_path=db_path)

    @asynccontextmanager
    async def _lifespan(_app: Any):
        with db:
            yield

    app = FastAPI(
        title="pyimgtag",
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
        lifespan=_lifespan,
    )

    install_local_security_middleware(app, allow_remote=allow_remote)

    @app.get("/health")
    async def health() -> dict:
        """Liveness probe used by the smoke runner + CI workflow.

        Returns the running version, the path of the SQLite progress DB
        the app is bound to, and ``ok=True``. The endpoint is plain
        JSON, never templated, and is the cheapest readiness signal we
        can give a CI runner waiting for the server to come up.
        """
        from pyimgtag import __version__

        return {"ok": True, "version": __version__, "db": str(db.path)}

    app.include_router(build_dashboard_router())
    app.include_router(build_review_router(db, api_base="/review"), prefix="/review")
    app.include_router(build_faces_router(db, api_base="/faces"), prefix="/faces")
    app.include_router(build_tags_router(db, api_base="/tags"), prefix="/tags")
    app.include_router(build_query_router(db, api_base="/query"), prefix="/query")
    app.include_router(build_search_router(db, api_base="/search"), prefix="/search")
    app.include_router(build_events_router(db, api_base="/events"), prefix="/events")
    app.include_router(build_judge_router(db, api_base="/judge"), prefix="/judge")
    app.include_router(build_insights_router(db, api_base="/insights"), prefix="/insights")
    app.include_router(build_map_router(db, api_base="/map"), prefix="/map")
    app.include_router(build_timeline_router(db, api_base="/timeline"), prefix="/timeline")
    app.include_router(build_dedup_router(db, api_base="/dedup"), prefix="/dedup")
    app.include_router(build_edit_router(db, api_base="/edit"), prefix="/edit")
    app.include_router(build_about_router(), prefix="/about")
    # Last: its catch-all path parameter must not shadow a real page.
    app.include_router(build_static_router(), prefix="/static")

    return app
