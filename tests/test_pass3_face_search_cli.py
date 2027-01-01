"""Regression tests for pass-3 bug fixes across face, search, report, and CLI modules."""

from __future__ import annotations

import argparse
import hashlib
import http.client
import io
import math
import sys
import unicodedata
import warnings
from pathlib import Path
from unittest.mock import MagicMock, patch

import numpy as np
import pytest
from PIL import Image

from pyimgtag._face_model_cache import _SHA256 as face_model_checksums
from pyimgtag._face_model_cache import _download as download_face_model
from pyimgtag.commands.faces import _handle_faces_cluster, _handle_faces_recluster
from pyimgtag.face.clustering import cluster_faces, recluster_auto
from pyimgtag.face.naming import (
    NameMatch,
    _iter_reference_images,
    apply_matches,
    match_clusters_to_references,
)
from pyimgtag.face.ocr import (
    OcrText,
    build_references_from_screenshot,
    pair_faces_with_names,
)
from pyimgtag.face.photos_importer import (
    _assign_faces_to_person,
    _bulk_applescript_app_people_property,
    _materialize_persons,
    import_photos_persons,
)
from pyimgtag.face.thumb import face_thumbnail_b64
from pyimgtag.insights_report import render_terminal
from pyimgtag.main import build_parser, main
from pyimgtag.models import FaceDetection, ImageResult, normalize_tags
from pyimgtag.progress_db import ProgressDB
from pyimgtag.search.model_cache import ModelDownloadError, ModelFile
from pyimgtag.search.model_cache import _download as download_search_model
from pyimgtag.text_fit import display_width, shorten


def _vec(*nonzero: tuple[int, float]) -> np.ndarray:
    v = np.zeros(128, dtype=np.float64)
    for idx, val in nonzero:
        v[idx] = val
    return v


def _fake_dbscan(labels: list[int], recorded: list[np.ndarray] | None = None):
    fake_cluster = type(sys)("sklearn.cluster")

    class _DBSCAN:
        def __init__(self, *args, **kwargs):
            self._labels = np.array(labels)

        def fit_predict(self, x):
            if recorded is not None:
                recorded.append(x)
            return self._labels

    fake_cluster.DBSCAN = _DBSCAN
    return fake_cluster


# ---------------------------------------------------------------------------
# 1. face/clustering.py + commands/faces.py + main.py
# ---------------------------------------------------------------------------


