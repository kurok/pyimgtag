"""Pass-3 regression tests for pipeline, cloud clients, MCP, Immich, and helpers."""

from __future__ import annotations

import argparse
import json
import logging
import subprocess
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock, patch

import pytest
from PIL import Image

from pyimgtag import applescript_writer, raw_converter, update_check
from pyimgtag.cache import DiskCache
from pyimgtag.cleanup_drift import CAT_PRESENT, _classify, scan_drift
from pyimgtag.cloud_clients import AnthropicClient, OpenAIClient
from pyimgtag.commands.cleanup_drift import cmd_cleanup_drift
from pyimgtag.commands.immich import build_plan
from pyimgtag.concurrent_pipeline import (
    RateLimiter,
    resolve_max_rps,
    run_pipeline,
    set_global_rate_limit,
)
from pyimgtag.db_location import DB_ENV, resolve_db_path
from pyimgtag.geocoder import ReverseGeocoder
from pyimgtag.hierarchy import join_path, keyword_paths, stars_from_score
from pyimgtag.immich import API_KEY_ENV, ImmichClient, ImmichError, match_asset, resolve_api_key
from pyimgtag.models import ImageResult, JudgeResult, JudgeScores
from pyimgtag.ollama_client import JUDGE_IMAGE_UNREADABLE
from pyimgtag.progress_db import ProgressDB
from pyimgtag.run_session import RunSession
from pyimgtag.scanner import scan_directory, scan_photos_library
from pyimgtag.vocabulary import Vocabulary, VocabularyError, load_vocabulary

# ---------------------------------------------------------------------------
# 1. mcp_server.py
# ---------------------------------------------------------------------------


