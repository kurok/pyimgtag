"""Regression tests for bugs uncovered during the second-pass deep audit."""

from __future__ import annotations

import argparse
import csv
import shutil
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from pyimgtag.commands.events import _apply_export, _apply_keywords
from pyimgtag.commands.export import tag_tree_to_xml
from pyimgtag.commands.faces import _write_person_keywords
from pyimgtag.commands.search import _structured_filter
from pyimgtag.commands.watch import WatchLock, lock_path_for_db
from pyimgtag.dedup_groups import _candidate_pairs, quarantine_destination
from pyimgtag.events import Event, PhotoPoint
from pyimgtag.exif_reader import _parse_gps_ifd
from pyimgtag.exif_writer import write_xmp_sidecar
from pyimgtag.filters import parse_day
from pyimgtag.models import FaceDetection, ImageResult, JudgeResult, JudgeScores
from pyimgtag.ollama_client import _parse_judge_response, _parse_response
from pyimgtag.output_writer import write_csv, write_rows_csv
from pyimgtag.place_names import place_matches
from pyimgtag.preflight import check_ollama, check_ollama_model
from pyimgtag.progress_db import ProgressDB
from pyimgtag.prompt_template import PromptTemplateError, validate_template
from pyimgtag.service_units import _quote_systemd_arg
from pyimgtag.video import _safe_media_arg, sample_positions


def test_exiftool_argfile_spills_merge_newlines_and_escapes_hash_paths():
    from pyimgtag import exiftool

    captured_argfile: dict[str, str] = {}

    def fake_subproc(cmd, _timeout):
        idx = cmd.index("-@")
        captured_argfile["text"] = Path(cmd[idx + 1]).read_text(encoding="utf-8")
        return MagicMock(returncode=0, stdout=b"", stderr=b"")

    with patch("pyimgtag.exiftool._execute", side_effect=fake_subproc):
        exiftool.run(["exiftool", "-XMP:Subject+=line1\n-overwrite_original", "#hash.jpg"])

    lines = captured_argfile["text"].splitlines()
    assert "-XMP:Subject+=line1 -overwrite_original" in lines
    assert "-overwrite_original" not in lines
    assert "./#hash.jpg" in lines


def test_faces_apply_merges_xmp_sidecar_instead_of_wiping(tmp_path):
    args = argparse.Namespace(sidecar_only=True, hierarchical_keywords=True)
    with patch("pyimgtag.exif_writer.write_xmp_sidecar", return_value=None) as mock_sidecar:
        err = _write_person_keywords("/photos/IMG_0001.CR3", ["person:Alice"], args)
    assert err is None
    assert mock_sidecar.call_args.kwargs["merge"] is True

    # Verify write_xmp_sidecar(merge=True) emits -= and += rather than clearing Subject=
    raw = tmp_path / "a.cr3"
    raw.touch()
    captured: list[list[str]] = []
    with (
        patch("pyimgtag.exif_writer.is_exiftool_available", return_value=True),
        patch(
            "pyimgtag.exif_writer._run_exiftool",
            side_effect=lambda a, timeout=30: (
                captured.append(a) or MagicMock(returncode=0, stderr="")
            ),
        ),
    ):
        err = write_xmp_sidecar(str(raw), keywords=["person:Alice"], merge=True)
    assert err is None
    assert "-XMP:Subject=" not in captured[-1]
    assert "-XMP:Subject-=person:Alice" in captured[-1]
    assert "-XMP:Subject+=person:Alice" in captured[-1]


def test_events_apply_keywords_routes_raw_to_sidecar_and_skips_photos_library(tmp_path):
    raw_file = str(tmp_path / "shot.cr3")
    lib_file = str(tmp_path / "Photos.photoslibrary" / "originals" / "a.jpg")
    with ProgressDB(db_path=tmp_path / "test.db") as db:
        with (
            patch.object(db, "event_paths", return_value=[raw_file, lib_file]),
            patch("pyimgtag.exif_writer.write_xmp_sidecar", return_value=None) as mock_sidecar,
            patch("pyimgtag.exif_writer.write_exif_description") as mock_direct,
        ):
            args = argparse.Namespace(dry_run=False, hierarchical_keywords=False)
            rc = _apply_keywords(args, db, [{"id": 1, "name": "Lisbon"}])
    assert rc == 0
    mock_sidecar.assert_called_once()
    assert mock_sidecar.call_args.kwargs["merge"] is True
    mock_direct.assert_not_called()