class TestClusteringValidationAndSafety:
    def test_recluster_missing_sklearn_does_not_clear_auto_persons(self, tmp_path: Path):
        with ProgressDB(db_path=tmp_path / "test.db") as db:
            pid = db.create_person(label="Person 1", source="auto")
            fid = db.insert_face(
                "/a.jpg", FaceDetection(image_path="/a.jpg"), embedding=_vec((0, 1.0))
            )
            db.set_person_id(fid, pid)

            with patch.dict(sys.modules, {"sklearn": None, "sklearn.cluster": None}):
                with pytest.raises(ImportError, match="scikit-learn"):
                    recluster_auto(db)

            # Existing auto person and assignment survived untouched.
            persons = db.get_persons()
            assert len(persons) == 1
            assert persons[0].person_id == pid
            assert persons[0].face_ids == [fid]

    @pytest.mark.parametrize("bad_eps", [0.0, -0.5, float("nan"), float("inf"), float("-inf")])
    def test_recluster_invalid_eps_does_not_clear_auto_persons(
        self, tmp_path: Path, bad_eps: float
    ):
        with ProgressDB(db_path=tmp_path / "test.db") as db:
            pid = db.create_person(label="Person 1", source="auto")
            fid = db.insert_face(
                "/a.jpg", FaceDetection(image_path="/a.jpg"), embedding=_vec((0, 1.0))
            )
            db.set_person_id(fid, pid)

            with patch.dict(sys.modules, {"sklearn.cluster": _fake_dbscan([0])}):
                with pytest.raises(ValueError, match="eps"):
                    recluster_auto(db, eps=bad_eps)

            persons = db.get_persons()
            assert len(persons) == 1
            assert persons[0].person_id == pid
            assert persons[0].face_ids == [fid]

    @pytest.mark.parametrize("bad_min_samples", [0, -1])
    def test_recluster_invalid_min_samples_does_not_clear_auto_persons(
        self, tmp_path: Path, bad_min_samples: int
    ):
        with ProgressDB(db_path=tmp_path / "test.db") as db:
            pid = db.create_person(label="Person 1", source="auto")
            fid = db.insert_face(
                "/a.jpg", FaceDetection(image_path="/a.jpg"), embedding=_vec((0, 1.0))
            )
            db.set_person_id(fid, pid)

            with patch.dict(sys.modules, {"sklearn.cluster": _fake_dbscan([0])}):
                with pytest.raises(ValueError, match="min_samples"):
                    recluster_auto(db, min_samples=bad_min_samples)

            persons = db.get_persons()
            assert len(persons) == 1
            assert persons[0].person_id == pid

    def test_cluster_filters_non_finite_and_wrong_dim_embeddings(self, tmp_path: Path):
        with ProgressDB(db_path=tmp_path / "test.db") as db:
            good1 = db.insert_face(
                "/g1.jpg", FaceDetection(image_path="/g1.jpg"), embedding=_vec((0, 1.0))
            )
            good2 = db.insert_face(
                "/g2.jpg", FaceDetection(image_path="/g2.jpg"), embedding=_vec((0, 1.0))
            )
            nan_emb = _vec((0, 1.0))
            nan_emb[3] = float("nan")
            inf_emb = _vec((0, 1.0))
            inf_emb[5] = float("inf")
            bad_nan = db.insert_face(
                "/nan.jpg", FaceDetection(image_path="/nan.jpg"), embedding=nan_emb
            )
            bad_inf = db.insert_face(
                "/inf.jpg", FaceDetection(image_path="/inf.jpg"), embedding=inf_emb
            )
            bad_dim = db.insert_face(
                "/dim.jpg",
                FaceDetection(image_path="/dim.jpg"),
                embedding=np.ones(64, dtype=np.float64),
            )

            seen_inputs: list[np.ndarray] = []
            with patch.dict(
                sys.modules, {"sklearn.cluster": _fake_dbscan([0, 0], recorded=seen_inputs)}
            ):
                result = cluster_faces(db)

            assert len(seen_inputs) == 1
            assert seen_inputs[0].shape == (2, 128)
            assert list(result.values()) == [[good1, good2]]
            clustered = set(next(iter(result.values())))
            assert {bad_nan, bad_inf, bad_dim}.isdisjoint(clustered)

    def test_cluster_returns_empty_when_all_embeddings_invalid(self, tmp_path: Path):
        with ProgressDB(db_path=tmp_path / "test.db") as db:
            nan_emb = np.full(128, float("nan"), dtype=np.float64)
            db.insert_face("/nan.jpg", FaceDetection(image_path="/nan.jpg"), embedding=nan_emb)

            with patch.dict(sys.modules, {"sklearn.cluster": _fake_dbscan([])}):
                assert cluster_faces(db) == {}

    @pytest.mark.parametrize("sub", ["cluster", "recluster"])
    @pytest.mark.parametrize(
        "flag,value",
        [
            ("--eps", "0"),
            ("--eps", "-0.5"),
            ("--eps", "nan"),
            ("--eps", "inf"),
            ("--min-samples", "0"),
            ("--min-samples", "-2"),
        ],
    )
    def test_cli_rejects_invalid_eps_and_min_samples(self, sub: str, flag: str, value: str):
        with pytest.raises(SystemExit) as exc:
            build_parser().parse_args(["faces", sub, flag, value])
        assert exc.value.code == 2

    def test_cli_handlers_catch_missing_sklearn_cleanly(self, tmp_path: Path, capsys):
        db_path = tmp_path / "test.db"
        with ProgressDB(db_path=db_path) as db:
            pid = db.create_person(label="Person 1", source="auto")
            fid = db.insert_face(
                "/a.jpg", FaceDetection(image_path="/a.jpg"), embedding=_vec((0, 1.0))
            )
            db.set_person_id(fid, pid)

        args = argparse.Namespace(db=str(db_path), eps=0.5, min_samples=2, yes=True)
        with patch.dict(sys.modules, {"sklearn": None, "sklearn.cluster": None}):
            assert _handle_faces_cluster(args) == 1
            assert "scikit-learn" in capsys.readouterr().err

            assert _handle_faces_recluster(args) == 1
            assert "scikit-learn" in capsys.readouterr().err

        # Auto person was not wiped when recluster failed due to missing sklearn.
        with ProgressDB(db_path=db_path) as db:
            assert len(db.get_persons()) == 1


