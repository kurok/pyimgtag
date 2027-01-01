"""Pre-flight check for the face_recognition runtime dependency.

``face_recognition`` depends on the data-files package
``face_recognition_models``, so pip normally installs both. When the models
package is missing or cannot be imported, ``face_recognition`` swallows the
``ImportError`` and prints its own stderr message *before* raising, so the
user sees no Python traceback. This module downloads the model files in that
case, or surfaces a clear, actionable error.

It is imported lazily by :mod:`pyimgtag.face.detection` and
:mod:`pyimgtag.face.embedding` to keep ``face_recognition`` itself out of
the import graph until a face operation is actually requested.
"""

from __future__ import annotations

import importlib.util
import sys
import warnings
from types import ModuleType


class MissingFaceModelsError(ImportError):
    """Raised when ``face_recognition_models`` is not importable.

    Inherits from ``ImportError`` so existing callers that already handle
    ``ImportError`` (e.g. ``pyimgtag.commands.faces``) catch this without
    code changes.
    """


_DOWNLOAD_FAILED_HINT = (
    "Could not download face recognition models automatically.\n"
    "Check your internet connection, or install the models manually:\n"
    "\n"
    "    {python} -m pip install \\\n"
    '        "face_recognition_models @ git+https://github.com/ageitgey/face_recognition_models"\n'
    "\n"
    "If you prefer to download the model files yourself, set\n"
    "PYIMGTAG_FACE_MODEL_DIR to the directory containing the .dat files\n"
    "and re-run the command."
)


def _is_installed(name: str) -> bool:
    """Whether module *name* is there, found out without importing it."""
    if name in sys.modules:
        return sys.modules[name] is not None
    return importlib.util.find_spec(name) is not None


def _inject_pkg_resources_shim() -> None:
    """Inject a minimal pkg_resources shim when the real one is absent.

    ``face_recognition_models`` calls ``pkg_resources.resource_filename``
    at import time. setuptools>=81 no longer bundles ``pkg_resources``, so
    on those environments ``import pkg_resources`` raises
    ``ModuleNotFoundError``. We provide a shim that implements only
    ``resource_filename`` via ``importlib.resources.files`` (stdlib since
    Python 3.9) to keep ``face_recognition_models`` importable.
    """
    try:
        import pkg_resources  # noqa: F401

        return
    except ModuleNotFoundError:
        pass

    import importlib.resources as _ir
    import pathlib as _pl
    import types

    def _resource_filename(package_or_requirement: object, resource_name: str) -> str:
        package_name = (
            package_or_requirement
            if isinstance(package_or_requirement, str)
            else str(package_or_requirement)
        )
        try:
            return str(_ir.files(package_name) / resource_name)
        except Exception:
            mod = sys.modules.get(package_name) or __import__(package_name)
            file = getattr(mod, "__file__", None) or ""
            return str(_pl.Path(file).parent / resource_name)

    shim = types.ModuleType("pkg_resources")
    shim.resource_filename = _resource_filename  # type: ignore[attr-defined]
    sys.modules["pkg_resources"] = shim


def _ensure_face_dep() -> ModuleType:
    """Import and return the ``face_recognition`` module after pre-flight checks.

    On the first call, model files are downloaded automatically to
    ``~/.cache/pyimgtag/face_models/`` if ``face_recognition_models`` is not
    already installed.  Subsequent calls return instantly (models are cached
    on disk; ``face_recognition`` itself is already in ``sys.modules``).

    Returns:
        The imported ``face_recognition`` module.

    Raises:
        MissingFaceModelsError: If ``face_recognition_models`` is unavailable
            and the automatic download failed (e.g. no internet access).
        ImportError: If ``face_recognition`` itself is not installed.
    """
    # Before the download: the models are 130 MB and of no use without it.
    if not _is_installed("face_recognition"):
        raise ImportError(
            "face_recognition is not installed. "
            "Install the [face] extra: pip install 'pyimgtag[face]'"
        )

    _inject_pkg_resources_shim()

    # Auto-download the model .dat files and inject a shim so that
    # face_recognition finds them without a manual install step.
    try:
        from pyimgtag._face_model_cache import inject_shim

        inject_shim()
    except Exception as exc:
        hint = _DOWNLOAD_FAILED_HINT.format(python=sys.executable)
        raise MissingFaceModelsError(f"{hint}\n\nReason: {exc}") from exc

    try:
        with warnings.catch_warnings():
            warnings.filterwarnings(
                "ignore", message="pkg_resources is deprecated", category=UserWarning
            )
            import face_recognition_models  # noqa: F401
    except ModuleNotFoundError:
        raise MissingFaceModelsError(_DOWNLOAD_FAILED_HINT.format(python=sys.executable)) from None
    except ImportError:
        raise MissingFaceModelsError(_DOWNLOAD_FAILED_HINT.format(python=sys.executable)) from None

    try:
        import face_recognition
    except ImportError as exc:
        raise ImportError(
            f"face_recognition is installed but could not be imported: {exc}"
        ) from exc

    return face_recognition
