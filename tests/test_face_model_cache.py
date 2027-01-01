"""Tests for the face model auto-download and shim injection."""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from pyimgtag._face_model_cache import ensure_models_cached, inject_shim

# ---------------------------------------------------------------------------
# what is downloaded, and what is accepted
# ---------------------------------------------------------------------------


def _requested(tmp_path: Path, content: bytes) -> list[str]:
    """Download with a fake network that answers *content*; return the URLs asked for."""
    import warnings

    urls: list[str] = []

    def _urlretrieve(url, dest):
        urls.append(url)
        Path(dest).write_bytes(content)

    with warnings.catch_warnings():
        warnings.simplefilter("ignore", UserWarning)
        with patch("urllib.request.urlretrieve", side_effect=_urlretrieve):
            ensure_models_cached(tmp_path)
    return urls


class TestDownloadIsPinned:
    def test_a_download_with_other_content_is_refused_and_removed(self, tmp_path):
        with pytest.raises(OSError, match="[Cc]hecksum"):
            _requested(tmp_path, b"<html>404: Not Found</html>")

        assert list(tmp_path.iterdir()) == []

    def test_urls_name_one_immutable_commit_on_a_host_that_serves_the_files(self, tmp_path):
        """The files are plain Git blobs: the LFS media host answers 404 for them."""
        import re

        urls: list[str] = []

        def _urlretrieve(url, dest):
            urls.append(url)
            raise OSError("stop at the first request")

        with pytest.warns(UserWarning), pytest.raises(OSError):
            with patch("urllib.request.urlretrieve", side_effect=_urlretrieve):
                ensure_models_cached(tmp_path)

        assert re.fullmatch(
            r"https://raw\.githubusercontent\.com/ageitgey/face_recognition_models/"
            r"[0-9a-f]{40}/face_recognition_models/models/\w+\.dat",
            urls[0],
        ), urls[0]


# ---------------------------------------------------------------------------
# ensure_models_cached
# ---------------------------------------------------------------------------


class TestEnsureModelsCached:
    def test_creates_cache_dir(self, tmp_path):
        d = tmp_path / "subdir"
        assert not d.exists()

        def _noop_dl(name, size, dest):
            dest.write_bytes(b"fake")

        with patch("pyimgtag._face_model_cache._download", side_effect=_noop_dl):
            ensure_models_cached(d)

        assert d.is_dir()

    def test_downloads_missing_files(self, tmp_path):
        downloaded = []

        def _fake_dl(name, size, dest):
            downloaded.append(name)
            dest.write_bytes(b"data")

        with patch("pyimgtag._face_model_cache._download", side_effect=_fake_dl):
            paths = ensure_models_cached(tmp_path)

        assert len(downloaded) == 4
        assert all(p.exists() for p in paths.values())

    def test_skips_already_present_files(self, tmp_path):
        from pyimgtag._face_model_cache import _MODEL_FILES

        for name, _ in _MODEL_FILES:
            (tmp_path / name).write_bytes(b"cached")

        downloaded: list[str] = []

        def _fake_dl(name, size, dest):
            downloaded.append(name)

        with patch("pyimgtag._face_model_cache._download", side_effect=_fake_dl):
            paths = ensure_models_cached(tmp_path)

        assert downloaded == []
        assert len(paths) == 4

    def test_returns_correct_paths(self, tmp_path):
        def _fake_dl(name, size, dest):
            dest.write_bytes(b"x")

        with patch("pyimgtag._face_model_cache._download", side_effect=_fake_dl):
            paths = ensure_models_cached(tmp_path)

        assert paths["dlib_face_recognition_resnet_model_v1.dat"] == (
            tmp_path / "dlib_face_recognition_resnet_model_v1.dat"
        )
        assert paths["shape_predictor_68_face_landmarks.dat"] == (
            tmp_path / "shape_predictor_68_face_landmarks.dat"
        )

    def test_propagates_download_error(self, tmp_path):
        with patch(
            "pyimgtag._face_model_cache._download",
            side_effect=OSError("no network"),
        ):
            with pytest.raises(OSError, match="no network"):
                ensure_models_cached(tmp_path)

    def test_cleans_up_tmp_on_failure(self, tmp_path):
        """_download itself cleans the .tmp file on failure."""
        import warnings

        def _bad_urlretrieve(url, dest):
            Path(dest).write_bytes(b"partial")
            raise OSError("fail mid-download")

        with warnings.catch_warnings():
            warnings.simplefilter("ignore", UserWarning)
            with patch("urllib.request.urlretrieve", side_effect=_bad_urlretrieve):
                with pytest.raises(OSError):
                    ensure_models_cached(tmp_path)

        assert not any(tmp_path.glob("*.tmp"))


# ---------------------------------------------------------------------------
# inject_shim
# ---------------------------------------------------------------------------


@pytest.fixture
def missing_frm(monkeypatch):
    """Make ``face_recognition_models`` genuinely unimportable.

    Popping the module out of ``sys.modules`` is not sufficient: the package
    is a real installation in environments that pull in the face extras, so
    the import machinery simply reloads it from disk. ``inject_shim`` then
    finds a working package and returns early, and any test that expects the
    download/shim path silently exercises the wrong branch.

    A ``None`` entry makes ``import face_recognition_models`` raise
    ImportError outright, which is the condition ``inject_shim`` actually
    branches on. ``monkeypatch`` restores the previous entry -- or removes
    the key if there was none -- at teardown, so the state cannot leak into
    tests running later in the same worker under ``pytest -n auto``.
    """
    monkeypatch.setitem(sys.modules, "face_recognition_models", None)


