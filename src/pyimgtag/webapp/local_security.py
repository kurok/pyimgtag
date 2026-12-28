"""Host-header and cross-origin protection shared by the local webapps."""

from __future__ import annotations

import os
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