# ---------------------------------------------------------------------------
# 2. face/photos_importer.py
# ---------------------------------------------------------------------------


class TestPhotosImporterFixes:
    def test_assign_deduplicates_uuids(self, tmp_path: Path):
        with ProgressDB(db_path=tmp_path / "test.db") as db:
            pid = db.create_person(label="Bob", confirmed=True, source="photos", trusted=True)
            # Group photo with no reference centroid -> skipped once, not three times.
            db.insert_face(
                "/p/grp.jpg", FaceDetection(image_path="/p/grp.jpg"), embedding=_vec((0, 1.0))
            )
            db.insert_face(
                "/p/grp.jpg", FaceDetection(image_path="/p/grp.jpg"), embedding=_vec((10, 1.0))
            )

            skipped = _assign_faces_to_person(db, pid, ["grp", "grp", "grp"])
            assert skipped == 1

    def test_assign_filters_non_finite_and_wrong_shape_embeddings(self, tmp_path: Path):
        with ProgressDB(db_path=tmp_path / "test.db") as db:
            pid = db.create_person(label="Alice", confirmed=True, source="photos", trusted=True)
            # Valid seed + corrupted seeds (NaN and wrong-dim)
            valid_seed = db.insert_face(
                "/p/s1.jpg", FaceDetection(image_path="/p/s1.jpg"), embedding=_vec((0, 1.0))
            )
            nan_vec = _vec((0, 1.0))
            nan_vec[0] = float("nan")
            bad_seed1 = db.insert_face(
                "/p/s2.jpg", FaceDetection(image_path="/p/s2.jpg"), embedding=nan_vec
            )
            bad_seed2 = db.insert_face(
                "/p/s3.jpg",
                FaceDetection(image_path="/p/s3.jpg"),
                embedding=np.ones(64, dtype=np.float64),
            )
            for fid in (valid_seed, bad_seed1, bad_seed2):
                db.set_person_id(fid, pid)

            # Group photo: one valid Alice match + one NaN candidate + one wrong-dim candidate.
            alice_face = db.insert_face(
                "/p/grp.jpg",
                FaceDetection(image_path="/p/grp.jpg"),
                embedding=_vec((0, 1.0), (1, 0.02)),
            )
            db.insert_face("/p/grp.jpg", FaceDetection(image_path="/p/grp.jpg"), embedding=nan_vec)
            db.insert_face(
                "/p/grp.jpg",
                FaceDetection(image_path="/p/grp.jpg"),
                embedding=np.ones(32, dtype=np.float64),
            )

            skipped = _assign_faces_to_person(db, pid, ["grp"])
            assert skipped == 0
            alice = next(p for p in db.get_persons() if p.person_id == pid)
            assert alice_face in alice.face_ids

    def test_assign_does_not_steal_lookalike_in_already_assigned_group_photo(self, tmp_path: Path):
        with ProgressDB(db_path=tmp_path / "test.db") as db:
            pid = db.create_person(label="Alice", confirmed=True, source="photos", trusted=True)
            alice_face = db.insert_face(
                "/p/group.jpg", FaceDetection(image_path="/p/group.jpg"), embedding=_vec((0, 1.0))
            )
            db.set_person_id(alice_face, pid)
            # Close lookalike/relative (dist ~0.2 < 0.5) left unassigned in same photo.
            relative = db.insert_face(
                "/p/group.jpg",
                FaceDetection(image_path="/p/group.jpg"),
                embedding=_vec((0, 1.0), (1, 0.2)),
            )

            skipped = _assign_faces_to_person(db, pid, ["group"])
            assert skipped == 1
            alice = next(p for p in db.get_persons() if p.person_id == pid)
            assert alice.face_ids == [alice_face]
            assert relative not in alice.face_ids

    def test_app_people_property_script_excludes_every_person_and_runs_on_parse_error(
        self, tmp_path: Path
    ):
        prop_script = _bulk_applescript_app_people_property()
        assert "every person" not in prop_script
        assert "set _people_list to persons" in prop_script
        assert "set _people_list to people" in prop_script
        assert "photos of p" in prop_script

        calls: list[str] = []

        def _fake_run(script: str):
            calls.append(script)
            proc = MagicMock()
            if "every person" in script:
                proc.returncode = 1
                proc.stdout = ""
                proc.stderr = "syntax error: Expected class name but found identifier. (-2741)"
            elif "persons of p" in script:
                # Per-photo property script compiles but returns 0 persons.
                proc.returncode = 0
                proc.stdout = "uuid1\t\n"
                proc.stderr = ""
            else:
                # App-level property-only script compiles and returns Alice.
                proc.returncode = 0
                proc.stdout = "uuid1\tAlice\n"
                proc.stderr = ""
            return proc

        with ProgressDB(db_path=tmp_path / "test.db") as db:
            with (
                patch.dict("sys.modules", {"osxphotos": None}),
                patch("pyimgtag.face.photos_importer.is_applescript_available", new=lambda: True),
                patch("pyimgtag.face.photos_importer._run_bulk_osascript", side_effect=_fake_run),
            ):
                imported, _ = import_photos_persons(db)

            assert imported == 1
            assert [p.label for p in db.get_persons()] == ["Alice"]
            # Third call is the property-only app-level script (no 'every person').
            assert len(calls) == 3
            assert "every person" not in calls[2]
            assert "photos of p" in calls[2]

    def test_materialize_matches_existing_trusted_or_confirmed_person_regardless_of_source(
        self, tmp_path: Path
    ):
        with ProgressDB(db_path=tmp_path / "test.db") as db:
            manual_id = db.create_person(
                label="Alice", confirmed=True, source="manual", trusted=True
            )
            fid = db.insert_face("/p/u1.jpg", FaceDetection(image_path="/p/u1.jpg"))

            imported, skipped = _materialize_persons(db, {"Alice": ["u1"]}, lambda _m: None)

            assert imported == 0
            assert skipped == 0
            persons = db.get_persons()
            assert len(persons) == 1
            assert persons[0].person_id == manual_id
            assert fid in persons[0].face_ids