@pytest.mark.parametrize(
    ("errors", "dry_run", "code", "last_line"),
    [
        ([None, None], False, 0, "wrote 2 keyword(s); 0 failed; 1 skipped."),
        (["read-only", None], False, 1, "wrote 1 keyword(s); 1 failed; 1 skipped."),
        (["read-only", "read-only"], False, 1, "wrote 0 keyword(s); 2 failed; 1 skipped."),
        ([], True, 0, "would write 2 keyword(s); 0 failed; 1 skipped."),
    ],
)
def test_events_apply_keywords_fails_when_any_write_failed(
    tmp_path, capsys, errors, dry_run, code, last_line
):
    """A photo of Apple Photos is skipped on purpose, and is no failure."""
    original = tmp_path / "Photos.photoslibrary" / "originals" / "c.jpg"
    paths = [str(tmp_path / "a.jpg"), str(tmp_path / "b.jpg"), str(original)]
    for path in paths[:2]:
        Path(path).write_bytes(b"x")  # a preview counts a missing photo as failed
    with ProgressDB(db_path=tmp_path / "test.db") as db:
        with (
            patch.object(db, "event_paths", return_value=paths),
            patch("pyimgtag.exif_writer.write_exif_description", side_effect=errors),
        ):
            args = argparse.Namespace(dry_run=dry_run, hierarchical_keywords=False)
            assert _apply_keywords(args, db, [{"id": 1, "name": "Lisbon"}]) == code
    assert capsys.readouterr().err.splitlines()[-1] == last_line


@pytest.mark.parametrize("copy", [True, False], ids=["copy", "link"])
def test_events_apply_export_fails_when_any_photo_failed(tmp_path, capsys, monkeypatch, copy):
    photos = [tmp_path / name for name in ("a.jpg", "b.jpg", "c.jpg")]
    for photo in photos:
        photo.write_bytes(photo.name.encode())
    real_copy = shutil.copy2

    def all_but_b(source, dest):
        """A copy stands in for a link too: Windows may not allow links here."""
        if Path(source).name == "b.jpg":
            raise OSError("disk full")
        real_copy(source, dest)

    monkeypatch.setattr("shutil.copy2", all_but_b)
    monkeypatch.setattr("os.symlink", all_but_b)
    args = argparse.Namespace(export_dir=str(tmp_path / "out"), copy=copy, dry_run=False)
    with ProgressDB(db_path=tmp_path / "test.db") as db:
        with patch.object(db, "event_paths", return_value=[str(p) for p in photos]):
            first = _apply_export(args, db, [{"id": 1, "name": "Trip"}])
            first_err = capsys.readouterr().err
            again = _apply_export(args, db, [{"id": 1, "name": "Trip"}])
            again_err = capsys.readouterr().err
    verb = "copied" if copy else "linked"
    assert first == 1
    assert "b.jpg: disk full" in first_err
    assert first_err.endswith(f"; 2 photo(s) {verb}, 0 skipped, 1 failed.\n")
    # What an earlier run made is still a skip, and no failure.
    assert again == 1
    assert again_err.endswith(f"; 0 photo(s) {verb}, 2 skipped, 1 failed.\n")


def _one_photo_only_in_icloud(tmp_path):
    originals = tmp_path / "L.photoslibrary" / "originals" / "A"
    originals.mkdir(parents=True)
    drive = tmp_path / "drive"
    drive.mkdir()
    (drive / ".b.jpg.icloud").write_bytes(b"x")
    return [str(originals / "a.heic"), str(drive / "b.jpg")]


def test_events_apply_export_skips_photos_that_are_only_in_icloud(tmp_path, capsys):
    paths = _one_photo_only_in_icloud(tmp_path)
    args = argparse.Namespace(export_dir=str(tmp_path / "out"), copy=True, dry_run=False)
    with ProgressDB(db_path=tmp_path / "test.db") as db:
        with patch.object(db, "event_paths", return_value=paths):
            assert _apply_export(args, db, [{"id": 1, "name": "Trip"}]) == 0
            paths.append(str(tmp_path / "drive" / "gone.jpg"))
            assert _apply_export(args, db, [{"id": 1, "name": "Trip"}]) == 1
    err = capsys.readouterr().err
    assert "b.jpg: skipped, it may be only in iCloud" in err
    assert "; 0 photo(s) copied, 2 skipped.\n" in err
    assert err.endswith("; 0 photo(s) copied, 2 skipped, 1 failed.\n")