class TestInjectShim:
    def test_noop_when_real_package_works(self, tmp_path, monkeypatch):
        """If face_recognition_models is importable and callable, skip injection."""
        real = MagicMock()
        real.face_recognition_model_location.return_value = "/some/path.dat"
        monkeypatch.setitem(sys.modules, "face_recognition_models", real)

        inject_shim(tmp_path)

        assert sys.modules["face_recognition_models"] is real

    def test_injects_shim_when_package_missing(self, tmp_path, missing_frm):
        """When face_recognition_models is absent, inject shim after download."""

        def _fake_dl(name, size, dest):
            dest.write_bytes(b"model")

        with patch("pyimgtag._face_model_cache._download", side_effect=_fake_dl):
            inject_shim(tmp_path)

        shim = sys.modules.get("face_recognition_models")
        assert shim is not None
        assert callable(shim.face_recognition_model_location)
        assert callable(shim.pose_predictor_model_location)
        assert callable(shim.pose_predictor_five_point_model_location)
        assert callable(shim.cnn_face_detector_model_location)

    def test_shim_location_functions_return_strings(self, tmp_path, missing_frm):
        """Each shim location function returns a string path."""

        def _fake_dl(name, size, dest):
            dest.write_bytes(b"model")

        with patch("pyimgtag._face_model_cache._download", side_effect=_fake_dl):
            inject_shim(tmp_path)

        shim = sys.modules["face_recognition_models"]
        assert isinstance(shim.face_recognition_model_location(), str)
        assert isinstance(shim.pose_predictor_model_location(), str)
        assert isinstance(shim.pose_predictor_five_point_model_location(), str)
        assert isinstance(shim.cnn_face_detector_model_location(), str)

    def test_propagates_download_error(self, tmp_path, missing_frm):
        """If download fails, inject_shim lets the exception propagate."""
        with patch(
            "pyimgtag._face_model_cache._download",
            side_effect=OSError("timeout"),
        ):
            with pytest.raises(OSError, match="timeout"):
                inject_shim(tmp_path)

    def test_download_path_taken_even_when_pkg_resources_present(
        self, tmp_path, missing_frm, monkeypatch
    ):
        """Regression: the shim path must not depend on pkg_resources being absent.

        Previously these tests only cleared ``sys.modules``, so an installed
        ``face_recognition_models`` was re-imported from disk. That import
        happened to fail for an unrelated reason -- ``pkg_resources`` was
        missing -- which is what made ``inject_shim`` fall through to the
        download branch. Once anything put a working ``pkg_resources`` into
        ``sys.modules`` (``_inject_pkg_resources_shim`` does exactly that),
        the location lookup succeeded, ``inject_shim`` returned early, and
        the download assertions above became silent no-ops.
        """
        from pyimgtag._face_dep_check import _inject_pkg_resources_shim

        # delitem records the current entry so monkeypatch restores it at
        # teardown, including removing whatever the helper injects here.
        monkeypatch.delitem(sys.modules, "pkg_resources", raising=False)
        _inject_pkg_resources_shim()

        called = []

        def _fake_dl(name, size, dest):
            called.append(name)
            dest.write_bytes(b"model")

        with patch("pyimgtag._face_model_cache._download", side_effect=_fake_dl):
            inject_shim(tmp_path)

        assert len(called) == 4
        assert sys.modules["face_recognition_models"] is not None


class TestShimForFaceRecognition14:
    """face_recognition 1.4 does not call the shim: it looks for the files on disk.

    It asks ``importlib.util.find_spec`` for the package and reads
    ``<first search location>/models/<file>``.
    """

    NAMES = (
        "dlib_face_recognition_resnet_model_v1.dat",
        "shape_predictor_68_face_landmarks.dat",
        "shape_predictor_5_face_landmarks.dat",
        "mmod_human_face_detector.dat",
    )

    def _models_dir(self) -> Path:
        spec = importlib.util.find_spec("face_recognition_models")
        assert spec is not None and spec.submodule_search_locations
        return Path(list(spec.submodule_search_locations)[0]) / "models"

    @pytest.mark.parametrize("folder", ["face_models", "models"])
    def test_the_files_are_found_where_it_looks(self, tmp_path, missing_frm, folder):
        cache = tmp_path / folder
        cache.mkdir()
        for name in self.NAMES:
            (cache / name).write_bytes(name.encode())

        inject_shim(cache)

        found = self._models_dir()
        assert {name: (found / name).read_bytes() for name in self.NAMES} == {
            name: name.encode() for name in self.NAMES
        }

    def test_a_replaced_file_is_picked_up_without_hard_links(self, tmp_path, missing_frm):
        cache = tmp_path / "face_models"
        cache.mkdir()
        for name in self.NAMES:
            (cache / name).write_bytes(b"first")

        with patch("os.link", side_effect=OSError("not supported")):
            inject_shim(cache)
            (cache / self.NAMES[0]).write_bytes(b"second, and longer")
            sys.modules["face_recognition_models"] = None  # a new process
            inject_shim(cache)

        assert (self._models_dir() / self.NAMES[0]).read_bytes() == b"second, and longer"
