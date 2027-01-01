"""Auto-download and cache the dlib face recognition model files.

When the ``face_recognition_models`` package is not importable, this module
fetches the same ``.dat`` files on demand from one pinned commit of the
package's own repository, checks each against a pinned SHA-256, and injects a
synthetic ``face_recognition_models`` module so that ``face_recognition`` finds
its models without a manual install step.

Files are cached in ``~/.cache/pyimgtag/face_models/`` (or the directory in
``PYIMGTAG_FACE_MODEL_DIR``). Each file is fetched at most once.

The ``inject_shim`` entry-point is called by ``_face_dep_check._ensure_face_dep``
before ``face_recognition`` is imported for the first time.
"""

from __future__ import annotations

import atexit
import hashlib
import importlib.machinery
import os
import shutil
import sys
import tempfile
import types
import urllib.request
import uuid
import warnings
from collections.abc import Callable
from pathlib import Path

# The repository of the ``face_recognition_models`` package, by the author of
# ``face_recognition``. The files are ordinary Git blobs, not LFS objects, so
# they come from the raw host. A commit rather than ``master`` keeps the
# checksums below meaningful.
MODEL_REVISION = "e67de717267507d1e9246de95692eb8be736ab61"
_BASE = (
    "https://raw.githubusercontent.com/ageitgey/face_recognition_models/"
    f"{MODEL_REVISION}/face_recognition_models/models"
)

# (filename, bytes) — sizes shown in download warnings so users know
# how long to wait.
_MODEL_FILES: list[tuple[str, int]] = [
    ("dlib_face_recognition_resnet_model_v1.dat", 22_466_066),
    ("shape_predictor_68_face_landmarks.dat", 99_693_937),
    ("shape_predictor_5_face_landmarks.dat", 9_150_489),
    ("mmod_human_face_detector.dat", 729_940),
]

# Identical to the files in the face_recognition_models 0.3.0 release on PyPI.
_SHA256: dict[str, str] = {
    "dlib_face_recognition_resnet_model_v1.dat": (
        "55533b28a95800a551ba546ba62fe69625c7e95a7061c338adffead08719da30"
    ),
    "shape_predictor_68_face_landmarks.dat": (
        "fbdc2cb80eb9aa7a758672cbfdda32ba6300efe9b6e6c7a299ff7e736b11b92f"
    ),
    "shape_predictor_5_face_landmarks.dat": (
        "c4b1e9804792707d3a405c2c16a80a20269e6675021f64a41d30fffafbc41888"
    ),
    "mmod_human_face_detector.dat": (
        "4cb19393e2fbaf2b1609a9319ad5386618c886a6234ec1b971f3e87c85d87fe6"
    ),
}

_DEFAULT_CACHE_DIR = Path.home() / ".cache" / "pyimgtag" / "face_models"
# Where the package folder for face_recognition 1.4 goes when it cannot be made
# beside the model files.
_PACKAGE_CACHE_DIR = Path.home() / ".cache" / "pyimgtag" / "face_package"
_LFS_POINTER_PREFIX = b"version https://git-lfs.github.com/spec/v1"


def _cache_dir() -> Path:
    env = os.environ.get("PYIMGTAG_FACE_MODEL_DIR")
    return Path(env) if env else _DEFAULT_CACHE_DIR


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _download(name: str, approx_bytes: int, dest: Path) -> None:
    mb = approx_bytes / 1_048_576
    warnings.warn(
        f"pyimgtag: downloading face model {name} (~{mb:.0f} MB) to {dest}",
        stacklevel=5,
    )
    url = f"{_BASE}/{name}"
    with tempfile.NamedTemporaryFile(
        dir=dest.parent,
        prefix=f".{dest.name}.",
        suffix=".tmp",
        delete=False,
    ) as fh:
        tmp = Path(fh.name)
    try:
        urllib.request.urlretrieve(url, tmp)  # nosec B310 — _BASE is a hardcoded https:// URL
        if tmp.stat().st_size == 0:
            raise OSError(f"Downloaded face model {name} is empty")
        with tmp.open("rb") as f:
            head = f.read(len(_LFS_POINTER_PREFIX))
        if head.startswith(_LFS_POINTER_PREFIX):
            raise OSError(
                f"Downloaded face model {name} is a Git LFS pointer instead of binary data"
            )
        actual = _sha256(tmp)
        if actual != _SHA256[name]:
            raise OSError(
                f"Checksum mismatch for face model {name}: expected {_SHA256[name]}, "
                f"got {actual}. The download was truncated or is not the pinned file."
            )
        tmp.replace(dest)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise


def ensure_models_cached(cache_dir: Path | None = None) -> dict[str, Path]:
    """Return name→Path for each model file, downloading any that are absent.

    A file that is already present is trusted without re-hashing. It is verified
    once, at download time, and a file placed by hand is the user's own.
    """
    d = cache_dir if cache_dir is not None else _cache_dir()
    d.mkdir(parents=True, exist_ok=True)
    paths: dict[str, Path] = {}
    for name, size in _MODEL_FILES:
        dest = d / name
        if not dest.exists():
            _download(name, size, dest)
        paths[name] = dest
    return paths


def _fill_package(models: Path, paths: dict[str, Path], link: Callable[[Path, Path], None]) -> None:
    """Put each model file in *models*, made by *link* or else copied."""
    models.mkdir(parents=True, exist_ok=True)
    for name, source in paths.items():
        target = models / name
        wanted = source.stat()
        if target.exists():
            held = target.stat()
            # A link is the same file; a copy made by copy2 keeps size and time.
            if (held.st_size, held.st_mtime_ns) == (wanted.st_size, wanted.st_mtime_ns):
                continue
        # Unique: processes in separate containers can share a folder and a PID.
        staging = models / f".{name}.{uuid.uuid4().hex}.tmp"
        try:
            try:
                link(source.resolve(), staging)  # a relative symlink would not follow
            except OSError:  # this file system has no such links
                shutil.copy2(source, staging)
            staging.replace(target)
        finally:
            staging.unlink(missing_ok=True)


def _temporary_package_root() -> Path:
    """A private temporary directory that is removed when the process ends."""
    root = Path(tempfile.mkdtemp(prefix="pyimgtag-face-"))
    atexit.register(shutil.rmtree, root, ignore_errors=True)
    return root


def _package_root(paths: dict[str, Path]) -> Path | None:
    """A directory whose ``models`` subdirectory holds the model files.

    face_recognition 1.4 does not ask the module for the paths. It finds the
    package and reads ``models/<file>`` below it. When the files are not in a
    directory of that name, ``package/models`` is filled beside them. If the
    model folder cannot be written, the package goes to the user cache, or to a
    temporary directory. Returns None when none of them can be written.
    """
    directory = next(iter(paths.values())).parent
    if directory.name == "models":
        return directory.parent
    key = hashlib.sha256(os.fsencode(directory.resolve())).hexdigest()[:16]
    places: tuple[tuple[Callable[[], Path], Callable[[Path, Path], None]], ...] = (
        (lambda: directory / "package", os.link),
        (lambda: _PACKAGE_CACHE_DIR / key, os.symlink),
        (_temporary_package_root, os.symlink),
    )
    reason: OSError | None = None
    for place, link in places:
        try:
            root = place()
            _fill_package(root / "models", paths, link)
            return root
        except OSError as exc:
            reason = exc
    warnings.warn(
        "pyimgtag: cannot build the face_recognition_models package folder that "
        f"face_recognition 1.4 or later reads: {reason}",
        stacklevel=3,
    )
    return None


def inject_shim(cache_dir: Path | None = None) -> None:
    """Inject a ``face_recognition_models`` shim backed by cached model files.

    If the real package is already importable and functional, this is a no-op.
    Otherwise model files are downloaded (once) and a lightweight shim is
    installed into ``sys.modules``. It serves both ways face_recognition finds
    its models: the four location functions (1.3) and a package directory with
    a ``models`` subdirectory (1.4).
    """
    try:
        import face_recognition_models as _frm

        _frm.face_recognition_model_location()
        return  # real package present and working — nothing to do
    except Exception:  # nosec B110 — intentional: fall through to auto-download
        pass

    paths = ensure_models_cached(cache_dir)

    shim = types.ModuleType("face_recognition_models")
    shim.face_recognition_model_location = lambda: str(  # type: ignore[attr-defined]
        paths["dlib_face_recognition_resnet_model_v1.dat"]
    )
    shim.pose_predictor_model_location = lambda: str(  # type: ignore[attr-defined]
        paths["shape_predictor_68_face_landmarks.dat"]
    )
    shim.pose_predictor_five_point_model_location = lambda: str(  # type: ignore[attr-defined]
        paths["shape_predictor_5_face_landmarks.dat"]
    )
    shim.cnn_face_detector_model_location = lambda: str(  # type: ignore[attr-defined]
        paths["mmod_human_face_detector.dat"]
    )
    spec = importlib.machinery.ModuleSpec("face_recognition_models", None, is_package=True)
    root = _package_root(paths)
    spec.submodule_search_locations = [] if root is None else [str(root)]
    shim.__spec__ = spec
    shim.__path__ = spec.submodule_search_locations
    sys.modules["face_recognition_models"] = shim