def test_events_apply_keywords_skips_photos_that_are_only_in_icloud(tmp_path, capsys):
    path = _one_photo_only_in_icloud(tmp_path)[1]
    args = argparse.Namespace(write_keywords=True, dry_run=False)
    with ProgressDB(db_path=tmp_path / "test.db") as db:
        with patch.object(db, "event_paths", return_value=[path]):
            assert _apply_keywords(args, db, [{"id": 1, "name": "Trip"}]) == 0
    err = capsys.readouterr().err
    assert "b.jpg: skipped, it may be only in iCloud" in err
    assert err.splitlines()[-1] == "wrote 0 keyword(s); 0 failed; 1 skipped."


@pytest.mark.parametrize("state", ["away", "empty"])
def test_events_apply_export_fails_when_the_library_is_away(tmp_path, capsys, state):
    package = tmp_path / "L.photoslibrary"
    if state == "empty":
        package.mkdir()
    path = str(package / "originals" / "A" / "a.heic")
    args = argparse.Namespace(export_dir=str(tmp_path / "out"), copy=True, dry_run=False)
    with ProgressDB(db_path=tmp_path / "test.db") as db:
        with patch.object(db, "event_paths", return_value=[path]):
            assert _apply_export(args, db, [{"id": 1, "name": "Trip"}]) == 1
    assert capsys.readouterr().err.endswith("; 0 photo(s) copied, 0 skipped, 1 failed.\n")


def test_events_apply_keywords_writes_a_sidecar_without_its_photo(tmp_path, capsys):
    """A RAW file in iCloud Drive: its keywords go to the .xmp file that is there."""
    for name in (".a.nef.icloud", ".b.jpg.icloud", "a.xmp", "b.xmp"):
        (tmp_path / name).write_text("x")
    paths = [str(tmp_path / "a.nef"), str(tmp_path / "b.jpg")]
    args = argparse.Namespace(write_keywords=True, dry_run=False)
    with ProgressDB(db_path=tmp_path / "test.db") as db:
        with (
            patch.object(db, "event_paths", return_value=paths),
            patch("pyimgtag.exif_writer.write_xmp_sidecar", return_value=None) as write,
        ):
            assert _apply_keywords(args, db, [{"id": 1, "name": "Trip"}]) == 0
    assert [call.args[0] for call in write.call_args_list] == paths[:1]
    last = capsys.readouterr().err.splitlines()[-1]
    assert last == "wrote 1 keyword(s); 0 failed; 1 skipped."


def test_events_apply_export_disambiguates_colliding_basenames(tmp_path):
    d1 = tmp_path / "cam1"
    d2 = tmp_path / "cam2"
    d1.mkdir()
    d2.mkdir()
    f1 = d1 / "IMG_0001.JPG"
    f2 = d2 / "IMG_0001.JPG"
    f1.write_bytes(b"111")
    f2.write_bytes(b"222")
    export_dir = tmp_path / "albums"
    with ProgressDB(db_path=tmp_path / "test.db") as db:
        with patch.object(db, "event_paths", return_value=[str(f1), str(f2)]):
            args = argparse.Namespace(export_dir=str(export_dir), copy=True, dry_run=False)
            assert _apply_export(args, db, [{"id": 1, "name": "Trip"}]) == 0
    files = sorted((export_dir / "Trip").iterdir())
    assert [f.name for f in files] == ["IMG_0001.JPG", "IMG_0001_2.JPG"]


def test_quarantine_destination_blocks_traversal_and_high_threshold_candidate_pairs(tmp_path):
    dest = quarantine_destination("../../etc/passwd.jpg", str(tmp_path / "q"))
    assert dest.resolve().is_relative_to((tmp_path / "q").resolve())

    # threshold >= 32 must fall back cleanly instead of raising ValueError.
    pairs = list(_candidate_pairs([0, 0xFFFFFFFFFFFFFFFF, 1], 64, [0, 1, 2], threshold=40))
    assert len(pairs) == 3


def test_csv_formula_neutralization_and_digikam_xml_control_chars(tmp_path):
    out = tmp_path / "out.csv"
    write_csv(
        [
            ImageResult(
                file_path="/a.jpg",
                file_name="a.jpg",
                tags=["=CMD|'/C calc'!A0"],
                scene_summary="+1+1",
                gps_lat=-33.8688,
                gps_lon=-151.2093,
            )
        ],
        out,
    )
    rows = list(csv.DictReader(out.open(encoding="utf-8")))
    assert rows[0]["tags"].startswith("'=")
    assert rows[0]["scene_summary"].startswith("'+")
    # Numeric negative coordinates stay numeric (not prefixed with apostrophe).
    assert rows[0]["gps_lat"] == "-33.8688"

    out2 = tmp_path / "rows.csv"
    write_rows_csv([{"a": "@SUM(A1)", "b": -5.5}], out2, ["a", "b"])
    rows2 = list(csv.DictReader(out2.open(encoding="utf-8")))
    assert rows2[0]["a"] == "'@SUM(A1)"
    assert rows2[0]["b"] == "-5.5"

    xml_text = tag_tree_to_xml({"Tags": {"bad\x0b\x00tag": {}}})
    root = ET.fromstring(xml_text)
    assert root.find(".//tag[@name='badtag']") is not None


