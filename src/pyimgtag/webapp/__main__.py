"""Run the unified pyimgtag webapp standalone via uvicorn.

Used by ``scripts/test-smoke-local.sh`` and the
``.github/workflows/pr-tests.yml`` CI workflow as the dashboard target
for end-to-end Playwright smoke tests.

Configuration is read from environment variables so that local runs
and CI runs use the same launch surface:

- ``HOST`` (default ``127.0.0.1``)
- ``PORT`` (default ``8000``)
- ``PYIMGTAG_DB`` — optional path to an existing progress DB; otherwise
  the default ``~/.cache/pyimgtag/progress.db`` is used.
- ``PYIMGTAG_LOG_LEVEL`` — uvicorn log level (default ``info``).

Run:

    HOST=127.0.0.1 PORT=8000 python -m pyimgtag.webapp
"""

from __future__ import annotations

import os

from pyimgtag.db_location import resolve_db_path


def main() -> None:
    from pyimgtag.main import force_utf8_console
    from pyimgtag.webapp.serve import serve_unified

    force_utf8_console()

    host = os.environ.get("HOST", "127.0.0.1")
    raw_port = os.environ.get("PORT", "8000").strip() or "8000"
    try:
        port = int(raw_port)
        if not (1 <= port <= 65535):
            raise ValueError("out of range")
    except ValueError:
        import sys

        print(f"Error: invalid PORT={raw_port!r} (expected integer 1-65535)", file=sys.stderr)
        raise SystemExit(1) from None
    log_level = os.environ.get("PYIMGTAG_LOG_LEVEL", "info")
    db_path = resolve_db_path(None)

    code = serve_unified(
        db_path,
        host,
        port,
        log_level=log_level,
        label="dashboard",
        missing_uvicorn=(
            "uvicorn is required to launch the dashboard standalone. "
            "Install with: pip install 'pyimgtag[review]'"
        ),
    )
    if code:
        raise SystemExit(code)


if __name__ == "__main__":
    main()