class TestMcpServerPass3:
    def test_unique_target_treats_dangling_symlink_as_occupied(self, tmp_path: Path) -> None:
        from pyimgtag.mcp_server import _unique_target

        dest = tmp_path / "export"
        dest.mkdir()
        dangling = dest / "beach.jpg"
        dangling.symlink_to(tmp_path / "outside_nonexistent.jpg")
        assert not dangling.exists()
        assert dangling.is_symlink()

        chosen = _unique_target(dest, "beach.jpg")
        assert chosen == dest / "beach_1.jpg"

    def test_export_photos_avoids_dangling_symlink_and_checks_export_root(
        self, tmp_path: Path
    ) -> None:
        pytest.importorskip("mcp")
        import anyio
        from mcp import Client

        from pyimgtag import mcp_server

        db_path = tmp_path / "progress.db"
        photo = tmp_path / "beach.jpg"
        Image.new("RGB", (8, 8), "blue").save(photo, format="JPEG")
        with ProgressDB(db_path=db_path) as db:
            db.mark_done(
                photo,
                ImageResult(file_path=str(photo), file_name=photo.name, tags=["sea"]),
            )

        export_root = tmp_path / "exports"
        export_root.mkdir()
        outside_target = tmp_path / "escaped.jpg"
        # Place a dangling symlink at beach.jpg pointing outside export_root.
        (export_root / "beach.jpg").symlink_to(outside_target)

        server = mcp_server.build_server(db_path, enable_writes=True, export_root=str(export_root))

        async def _call_export() -> dict[str, Any]:
            async with Client(server) as client:
                res = await client.call_tool("export_photos", {"paths": [str(photo)]})
                return json.loads(res.content[0].text)

        payload = anyio.run(_call_export)
        assert payload["ok"] is True
        assert not outside_target.exists()
        exported_path = Path(payload["exported"][0]["exported_to"])
        assert exported_path.name == "beach_1.jpg"
        assert exported_path.resolve().is_relative_to(export_root.resolve())

        # Also verify the resolve().is_relative_to(export_root) guard directly if
        # _unique_target ever returned a symlink resolving outside export_root.
        escape_link = export_root / "escape_link.jpg"
        escape_link.symlink_to(outside_target)
        with patch.object(mcp_server, "_unique_target", return_value=escape_link):
            payload2 = anyio.run(_call_export)
        assert payload2["ok"] is False
        assert payload2["errors"][0]["error"] == "destination outside export root"
        assert not outside_target.exists()

    def test_query_photos_and_judge_ranking_clamp_64bit_and_pass_sql_offset(
        self, tmp_path: Path
    ) -> None:
        pytest.importorskip("mcp")
        import anyio
        from mcp import Client

        from pyimgtag import mcp_server

        db_path = tmp_path / "progress.db"
        with ProgressDB(db_path=db_path) as db:
            for idx in range(3):
                p = tmp_path / f"img_{idx}.jpg"
                db.mark_done(
                    p,
                    ImageResult(file_path=str(p), file_name=p.name, tags=["sea"]),
                )
                db.save_judge_result(
                    JudgeResult(
                        file_path=str(p),
                        file_name=p.name,
                        weighted_score=5 + idx,
                        core_score=5 + idx,
                        visible_score=5 + idx,
                        scores=JudgeScores(score=5 + idx, verdict="keep", reason="ok"),
                    )
                )

        server = mcp_server.build_server(db_path)

        async def _call_tool(name: str, args: dict[str, Any]) -> dict[str, Any]:
            async with Client(server) as client:
                res = await client.call_tool(name, args)
                return json.loads(res.content[0].text)

        huge = 10**30
        # Huge positive/negative scores and offsets must not raise SQLite OverflowError.
        q_huge_offset = anyio.run(_call_tool, "query_photos", {"offset": huge, "limit": 5})
        assert q_huge_offset["count"] == 0
        assert q_huge_offset["offset"] == mcp_server._SQLITE_INT_MAX

        q_huge_min = anyio.run(_call_tool, "query_photos", {"min_score": huge})
        assert q_huge_min["count"] == 0

        q_neg_min = anyio.run(
            _call_tool, "query_photos", {"min_score": -huge, "max_score": huge, "offset": -5}
        )
        assert q_neg_min["count"] == 3
        assert q_neg_min["offset"] == 0

        # Verify offset & limit are passed straight through to db.query_images.
        server_db = getattr(server, "_pyimgtag_db")
        with patch.object(server_db, "query_images", wraps=server_db.query_images) as spy:
            paged = anyio.run(_call_tool, "query_photos", {"limit": 1, "offset": 1})
        assert paged["count"] == 1
        assert spy.call_args.kwargs["limit"] == 1
        assert spy.call_args.kwargs["offset"] == 1

        j_huge = anyio.run(
            _call_tool,
            "judge_ranking",
            {"offset": huge, "min_score": -huge, "max_score": huge},
        )
        assert j_huge["count"] == 0
        assert j_huge["total"] == 3


# ---------------------------------------------------------------------------
# 2. raw_converter.py
# ---------------------------------------------------------------------------