# ---------------------------------------------------------------------------
# 3. face/naming.py
# ---------------------------------------------------------------------------


class TestFaceNamingFixes:
    def test_iter_reference_images_strips_and_skips_blank_names(self, tmp_path: Path):
        (tmp_path / "  Alice  .jpg").write_bytes(b"x")
        (tmp_path / "   .jpg").write_bytes(b"x")
        # Windows silently strips trailing spaces from directory names on mkdir().
        padded_dir = tmp_path / ("  Bob" if sys.platform == "win32" else "  Bob  ")
        padded_dir.mkdir()
        (padded_dir / "01.png").write_bytes(b"x")
        if sys.platform != "win32":
            blank_dir = tmp_path / "   "
            blank_dir.mkdir()
            (blank_dir / "01.jpg").write_bytes(b"x")

        pairs = [(p.name, name) for p, name in _iter_reference_images(tmp_path)]
        names = [name for _, name in pairs]
        assert "Alice" in names
        assert "Bob" in names
        assert all(n and n == n.strip() for n in names)
        assert len(pairs) == 2

    def test_apply_matches_strips_names_and_skips_blank(self, tmp_path: Path):
        with ProgressDB(db_path=tmp_path / "test.db") as db:
            existing = db.create_person(label="Alice", trusted=True, confirmed=True)
            auto1 = db.create_person(label="Person 1")
            fid1 = db.insert_face("/1.jpg", FaceDetection(image_path="/1.jpg"))
            db.set_person_id(fid1, auto1)
            auto2 = db.create_person(label="Person 2")
            fid2 = db.insert_face("/2.jpg", FaceDetection(image_path="/2.jpg"))
            db.set_person_id(fid2, auto2)

            res = apply_matches(
                db,
                [
                    NameMatch(
                        person_id=auto1,
                        current_label="Person 1",
                        name="  Alice  ",
                        distance=0.1,
                        face_count=1,
                    ),
                    NameMatch(
                        person_id=auto2,
                        current_label="Person 2",
                        name="   ",
                        distance=0.1,
                        face_count=1,
                    ),
                ],
            )
            assert res == {"renamed": 0, "merged": 1}
            alice = next(p for p in db.get_persons() if p.person_id == existing)
            assert fid1 in alice.face_ids
            # Blank match left Person 2 untouched.
            p2 = next(p for p in db.get_persons() if p.person_id == auto2)
            assert p2.label == "Person 2"

    def test_match_clusters_filters_non_finite_and_wrong_shape_embeddings(self, tmp_path: Path):
        with ProgressDB(db_path=tmp_path / "test.db") as db:
            auto = db.create_person(label="Person 1")
            nan_emb = _vec((0, 1.0))
            nan_emb[2] = float("nan")
            for path, emb in [
                ("/1.jpg", _vec((0, 1.0))),
                ("/2.jpg", nan_emb),
                ("/3.jpg", np.ones(64, dtype=np.float64)),
            ]:
                fid = db.insert_face(path, FaceDetection(image_path=path), embedding=emb)
                db.set_person_id(fid, auto)

            references = {
                "Alice": [_vec((0, 1.0)), nan_emb, np.ones(32, dtype=np.float64)],
                "Corrupt": [np.full(128, float("inf"), dtype=np.float64)],
            }
            matches = match_clusters_to_references(db, references)
            assert len(matches) == 1
            assert matches[0].person_id == auto
            assert matches[0].name == "Alice"
            assert math.isfinite(matches[0].distance)


