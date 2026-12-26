"""Preflight checks for pyimgtag prerequisites."""

from __future__ import annotations

import logging
import os
import subprocess  # nosec B404
from pathlib import Path

import requests

from pyimgtag.ollama_defaults import DEFAULT_OLLAMA_URL

logger = logging.getLogger(__name__)


def _unreachable_message(base_url: str) -> str:
    return (
        f"Ollama is not reachable at {base_url}. Start it with 'ollama serve',"
        " or point --ollama-url at a running server."
    )


def _not_pulled_message(model: str) -> str:
    return f"model '{model}' is not pulled. Run 'ollama pull {model}'."


def _canonical_model(name: str) -> str:
    """Reduce an Ollama model reference to one comparable spelling.

    Lower-cased; the default registry (``registry.ollama.ai/``) and namespace
    (``library/``) are dropped; and ``:latest`` is added when the last path
    segment has no tag, so ``localhost:5000/gemma4`` is not mistaken for a
    tagged name because of the port's colon.
    """
    n = name.strip().lower()
    n = n.removeprefix("registry.ollama.ai/").removeprefix("library/")
    if ":" not in n.rsplit("/", 1)[-1]:
        n += ":latest"
    return n


def _same_model(wanted: str, available: str) -> bool:
    """Treat ``name``, ``name:latest`` and their fully qualified forms as one model."""
    return _canonical_model(wanted) == _canonical_model(available)


def check_ollama(base_url: str = DEFAULT_OLLAMA_URL) -> tuple[bool, str]:
    """Check that the Ollama server is reachable.

    Args:
        base_url: Ollama HTTP base URL.

    Returns:
        Tuple of (success, message). On failure the message is one short,
        actionable line; the underlying exception is logged at debug level.
    """
    try:
        resp = requests.get(f"{base_url.rstrip('/')}/api/tags", timeout=5)
        resp.raise_for_status()
        payload = resp.json()
        models = payload.get("models") if isinstance(payload, dict) else None
        if not isinstance(models, list):
            models = []
        return (True, f"Ollama is running ({len(models)} models available)")
    except (requests.RequestException, ValueError) as e:
        logger.debug("Ollama probe at %s failed: %r", base_url, e)
        return (False, _unreachable_message(base_url))


def check_cloud_backend(backend: str) -> tuple[bool, str]:
    """Check that the API key for a cloud backend is present in the env.

    No network call is made — this verifies only that the user has set the
    expected env var, which surfaces the most common misconfiguration.

    Args:
        backend: One of ``"anthropic"``, ``"openai"``, or ``"gemini"``.

    Returns:
        Tuple of ``(success, message)``; ``success`` is False for an unknown
        backend or when no matching API key env var is set.
    """
    env_vars = {
        "anthropic": ("ANTHROPIC_API_KEY",),
        "openai": ("OPENAI_API_KEY",),
        "gemini": ("GOOGLE_API_KEY", "GEMINI_API_KEY"),
    }.get(backend)
    if env_vars is None:
        return (False, f"Unknown backend: {backend}")
    for var in env_vars:
        if os.environ.get(var, "").strip():
            return (True, f"{backend}: {var} is set")
    joined = " or ".join(env_vars)
    return (False, f"{backend}: no API key — set {joined}")


def check_ollama_model(model: str, base_url: str = DEFAULT_OLLAMA_URL) -> tuple[bool, str]:
    """Check that a specific model is available in Ollama.

    Args:
        model: Model name to look for; ``name`` and ``name:latest`` match
            each other.
        base_url: Ollama HTTP base URL.

    Returns:
        Tuple of (success, message). On failure the message says how to fix
        it (``ollama pull <model>`` or ``ollama serve``).
    """
    try:
        resp = requests.get(f"{base_url.rstrip('/')}/api/tags", timeout=5)
        resp.raise_for_status()
        payload = resp.json()
        models = payload.get("models") if isinstance(payload, dict) else None
        if not isinstance(models, list):
            models = []
        names = [m.get("name", "") for m in models if isinstance(m, dict)]
        if any(_same_model(model, name) for name in names):
            return (True, f"Model '{model}' is available")
        logger.debug("model %r not in Ollama's list: %s", model, names)
        return (False, _not_pulled_message(model))
    except (requests.RequestException, ValueError) as e:
        logger.debug("Ollama probe at %s failed: %r", base_url, e)
        return (False, _unreachable_message(base_url))


def check_exiftool() -> tuple[bool, str]:
    """Check that exiftool is installed and working.

    Returns:
        Tuple of (success, message).
    """
    try:
        result = subprocess.run(  # nosec B603 B607
            ["exiftool", "-ver"],
            capture_output=True,
            text=True,
            timeout=5,
        )
        if result.returncode != 0:
            detail = result.stderr.strip() or "no output"
            return (False, f"exiftool check failed (exit {result.returncode}): {detail}")
        version = result.stdout.strip()
        return (True, f"exiftool {version} is installed")
    except FileNotFoundError:
        return (
            False,
            "exiftool is not installed: --write-exif and RAW files (unless rawpy is "
            "installed) will not work; EXIF reading falls back to Pillow. See "
            "https://exiftool.org for install instructions.",
        )
    except (OSError, subprocess.SubprocessError) as e:
        return (False, f"exiftool check failed: {e}")