class TestRawConverterPass3:
    def test_dash_prefixed_filename_is_resolved_and_guarded_with_double_dash(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.chdir(tmp_path)
        dash_file = Path("-bad_option.cr2")
        dash_file.write_bytes(b"rawdata")
        valid_jpeg = b"\xff\xd8\xff\xe0" + b"\x00" * 32

        proc = MagicMock(returncode=0, stdout=valid_jpeg)
        out_dir = tmp_path / "out"
        with (
            patch("pyimgtag.raw_converter.shutil.which", return_value="/usr/bin/exiftool"),
            patch("pyimgtag.raw_converter.exiftool.run", return_value=proc) as mock_run,
        ):
            thumb = raw_converter.extract_raw_thumbnail(dash_file, output_dir=out_dir)

        called_args = mock_run.call_args.args[0]
        dd_idx = called_args.index("--")
        assert called_args[dd_idx + 1] == str(dash_file.resolve())
        assert thumb.read_bytes() == valid_jpeg

    def test_non_jpeg_thumbnail_bytes_skipped_until_valid_jpeg_or_error(
        self, tmp_path: Path
    ) -> None:
        src = tmp_path / "sample.dng"
        src.write_bytes(b"dng")
        tiff_bytes = b"II*\x00" + b"\x00" * 64
        valid_jpeg = b"\xff\xd8\xff\xdb" + b"\x00" * 64

        responses = [
            MagicMock(returncode=0, stdout=tiff_bytes),
            MagicMock(returncode=0, stdout=valid_jpeg),
        ]
        with (
            patch("pyimgtag.raw_converter.shutil.which", return_value="/usr/bin/exiftool"),
            patch("pyimgtag.raw_converter.exiftool.run", side_effect=responses) as mock_run,
        ):
            out = raw_converter.extract_raw_thumbnail(src, output_dir=tmp_path)
        assert mock_run.call_count == 2
        assert out.read_bytes() == valid_jpeg

        # If all tags return non-JPEG data, raise RuntimeError so rawpy fallback runs.
        with (
            patch("pyimgtag.raw_converter.shutil.which", return_value="/usr/bin/exiftool"),
            patch(
                "pyimgtag.raw_converter.exiftool.run",
                return_value=MagicMock(returncode=0, stdout=tiff_bytes),
            ),
        ):
            with pytest.raises(RuntimeError, match="No embedded JPEG"):
                raw_converter.extract_raw_thumbnail(src, output_dir=tmp_path)


# ---------------------------------------------------------------------------
# 3. cleanup_drift.py + commands/cleanup_drift.py
# ---------------------------------------------------------------------------


class TestCleanupDriftPass3:
    def test_case_insensitive_filename_and_uuid_matching(self, tmp_path: Path) -> None:
        named = tmp_path / "img_0042.heic"
        named.write_bytes(b"x")
        uuid_lower = "a1b2c3d4-e5f6-7890-abcd-ef1234567890"
        uuid_file = tmp_path / f"{uuid_lower}.jpg"
        uuid_file.write_bytes(b"x")

        assert _classify(str(named), {"IMG_0042.HEIC"}) == CAT_PRESENT
        assert _classify(str(uuid_file), {uuid_lower.upper()}) == CAT_PRESENT

        db_path = tmp_path / "drift.db"
        with ProgressDB(db_path=db_path) as db:
            for p in (named, uuid_file):
                db.mark_done(
                    p,
                    ImageResult(file_path=str(p), file_name=p.name, processing_status="ok"),
                )
            report = scan_drift(
                db,
                fetch_membership=lambda: ({"IMG_0042.HEIC", uuid_lower.upper()}, None),
            )
        assert report.present == 2
        assert report.photos_missing == 0

    def test_cmd_cleanup_drift_missing_explicit_db_returns_1(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        missing_db = tmp_path / "no_such_dir" / "progress.db"
        args = argparse.Namespace(
            db=str(missing_db),
            dry_run=True,
            prune=False,
            prune_photos_missing=False,
        )
        rc = cmd_cleanup_drift(args)
        assert rc == 1
        err = capsys.readouterr().err
        assert "Error:" in err
        assert not missing_db.parent.exists()


# ---------------------------------------------------------------------------
# 4. cloud_clients.py
# ---------------------------------------------------------------------------


class TestCloudClientsPass3:
    def test_decompression_bomb_caught_in_tag_and_judge(self, tmp_path: Path) -> None:
        img = tmp_path / "huge.jpg"
        img.write_bytes(b"x")
        client = AnthropicClient(api_key="test-key")
        with patch(
            "pyimgtag.cloud_clients.prepare_image_b64",
            side_effect=Image.DecompressionBombError("Image size exceeds limit"),
        ):
            tag_res = client.tag_image(str(img))
            judge_res = client.judge_image(str(img))

        assert tag_res.error is not None
        assert "Image load failed" in tag_res.error
        assert judge_res is None
        assert client.last_error == JUDGE_IMAGE_UNREADABLE

    def test_non_string_extracted_text_returns_tag_error(self, tmp_path: Path) -> None:
        img = tmp_path / "ok.jpg"
        Image.new("RGB", (8, 8), "red").save(img, format="JPEG")
        client = OpenAIClient(api_key="test-key")

        # Case 1: provider returns list/dict instead of str in message.content
        resp = MagicMock(status_code=200, headers={})
        resp.raise_for_status = MagicMock()
        resp.json.return_value = {"choices": [{"message": {"content": [{"type": "refusal"}]}}]}
        with patch.object(client._session, "post", return_value=resp):
            res1 = client.tag_image(str(img))
        assert res1.error is not None
        assert "response shape unexpected" in res1.error

        # Case 2: direct guard in tag_image if _call returns a non-str
        with patch.object(client, "_call", return_value=12345):
            res2 = client.tag_image(str(img))
        assert res2.error is not None
        assert "response shape unexpected" in res2.error


# ---------------------------------------------------------------------------
# 5. cache.py + geocoder.py
# ---------------------------------------------------------------------------


class TestCacheAndGeocoderPass3:
    def test_disk_cache_rejects_negative_max_size(self, tmp_path: Path) -> None:
        with pytest.raises(ValueError, match="max_size"):
            DiskCache(tmp_path / "cache.json", max_size=-1)

    def test_disk_cache_handles_corrupt_entries_and_evicts_them_first(self, tmp_path: Path) -> None:
        cache_file = tmp_path / "cache.json"
        cache_file.write_text(
            json.dumps(
                {
                    "str_entry": "corrupt",
                    "list_entry": [1, 2, 3],
                    "bool_ts": {"v": {"city": "A"}, "ts": True},
                    "str_ts": {"v": {"city": "B"}, "ts": "yesterday"},
                    "valid": {"v": {"city": "Lisbon"}, "ts": 2_000_000_000.0},
                }
            ),
            encoding="utf-8",
        )
        cache = DiskCache(cache_file, max_size=2, ttl=timedelta(days=36500))
        assert cache.get("str_entry") is None
        assert cache.get("list_entry") is None
        assert cache.get("bool_ts") is None
        assert cache.get("str_ts") is None
        assert cache.get("valid") == {"city": "Lisbon"}

        # Adding a new entry with max_size=2 must evict the 4 corrupt entries first
        # and keep "valid" + "fresh".
        cache.set("fresh", {"city": "Porto"})
        assert set(cache._data) == {"valid", "fresh"}

    def test_geocoder_survives_oserror_on_cache_write(
        self, tmp_path: Path, caplog: pytest.LogCaptureFixture
    ) -> None:
        geo = ReverseGeocoder(cache_dir=tmp_path)
        mock_resp = MagicMock()
        mock_resp.raise_for_status.return_value = None
        mock_resp.json.return_value = {
            "address": {"city": "Lisbon", "country": "Portugal", "country_code": "pt"}
        }
        with (
            patch.object(geo._session, "get", return_value=mock_resp),
            patch("pyimgtag.geocoder.time.sleep"),
            patch.object(geo._cache, "set", side_effect=PermissionError("read-only fs")),
            caplog.at_level(logging.WARNING, logger="pyimgtag.geocoder"),
        ):
            result = geo.resolve(38.72, -9.14)

        assert result.error is None
        assert result.nearest_city == "Lisbon"
        assert any("read-only fs" in rec.getMessage() for rec in caplog.records)
        geo.close()


# ---------------------------------------------------------------------------
# 6. scanner.py
# ---------------------------------------------------------------------------


class TestScannerPass3:
    def test_skips_hidden_and_appledouble_files(self, tmp_path: Path) -> None:
        (tmp_path / "real.jpg").write_bytes(b"x")
        (tmp_path / "._real.jpg").write_bytes(b"x")
        (tmp_path / ".hidden.jpg").write_bytes(b"x")
        (tmp_path / "._raw.cr2").write_bytes(b"x")
        unsupported: list[Path] = []

        found = scan_directory(tmp_path, unsupported=unsupported)
        assert [p.name for p in found] == ["real.jpg"]
        assert unsupported == []

        lib = tmp_path / "Test.photoslibrary"
        orig = lib / "originals" / "0"
        orig.mkdir(parents=True)
        (orig / "photo.heic").write_bytes(b"x")
        (orig / "._photo.heic").write_bytes(b"x")
        assert [p.name for p in scan_photos_library(lib)] == ["photo.heic"]


# ---------------------------------------------------------------------------
# 7. concurrent_pipeline.py
# ---------------------------------------------------------------------------


class TestConcurrentPipelinePass3:
    def test_interrupt_drain_isolates_failed_future_and_flushes_completed(self) -> None:
        # seq 0 raises KeyboardInterrupt in finalize; meanwhile seq 1 fails in
        # prepare and seq 2 succeeds in prepare. Drain must skip seq 1 and still
        # finalize seq 2!
        all_started = threading.Event()
        gate = threading.Event()
        lock = threading.Lock()
        entered = 0

        def prepare(item: int) -> str:
            nonlocal entered
            if item == 0:
                return "r0"
            with lock:
                entered += 1
                if entered == 2:
                    all_started.set()
            gate.wait(timeout=5)
            if item == 1:
                raise RuntimeError("worker 1 crashed during shutdown")
            return f"r{item}"

        finalized: list[tuple[int, str]] = []

        def finalize(seq: int, _item: int, result: str) -> None:
            if seq == 0:
                assert all_started.wait(timeout=5)
                gate.set()
                raise KeyboardInterrupt
            finalized.append((seq, result))

        interrupted = run_pipeline([0, 1, 2], prepare, finalize, jobs=2)
        assert interrupted is True
        assert finalized == [(2, "r2")]

    def test_rate_limiter_and_resolve_max_rps_validation(self) -> None:
        for bad in (float("nan"), float("inf"), float("-inf"), 0, -5, True):
            assert resolve_max_rps(bad) is None

        for bad_rate in (0, -1.0, float("nan"), float("inf"), float("-inf"), True):
            with pytest.raises(ValueError):
                RateLimiter(bad_rate)  # type: ignore[arg-type]

        for bad_burst in (0, -2.0, float("nan"), float("inf"), float("-inf"), True):
            with pytest.raises(ValueError):
                RateLimiter(2.0, burst=bad_burst)  # type: ignore[arg-type]

        limiter = RateLimiter(rate=10.0, burst=3.0)
        assert limiter.acquire(0.0) == 0.0
        for bad_tokens in (-0.1, 3.1, float("nan"), float("inf"), True):
            with pytest.raises(ValueError):
                limiter.acquire(bad_tokens)  # type: ignore[arg-type]

        set_global_rate_limit(float("inf"))
        set_global_rate_limit(None)


# ---------------------------------------------------------------------------
# 8. applescript_writer.py
# ---------------------------------------------------------------------------


class TestApplescriptWriterPass3:
    def test_large_script_uses_stdin_while_small_script_uses_dash_e(self) -> None:
        ok = MagicMock(spec=subprocess.CompletedProcess, returncode=0, stdout="ok\n", stderr="")

        with patch("pyimgtag.applescript_writer.subprocess.run", return_value=ok) as mock_run:
            applescript_writer._run_osascript("return 1", 10)
        assert mock_run.call_args.args[0] == ["/usr/bin/osascript", "-e", "return 1"]
        assert mock_run.call_args.kwargs.get("input") is None

        big_script = 'tell application "Photos"\n' + ("  -- " + "x" * 70_000) + "\nend tell"
        with patch("pyimgtag.applescript_writer.subprocess.run", return_value=ok) as mock_run_big:
            applescript_writer._run_osascript(big_script, 10)
        assert mock_run_big.call_args.args[0] == ["/usr/bin/osascript", "-"]
        assert mock_run_big.call_args.kwargs.get("input") == big_script

    @pytest.mark.parametrize(
        ("err_text", "expected"),
        [
            (
                "AppleScript error (exit 1): Photo not found: "
                "macos_timeout_accessibility.jpg (-2700)",
                "photo_not_in_library",
            ),
            (
                "AppleScript error (exit 1): Ambiguous: multiple Photos items "
                "named macos_timeout.jpg (-2700)",
                "photos_error",
            ),
            (
                "AppleScript error (exit 1): 12:34: execution error: Can't get album (-2700)",
                "photos_unavailable",
            ),
            (
                "execution error: Some custom failure (-2700)",
                "photos_error",
            ),
        ],
    )
    def test_categorise_error_precedence_and_no_false_not_in_library(
        self, err_text: str, expected: str
    ) -> None:
        assert applescript_writer.categorise_error(err_text) == expected


# ---------------------------------------------------------------------------
# 9. immich.py + commands/immich.py
# ---------------------------------------------------------------------------


class TestImmichPass3:
    def test_match_asset_compares_aware_file_created_at_in_utc(self) -> None:
        # 10:00+02:00 is 08:00Z. When localDateTime is absent, fileCreatedAt is UTC.
        taken_local = datetime(2024, 6, 1, 10, 0, 0, tzinfo=timezone(timedelta(hours=2)))
        matching = [
            {
                "id": "asset-utc",
                "originalFileName": "a.jpg",
                "fileCreatedAt": "2024-06-01T08:00:20Z",
            }
        ]
        wrong_tz = [
            {
                "id": "asset-bad",
                "originalFileName": "a.jpg",
                "fileCreatedAt": "2024-06-01T10:00:00Z",
            }
        ]

        assert match_asset("a.jpg", taken_local, matching).asset_id == "asset-utc"
        assert match_asset("a.jpg", taken_local, wrong_tz).asset_id is None

    def test_client_validates_json_container_shapes(self) -> None:
        def _client_returning(payload: Any) -> ImmichClient:
            sess = MagicMock()
            resp = MagicMock(status_code=200, content=b"x", text="x")
            resp.json.return_value = payload
            sess.request.return_value = resp
            return ImmichClient("https://immich.example", "secret", session=sess)

        with pytest.raises(ImmichError):
            _client_returning(["not-a-dict"]).search_by_filename("a.jpg", None)
        with pytest.raises(ImmichError):
            _client_returning({"assets": "bad"}).search_by_filename("a.jpg", None)
        with pytest.raises(ImmichError):
            _client_returning({"assets": {"items": "bad"}}).search_by_filename("a.jpg", None)
        with pytest.raises(ImmichError):
            _client_returning({"assets": {"items": ["bad"]}}).search_by_filename("a.jpg", None)

        with pytest.raises(ImmichError):
            _client_returning({"unexpected": 1}).list_tags()
        with pytest.raises(ImmichError):
            _client_returning(["not-a-dict"]).list_tags()

        with pytest.raises(ImmichError):
            _client_returning({"unexpected": 1}).upsert_tags(["sunset"])
        with pytest.raises(ImmichError):
            _client_returning(["not-a-dict"]).upsert_tags(["sunset"])

    def test_resolve_api_key_strips_whitespace_and_rejects_blank(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv(API_KEY_ENV, "  env-secret \n")
        assert resolve_api_key("  flag-secret  ") == "flag-secret"
        # Blank explicit key falls back to stripped env var.
        assert resolve_api_key("   ") == "env-secret"

        monkeypatch.setenv(API_KEY_ENV, "   \t\n")
        with pytest.raises(ImmichError):
            resolve_api_key("   ")

    def test_build_plan_merges_and_deduplicates_tags_for_same_asset(self) -> None:
        fake_client = MagicMock()
        fake_client.search_by_filename.return_value = [
            {
                "id": "same-asset",
                "originalFileName": "IMG_0001.JPG",
                "localDateTime": "2024-06-01T10:00:00",
            }
        ]
        rows = [
            {
                "file_path": "/dir1/IMG_0001.JPG",
                "file_name": "IMG_0001.JPG",
                "image_date": "2024-06-01T10:00:00",
                "tags": ["sunset", "beach"],
                "judge_score": 9,
            },
            {
                "file_path": "/dir2/IMG_0001.JPG",
                "file_name": "IMG_0001.JPG",
                "image_date": "2024-06-01T10:00:00",
                "tags": ["beach", "ocean"],
                "judge_score": 9,
            },
        ]
        plan = build_plan(rows, fake_client, favorite_threshold=8, tag_prefix="p/")
        assert plan.tags_by_asset["same-asset"] == ["p/sunset", "p/beach", "p/ocean"]
        assert plan.favorites == ["same-asset"]


# ---------------------------------------------------------------------------
# 10. vocabulary.py
# ---------------------------------------------------------------------------


class TestVocabularyPass3:
    def test_non_utf8_file_raises_vocabulary_error(self, tmp_path: Path) -> None:
        bad = tmp_path / "vocab.json"
        bad.write_bytes(b"\xff\xfe\x00\x00invalid-utf8")
        with pytest.raises(VocabularyError, match="cannot read vocabulary file"):
            load_vocabulary(bad)

    def test_unknown_non_string_yaml_keys_raise_vocabulary_error(self, tmp_path: Path) -> None:
        dummy = tmp_path / "top.yaml"
        with patch(
            "pyimgtag.vocabulary._read_document",
            return_value={"tags": ["beach"], 123: "oops", True: "nope"},
        ):
            with pytest.raises(VocabularyError, match="unknown top-level key"):
                load_vocabulary(dummy)

        with patch(
            "pyimgtag.vocabulary._read_document",
            return_value={"tags": [{"beach": {456: "bad"}}]},
        ):
            with pytest.raises(VocabularyError, match="unknown option"):
                load_vocabulary(dummy)

    def test_descendants_cycle_guard_terminates(self) -> None:
        cyclic = Vocabulary(tags=["a", "b", "c"], parents={"a": "c", "b": "a", "c": "b"})
        assert cyclic.descendants("a") == ["a", "b", "c"]


# ---------------------------------------------------------------------------
# 11. hierarchy.py
# ---------------------------------------------------------------------------


class TestHierarchyPass3:
    def test_stars_from_score_rejects_bool_and_non_finite(self) -> None:
        assert stars_from_score(True) is None
        assert stars_from_score(False) is None
        assert stars_from_score(float("nan")) is None
        assert stars_from_score(float("inf")) is None
        assert stars_from_score(float("-inf")) is None
        assert stars_from_score(7) == 4

    def test_keyword_paths_casefold_fallback_and_pipe_sanitization(self) -> None:
        vocab_paths = {"beach": "Nature|Coast|beach"}
        paths = keyword_paths(
            ["  Beach  ", "rock|roll", "|"],
            people=["Alice|Bob", " | "],
            event="Summer | 2026",
            vocabulary_paths=vocab_paths,
        )
        assert "Tags|Nature|Coast|beach" in paths
        assert "Tags|rock roll" in paths
        assert "People|Alice Bob" in paths
        assert "Events|Summer 2026" in paths
        assert "Tags" not in paths
        assert "People" not in paths

        assert join_path("Places", "A|B", "C") == "Places|A B|C"
        assert join_path("|", " | ") is None


# ---------------------------------------------------------------------------
# 12. update_check.py
# ---------------------------------------------------------------------------


class TestUpdateCheckPass3:
    @pytest.mark.parametrize("payload", [[], "ok", 42, None, {"info": "not-a-dict"}, {"info": []}])
    def test_fetch_latest_pypi_handles_non_dict_payload_and_info(self, payload: Any) -> None:
        resp = MagicMock()
        resp.raise_for_status.return_value = None
        resp.json.return_value = payload
        with patch("requests.get", return_value=resp):
            assert update_check._fetch_latest_pypi() is None


# ---------------------------------------------------------------------------
# 13. run_session.py
# ---------------------------------------------------------------------------


class TestRunSessionPass3:
    def test_request_pause_and_resume_ignored_after_request_stop(self) -> None:
        session = RunSession(command="run")
        session.mark_running()
        session.request_stop()

        session.request_pause()
        assert session.snapshot()["state"] == "running"
        assert session._resume_event.is_set()
        with pytest.raises(KeyboardInterrupt):
            session.wait_if_paused(timeout=0.05)

        # Also test stopping while paused, then resume() must not flip back to running.
        paused_session = RunSession(command="run")
        paused_session.mark_running()
        paused_session.request_pause()
        paused_session.request_stop()
        paused_session.resume()
        assert paused_session.snapshot()["state"] == "pausing"
        with pytest.raises(KeyboardInterrupt):
            paused_session.wait_if_paused(timeout=0.05)


# ---------------------------------------------------------------------------
# 14. db_location.py
# ---------------------------------------------------------------------------


class TestDbLocationPass3:
    def test_resolve_db_path_strips_env_var(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv(DB_ENV, "  /tmp/my_photos.db \n")
        assert resolve_db_path(None) == "/tmp/my_photos.db"

        monkeypatch.setenv(DB_ENV, "   \t\n")
        assert resolve_db_path(None) is None

        # Explicit CLI value still takes precedence untouched.
        assert resolve_db_path("/explicit.db") == "/explicit.db"