# ---------------------------------------------------------------------------
# 4. _face_model_cache.py
# ---------------------------------------------------------------------------


class TestFaceModelCacheDownload:
    def test_rejects_empty_file_and_cleans_temp(self, tmp_path: Path):
        dest = tmp_path / "model.dat"

        def _write_empty(_url, path):
            Path(path).write_bytes(b"")

        with warnings.catch_warnings():
            warnings.simplefilter("ignore", UserWarning)
            with patch("urllib.request.urlretrieve", side_effect=_write_empty):
                with pytest.raises(OSError, match="empty"):
                    download_face_model("model.dat", 100, dest)

        assert not dest.exists()
        assert list(tmp_path.iterdir()) == []

    def test_rejects_git_lfs_pointer_and_cleans_temp(self, tmp_path: Path):
        dest = tmp_path / "model.dat"
        lfs = b"version https://git-lfs.github.com/spec/v1\noid sha256:abc\nsize 123\n"

        def _write_lfs(_url, path):
            Path(path).write_bytes(lfs)

        with warnings.catch_warnings():
            warnings.simplefilter("ignore", UserWarning)
            with patch("urllib.request.urlretrieve", side_effect=_write_lfs):
                with pytest.raises(OSError, match="Git LFS"):
                    download_face_model("model.dat", 100, dest)

        assert not dest.exists()
        assert list(tmp_path.iterdir()) == []

    def test_cleans_temp_on_keyboard_interrupt(self, tmp_path: Path):
        dest = tmp_path / "model.dat"

        def _interrupt(_url, path):
            Path(path).write_bytes(b"partial")
            raise KeyboardInterrupt()

        with warnings.catch_warnings():
            warnings.simplefilter("ignore", UserWarning)
            with patch("urllib.request.urlretrieve", side_effect=_interrupt):
                with pytest.raises(KeyboardInterrupt):
                    download_face_model("model.dat", 100, dest)

        assert not dest.exists()
        assert list(tmp_path.iterdir()) == []

    def test_uses_unique_temp_and_replaces_existing(self, tmp_path: Path, monkeypatch):
        expected = hashlib.sha256(b"new-binary-model-data").hexdigest()
        monkeypatch.setitem(face_model_checksums, "model.dat", expected)
        dest = tmp_path / "model.dat"
        dest.write_bytes(b"old")
        seen_paths: list[Path] = []

        def _write_ok(_url, path):
            p = Path(path)
            seen_paths.append(p)
            p.write_bytes(b"new-binary-model-data")

        with warnings.catch_warnings():
            warnings.simplefilter("ignore", UserWarning)
            with patch("urllib.request.urlretrieve", side_effect=_write_ok):
                download_face_model("model.dat", 100, dest)

        assert dest.read_bytes() == b"new-binary-model-data"
        assert len(seen_paths) == 1
        assert seen_paths[0].parent == tmp_path
        assert seen_paths[0].name.startswith(".model.dat.")
        assert seen_paths[0].suffix == ".tmp"
        assert not seen_paths[0].exists()