def check_ffmpeg() -> tuple[bool, str]:
    """Check that ffmpeg and ffprobe are installed, for ``run --include-video``.

    Absence is reported, never fatal: a run without ffmpeg skips clips with a
    counted warning and still tags every still image beside them.

    Returns:
        Tuple of (success, message).
    """
    try:
        result = subprocess.run(  # nosec B603 B607
            ["ffmpeg", "-version"], capture_output=True, text=True, timeout=5
        )
        if result.returncode != 0:
            detail = result.stderr.strip() or "no output"
            return (False, f"ffmpeg check failed (exit {result.returncode}): {detail}")
        probe = subprocess.run(  # nosec B603 B607
            ["ffprobe", "-version"], capture_output=True, text=True, timeout=5
        )
        if probe.returncode != 0:
            return (False, "ffmpeg is installed but ffprobe is not; both are needed")
        first = (result.stdout.strip().splitlines() or ["ffmpeg"])[0]
        return (True, first)
    except FileNotFoundError:
        return (
            False,
            "ffmpeg is not installed; 'run --include-video' will skip clips. "
            "See https://ffmpeg.org/download.html",
        )
    except (OSError, subprocess.SubprocessError) as e:
        return (False, f"ffmpeg check failed: {e}")


def check_photos_library(library_path: str) -> tuple[bool, str]:
    """Check that an Apple Photos library is accessible.

    Args:
        library_path: Path to the .photoslibrary package.

    Returns:
        Tuple of (success, message).
    """
    root = Path(library_path).expanduser().resolve()
    if not root.is_dir():
        return (False, f"Photos library not found: {root}")

    originals = root / "originals"
    if not originals.is_dir():
        originals = root / "Masters"
    if not originals.is_dir():
        return (
            False,
            f"Cannot find originals directory in Photos library: {root}. "
            "Tried 'originals/' and 'Masters/'.",
        )

    try:
        count = sum(1 for f in originals.rglob("*") if f.is_file())
        if count == 0:
            # Path.rglob() silently swallows PermissionError (e.g. macOS TCC
            # blocking Photos Library access); probe iterdir() explicitly.
            from pyimgtag.scanner import _assert_readable

            _assert_readable(originals)
    except PermissionError as e:
        return (False, f"Cannot read Photos library originals: {e}")
    return (True, f"Photos library accessible ({count} files in originals)")


def check_directory(dir_path: str) -> tuple[bool, str]:
    """Check that a directory exists and is readable.

    Args:
        dir_path: Path to the directory.

    Returns:
        Tuple of (success, message).
    """
    root = Path(dir_path).expanduser().resolve()
    if not root.exists():
        return (False, f"Directory not found: {root}")
    if not root.is_dir():
        return (False, f"Not a directory: {root}")
    if not os.access(root, os.R_OK):
        return (False, f"Directory not readable: {root}")

    try:
        count = sum(1 for f in root.rglob("*") if f.is_file())
    except PermissionError as e:
        return (False, f"Cannot read directory: {e}")
    return (True, f"Directory accessible ({count} files)")


#: Check names, as they appear in :func:`run_preflight`'s results.
OLLAMA = "Ollama"
OLLAMA_MODEL = "Ollama model"
EXIFTOOL = "exiftool"
FFMPEG = "ffmpeg (video)"
PHOTOS_LIBRARY = "Photos library"
DIRECTORY = "Directory"

#: Checks for optional capabilities: a failure is a warning, not an error.
#: Tagging works without them; exiftool is needed for --write-exif (and RAW
#: files without rawpy), ffmpeg only for --include-video.
OPTIONAL_CHECKS = frozenset({EXIFTOOL, FFMPEG})

#: Message prefix of a check that did not run because an earlier one failed.
SKIPPED_PREFIX = "skipped: "


def run_preflight(
    ollama_url: str,
    model: str,
    source_path: str | None = None,
    source_type: str = "directory",
) -> list[tuple[str, bool, str]]:
    """Run all applicable preflight checks.

    Args:
        ollama_url: Ollama HTTP base URL.
        model: Ollama model name.
        source_path: Optional path to image source directory or Photos library.
        source_type: Either ``"directory"`` or ``"photos_library"``.

    Returns:
        List of ``(check_name, passed, message)`` tuples.
    """
    results: list[tuple[str, bool, str]] = []

    passed, msg = check_ollama(ollama_url)
    results.append((OLLAMA, passed, msg))

    if passed:
        passed, msg = check_ollama_model(model, ollama_url)
    else:
        # Same fix as the line above; repeating it would add nothing.
        msg = f"{SKIPPED_PREFIX}model not checked because Ollama is not reachable"
    results.append((OLLAMA_MODEL, passed, msg))

    passed, msg = check_exiftool()
    results.append((EXIFTOOL, passed, msg))

    # Reported whether or not --include-video was asked for: knowing video is
    # available is part of knowing what a run will cover.
    passed, msg = check_ffmpeg()
    results.append((FFMPEG, passed, msg))

    if source_path is not None:
        if source_type == "photos_library":
            passed, msg = check_photos_library(source_path)
            results.append((PHOTOS_LIBRARY, passed, msg))
        else:
            passed, msg = check_directory(source_path)
            results.append((DIRECTORY, passed, msg))

    return results