def test_parsers_reject_non_string_falsy_and_invalid_judge_scores():
    tag_res = _parse_response(
        '{"tags": ["cat"], "summary": [], "has_text": true, "text_summary": {}}'
    )
    assert tag_res.summary is None
    assert tag_res.text_summary is None

    assert _parse_judge_response('{"score": "NaN", "reason": "bad"}') is None
    assert _parse_judge_response('{"score": true, "reason": "bool"}') is None
    assert _parse_judge_response("{}") is None
    assert _parse_judge_response('{"tags": ["cat"]}') is None
    ok = _parse_judge_response('{"score": 8, "reason": "great"}')
    assert ok is not None and ok.score == 8


def test_db_like_escaping_colon_dates_and_orphan_pruning(tmp_path):
    p1 = tmp_path / "p1.jpg"
    p2 = tmp_path / "p2.jpg"
    p1.write_bytes(b"111")
    p2.write_bytes(b"222")
    with ProgressDB(db_path=tmp_path / "test.db") as db:
        db.mark_done(
            p1,
            ImageResult(
                file_path=str(p1),
                file_name="p1.jpg",
                tags=["sunset"],
                image_date="2024:03:17 12:00:00",
            ),
        )
        db.mark_done(
            p2,
            ImageResult(
                file_path=str(p2),
                file_name="p2.jpg",
                tags=["100%_real"],
                image_date="2024-03-17 14:00:00",
            ),
        )
        # LIKE wildcards must not match arbitrary tags.
        pct_rows = db.query_images(tag="%")
        assert [r["file_path"] for r in pct_rows] == [str(p2)]
        assert db.query_images(tag="______") == []

        # Colon-formatted EXIF date matches ISO date_prefix filter.
        march_rows = db.query_images(date_prefix="2024-03-17")
        assert len(march_rows) == 2

        # Insights merges 2024:03 and 2024-03 into one month bucket.
        from pyimgtag.db.insights_db import InsightsDB

        ins = InsightsDB(db._conn).compute()
        assert ins["time"]["per_month"] == [{"period": "2024-03", "count": 2}]

        # Deleting a photo from a 2-copy dedup group and 1-photo event prunes empty parents.
        db.replace_unresolved_dedup_groups([("duplicate", [str(p1), str(p2)])], 5)
        db.reconcile_events(
            [
                {
                    "members": [str(p1)],
                    "started_at": "2024-03-17T12:00:00",
                    "ended_at": "2024-03-17T12:00:00",
                    "place": "Lisbon",
                    "trip": None,
                    "fallback_name": "Lisbon",
                }
            ]
        )
        assert db.delete_image(str(p1)) is True
        assert db.list_dedup_groups() == []
        assert db.list_events() == []


def test_insights_reclaimable_matches_dedup_ranked_keeper(tmp_path):
    small = tmp_path / "small_good.jpg"
    big = tmp_path / "big_bad.jpg"
    small.write_bytes(b"a" * 100)
    big.write_bytes(b"b" * 500)
    with ProgressDB(db_path=tmp_path / "test.db") as db:
        db.mark_done(small, ImageResult(file_path=str(small), file_name=small.name, tags=["x"]))
        db.mark_done(big, ImageResult(file_path=str(big), file_name=big.name, tags=["x"]))
        # Score makes the smaller file the keeper -> reclaimable is 500 (not 100!).
        db.save_judge_result(
            JudgeResult(
                file_path=str(small),
                file_name=small.name,
                scores=JudgeScores(score=9, reason="sharp"),
                weighted_score=9,
                core_score=9,
                visible_score=9,
            )
        )
        db.save_judge_result(
            JudgeResult(
                file_path=str(big),
                file_name=big.name,
                scores=JudgeScores(score=4, reason="blurry"),
                weighted_score=4,
                core_score=4,
                visible_score=4,
            )
        )
        from pyimgtag.db.insights_db import InsightsDB

        db.replace_unresolved_dedup_groups([("duplicate", [str(small), str(big)])], 5)
        ins = InsightsDB(db._conn).compute()
        assert ins["housekeeping"]["duplicates_reclaimable_bytes"] == 500