# ---------------------------------------------------------------------------
# 5. search/model_cache.py
# ---------------------------------------------------------------------------


class TestSearchModelCacheDownload:
    def test_progress_goes_to_stderr_and_installs_atomically(self, tmp_path: Path, capsys):
        payload = b"onnx-model-bytes"
        digest = hashlib.sha256(payload).hexdigest()
        model = ModelFile("test.onnx", digest, len(payload))
        dest = tmp_path / "test.onnx"
        seen_paths: list[Path] = []

        def _write_ok(_url, path):
            p = Path(path)
            seen_paths.append(p)
            p.write_bytes(payload)

        with patch("urllib.request.urlretrieve", side_effect=_write_ok):
            download_search_model(model, dest, progress=True)

        captured = capsys.readouterr()
        assert captured.out == ""
        assert "downloading test.onnx" in captured.err
        assert dest.read_bytes() == payload
        assert seen_paths[0].parent == tmp_path
        assert seen_paths[0].name.startswith(".test.onnx.")
        assert not seen_paths[0].exists()

    def test_http_exception_raises_model_download_error_and_cleans_temp(self, tmp_path: Path):
        model = ModelFile("test.onnx", "0" * 64, 100)
        dest = tmp_path / "test.onnx"

        def _incomplete(_url, path):
            Path(path).write_bytes(b"partial")
            raise http.client.IncompleteRead(b"partial", 100)

        with patch("urllib.request.urlretrieve", side_effect=_incomplete):
            with pytest.raises(ModelDownloadError, match="Could not download test.onnx"):
                download_search_model(model, dest, progress=False)

        assert not dest.exists()
        assert list(tmp_path.iterdir()) == []

    def test_keyboard_interrupt_cleans_temp(self, tmp_path: Path):
        model = ModelFile("test.onnx", "0" * 64, 100)
        dest = tmp_path / "test.onnx"

        def _interrupt(_url, path):
            Path(path).write_bytes(b"partial")
            raise KeyboardInterrupt()

        with patch("urllib.request.urlretrieve", side_effect=_interrupt):
            with pytest.raises(KeyboardInterrupt):
                download_search_model(model, dest, progress=False)

        assert not dest.exists()
        assert list(tmp_path.iterdir()) == []


# ---------------------------------------------------------------------------
# 7. face/ocr.py
# ---------------------------------------------------------------------------


class TestFaceOcrFixes:
    def test_pair_skips_whitespace_only_ocr_entries(self):
        faces = [(0.1, 0.1, 0.2, 0.2)]  # bottom at 0.3, cx 0.2
        # Blank text sits directly below the face (closer than the real caption).
        texts = [
            OcrText(text="   ", x=0.15, y=0.31, w=0.1, h=0.02),
            OcrText(text="Alice", x=0.15, y=0.35, w=0.1, h=0.02),
        ]
        assert pair_faces_with_names(faces, texts) == [(0, "Alice")]

    def test_build_references_uses_exif_transposed_dimensions(self, tmp_path: Path, monkeypatch):
        # Stored 800x400 with EXIF orientation 6 (90° CW) -> transposed 400x800.
        shot = tmp_path / "rotated.jpg"
        img = Image.new("RGB", (800, 400), "white")
        exif = img.getexif()
        exif[0x0112] = 6  # Orientation = Rotate 90 CW
        img.save(shot, format="JPEG", exif=exif)

        emb = _vec((0, 1.0))
        # Face in transposed 400x800 coords: x=100..200 (norm 0.25..0.50, cx=0.375),
        # y=400..600 (norm 0.50..0.75, bottom=0.75).
        # If raw 800x400 were used, norm bottom would be 600/400 = 1.50 and fail to pair!
        detections = [
            (
                FaceDetection(
                    image_path=str(shot),
                    bbox_x=100,
                    bbox_y=400,
                    bbox_w=100,
                    bbox_h=200,
                    confidence=1.0,
                ),
                emb,
            )
        ]
        ocr = [OcrText(text="Alice", x=0.325, y=0.78, w=0.1, h=0.03)]
        monkeypatch.setattr("pyimgtag.face.embedding.detect_and_encode", lambda *a, **k: detections)
        monkeypatch.setattr("pyimgtag.face.ocr.recognize_text", lambda *a, **k: ocr)

        refs = build_references_from_screenshot(shot)
        assert list(refs) == ["Alice"]
        assert np.array_equal(refs["Alice"][0], emb)


# ---------------------------------------------------------------------------
# 8. commands/tags.py (case-insensitive Unicode dry-run counts)
# ---------------------------------------------------------------------------


class TestTagsUnicodeDryRunCounts:
    def test_dry_run_counts_unicode_and_mixed_case_tags(self, tmp_path: Path, capsys, monkeypatch):
        monkeypatch.setenv("PYIMGTAG_NO_UPDATE_CHECK", "1")
        db_path = tmp_path / "tags.db"
        with ProgressDB(db_path) as db:
            for name, tags in (
                ("a.jpg", ["Café"]),
                ("b.jpg", ["café"]),
                ("c.jpg", ["Москва"]),
                ("d.jpg", ["МОСКВА"]),
            ):
                img = tmp_path / name
                db.mark_done(img, ImageResult(file_path=str(img), file_name=name, tags=tags))

        assert main(["tags", "rename", "CAFÉ", "coffee", "--dry-run", "--db", str(db_path)]) == 0
        assert "in 2 image(s)" in capsys.readouterr().err

        assert main(["tags", "delete", "москва", "--dry-run", "--db", str(db_path)]) == 0
        assert "from 2 image(s)" in capsys.readouterr().err

        assert main(["tags", "merge", "Москва", "city", "--dry-run", "--db", str(db_path)]) == 0
        assert "in 2 image(s)" in capsys.readouterr().err

    @pytest.mark.parametrize(
        "argv",
        [
            ["tags", "rename", "old", "new", "--dry-run"],
            ["tags", "delete", "old", "--dry-run"],
            ["tags", "merge", "old", "new", "--dry-run"],
        ],
    )
    def test_dry_run_does_not_create_missing_db(
        self, tmp_path: Path, capsys, monkeypatch, argv: list[str]
    ):
        monkeypatch.setenv("PYIMGTAG_NO_UPDATE_CHECK", "1")
        missing = tmp_path / "typo.db"
        assert main([*argv, "--db", str(missing)]) == 1
        assert not missing.exists()
        assert "no database at" in capsys.readouterr().err


# ---------------------------------------------------------------------------
# 9. text_fit.py
# ---------------------------------------------------------------------------


class TestShortenDisplayWidth:
    def test_wide_cjk_respects_display_width(self):
        text = "東京旅行アルバム写真"
        for width in range(1, 15):
            out = shorten(text, width)
            assert display_width(out) <= width

    def test_combining_marks_not_split_across_cut(self):
        # "cafe\u0301" has 4 display cells (c, a, f, e+acute)
        text = "cafe\u0301 au lait"
        out = shorten(text, 5)
        assert display_width(out) <= 5
        assert out == "cafe\u0301…"
        # No orphan combining mark right after anything or at start
        assert not unicodedata.combining(out[0])

    def test_non_positive_width(self):
        assert shorten("hello", 0) == ""
        assert shorten("hello", -3) == ""
        assert shorten("hello", 1) == "…"


# ---------------------------------------------------------------------------
# 10. insights_report.py
# ---------------------------------------------------------------------------