def test_face_assign_clears_ignored_and_whitespace_label_not_trusted(tmp_path):
    with ProgressDB(db_path=tmp_path / "test.db") as db:
        pid = db.create_person()
        fid = db.insert_face("/a.jpg", FaceDetection("/a.jpg", 0, 0, 10, 10, 0.9))
        db.ignore_face(fid)
        db.set_person_id(fid, pid)
        assert db.get_ignored_faces() == []

        db.update_person_label(pid, "   ")
        person = db.get_person(pid)
        assert person is not None
        assert person.label == ""
        assert person.trusted is False


def test_search_db_nan_and_person_only_structured_filter(tmp_path):
    import numpy as np

    p = tmp_path / "indexed_only.jpg"
    p.write_bytes(b"jpg")
    with ProgressDB(db_path=tmp_path / "test.db") as db:
        db.upsert_embedding(p, "clip", np.array([1.0, 0.0], dtype=np.float32))
        assert db.search_similar(np.array([float("nan"), 0.0], dtype=np.float32)) == []
        assert db.search_similar(np.array([0.0, 0.0], dtype=np.float32)) == []

        # Person-only filter works even when processed_images has no row.
        pid = db.create_person("Alice")
        fid = db.insert_face(str(p), FaceDetection(str(p), 0, 0, 10, 10, 0.9))
        db.set_person_id(fid, pid)
        args = argparse.Namespace(
            tag=None,
            scene_category=None,
            cleanup=None,
            city=None,
            country=None,
            year=None,
            month=None,
            min_score=None,
            person="Alice",
        )
        assert _structured_filter(args, db) == {str(p)}


def test_antimeridian_centroid_gps_nan_video_and_misc_guards(tmp_path):
    t = datetime(2026, 6, 1, 12, 0, tzinfo=timezone.utc)
    ev = Event(
        members=[
            PhotoPoint("/1.jpg", t, lat=-16.5, lon=179.9),
            PhotoPoint("/2.jpg", t, lat=-16.5, lon=-179.9),
        ]
    )
    c = ev.centroid
    assert c is not None
    assert abs(c[0] - (-16.5)) < 0.05
    assert abs(abs(c[1]) - 180.0) < 0.05

    # GPS 0/0 NaN rejected; lowercase/null-padded ref handled.
    assert _parse_gps_ifd({1: "N", 2: (float("nan"), 0, 0), 3: "E", 4: (0, 0, 0)}) == (
        None,
        None,
        False,
    )
    lat, lon, ok = _parse_gps_ifd({1: "s\x00", 2: (10, 0, 0), 3: "w", 4: (20, 0, 0)})
    assert ok and lat == -10.0 and lon == -20.0

    # Video safe arg + NaN duration
    assert _safe_media_arg("-clip.mp4") == "./-clip.mp4"
    assert _safe_media_arg("2024:01:01.mp4") == "./2024:01:01.mp4"
    assert sample_positions(float("nan"), 3) == [0.0]

    # Filters, place_names, systemd $, prompt_template, WatchLock, preflight non-dict JSON
    with pytest.raises(ValueError, match="invalid calendar date"):
        parse_day("2024-02-31")
    assert place_matches("Paris", "", "city") is False
    assert "$$2024" in _quote_systemd_arg("/mnt/$2024")
    with pytest.raises(PromptTemplateError, match="invalid format specification"):
        validate_template("Return at most {max_tags:s} tags.\n{fields}")

    lock = WatchLock(tmp_path / "test.lock")
    with lock:
        assert lock.path.exists()
    assert not lock.path.exists()
    assert "~" not in str(lock_path_for_db("~/p.db"))

    resp = MagicMock()
    resp.raise_for_status.return_value = None
    resp.json.return_value = {"models": None}
    with patch("pyimgtag.preflight.requests.get", return_value=resp):
        assert check_ollama()[0] is True
        assert check_ollama_model("gemma4:e4b")[0] is False


def test_webapp_bounds_reject_overflow_and_negative_query_limit(tmp_path):
    pytest.importorskip("fastapi")
    from starlette.testclient import TestClient

    from pyimgtag.webapp.unified_app import create_unified_app

    app = create_unified_app(db_path=tmp_path / "test.db")
    with TestClient(app) as client:
        assert client.get("/query/api/images?limit=-1").status_code == 422
        assert client.get("/query/api/images?limit=99999999999999999999").status_code == 422
        assert client.get("/review/api/images?offset=99999999999999999999").status_code == 422
        assert client.get("/judge/api/scores?offset=99999999999999999999").status_code == 422
        assert client.get("/events/api/events/99999999999999999999").status_code == 404