class TestInsightsOtherStatuses:
    def test_shows_other_statuses_even_when_by_status_has_two_or_fewer_keys(self):
        doc = {
            "schema_version": 1,
            "empty": False,
            "overview": {
                "total": 5,
                "ok": 3,
                "error": 0,
                "by_status": {"ok": 3, "pending": 2},
                "size_bytes": 1000,
                "oldest": "2024-01-01",
                "newest": "2024-01-02",
            },
        }
        out = render_terminal(doc)
        assert "Other statuses" in out
        assert "pending=2" in out

    def test_omits_other_statuses_when_only_ok_and_error(self):
        doc = {
            "schema_version": 1,
            "empty": False,
            "overview": {
                "total": 4,
                "ok": 3,
                "error": 1,
                "by_status": {"ok": 3, "error": 1},
                "size_bytes": 1000,
                "oldest": "2024-01-01",
                "newest": "2024-01-02",
            },
        }
        out = render_terminal(doc)
        assert "Other statuses" not in out


# ---------------------------------------------------------------------------
# 11. commands/prompt_cmd.py
# ---------------------------------------------------------------------------


class TestPromptShowRenderedNewline:
    @pytest.mark.parametrize("is_tty", [True, False])
    def test_always_writes_single_trailing_newline(self, is_tty: bool, monkeypatch):
        monkeypatch.setenv("PYIMGTAG_NO_UPDATE_CHECK", "1")
        buf = io.StringIO()
        buf.isatty = lambda: is_tty  # type: ignore[method-assign]
        monkeypatch.setattr(sys, "stdout", buf)

        assert main(["prompt", "show", "--rendered"]) == 0
        out = buf.getvalue()
        assert out.endswith("\n")
        assert not out.endswith("\n\n")


# ---------------------------------------------------------------------------
# 12. face/thumb.py
# ---------------------------------------------------------------------------


class TestFaceThumbValidation:
    @pytest.mark.parametrize("bad_size", [0, -1, -120])
    def test_non_positive_size_returns_none(self, tmp_path: Path, bad_size: int):
        path = tmp_path / "face.jpg"
        Image.new("RGB", (100, 100), color=(10, 20, 30)).save(path, "JPEG")
        assert face_thumbnail_b64(str(path), 10, 10, 50, 50, size=bad_size) is None

    def test_resize_failure_returns_none(self, tmp_path: Path):
        path = tmp_path / "face.jpg"
        Image.new("RGB", (100, 100), color=(10, 20, 30)).save(path, "JPEG")
        with patch.object(Image.Image, "resize", side_effect=ValueError("bad size")):
            assert face_thumbnail_b64(str(path), 10, 10, 50, 50, size=60) is None


# ---------------------------------------------------------------------------
# 13. main.py PYIMGTAG_BACKEND empty env
# ---------------------------------------------------------------------------


class TestEmptyBackendEnvFallback:
    @pytest.mark.parametrize(
        "argv",
        [
            ["run", "--input-dir", "/tmp"],
            ["watch", "--input-dir", "/tmp"],
            ["judge", "--input-dir", "/tmp"],
        ],
    )
    def test_empty_pyimgtag_backend_falls_back_to_ollama(self, argv: list[str], monkeypatch):
        monkeypatch.setenv("PYIMGTAG_BACKEND", "")
        args = build_parser().parse_args(argv)
        assert args.backend == "ollama"


# ---------------------------------------------------------------------------
# 14. models.py
# ---------------------------------------------------------------------------


class TestModelsFixes:
    @pytest.mark.parametrize("max_tags", [0, -1, -10])
    def test_normalize_tags_non_positive_max_returns_empty(self, max_tags: int):
        assert normalize_tags(["sunset", "beach"], max_tags=max_tags) == []

    def test_build_description_blank_summary_returns_none(self):
        assert ImageResult(scene_summary="   \t\n  ").build_description() is None

    def test_build_description_strips_summary_and_parses_exif_colon_date(self):
        r = ImageResult(
            scene_summary="  sunrise over the Alps  ",
            nearest_city="Zurich",
            nearest_country="Switzerland",
            image_date="2026:04:15 06:30:00",
        )
        assert r.build_description() == "sunrise over the Alps. Zurich, Switzerland. April 2026."
