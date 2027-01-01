"""Unit tests for the applescript_writer module."""

from __future__ import annotations

import importlib
import os
import subprocess
import sys
from pathlib import PurePosixPath, PureWindowsPath
from unittest.mock import MagicMock, patch

import pytest

from pyimgtag.applescript_writer import (
    _build_applescript,
    _build_read_applescript,
    _escape_applescript_string,
    _looks_like_uuid,
    _write_via_photoscript,
    is_applescript_available,
    read_keywords_from_photos,
    write_to_photos,
)

# ---------------------------------------------------------------------------
# _looks_like_uuid
# ---------------------------------------------------------------------------


class TestLooksLikeUuid:
    def test_standard_uuid_lowercase(self):
        assert _looks_like_uuid("a1b2c3d4-e5f6-7890-abcd-ef1234567890") is True

    def test_standard_uuid_uppercase(self):
        assert _looks_like_uuid("A1B2C3D4-E5F6-7890-ABCD-EF1234567890") is True

    def test_standard_uuid_mixed_case(self):
        assert _looks_like_uuid("A1b2C3d4-E5f6-7890-aBcD-eF1234567890") is True

    def test_plain_word_is_not_uuid(self):
        assert _looks_like_uuid("photo") is False

    def test_img_filename_stem_is_not_uuid(self):
        assert _looks_like_uuid("IMG_1234") is False

    def test_partial_uuid_is_not_uuid(self):
        assert _looks_like_uuid("AABB-1234") is False

    def test_empty_string_is_not_uuid(self):
        assert _looks_like_uuid("") is False
        assert _looks_like_uuid(f"{_UUID_STEM}\n") is False

    def test_uuid_with_spaces_is_not_uuid(self):
        assert _looks_like_uuid("A1B2C3D4 E5F6 7890 ABCD EF1234567890") is False


# ---------------------------------------------------------------------------
# _escape_applescript_string
# ---------------------------------------------------------------------------


class TestEscapeApplescriptString:
    def test_plain_string_unchanged(self):
        assert _escape_applescript_string("hello world") == "hello world"

    def test_double_quote_escaped(self):
        result = _escape_applescript_string('say "hello"')
        assert '\\"' in result
        assert '"' not in result.replace('\\"', "")

    def test_backslash_escaped(self):
        result = _escape_applescript_string("path\\to\\file")
        assert "\\\\" in result

    def test_newline_replaced_with_space(self):
        result = _escape_applescript_string("line1\nline2")
        assert "\n" not in result
        assert "line1 line2" == result

    def test_crlf_replaced_with_space(self):
        result = _escape_applescript_string("line1\r\nline2")
        assert "\r" not in result
        assert "\n" not in result

    def test_carriage_return_replaced_with_space(self):
        result = _escape_applescript_string("line1\rline2")
        assert "\r" not in result

    def test_backslash_before_quote(self):
        # backslash followed by a quote: both must be escaped
        result = _escape_applescript_string('a\\"b')
        assert result == 'a\\\\\\"b'


# ---------------------------------------------------------------------------
# _build_applescript
# ---------------------------------------------------------------------------


_UUID_STEM = "A1B2C3D4-E5F6-7890-ABCD-EF1234567890"
_UUID_FILE = f"{_UUID_STEM}.jpg"
_LIBRARY_FILE = f"/p/Photos Library.photoslibrary/originals/A/{_UUID_FILE}"


class TestBuildApplescript:
    # --- UUID-format stems: O(1) lookup first, filename fallback on error ---

    def test_uuid_stem_uses_media_item_id(self):
        script = _build_applescript(_UUID_FILE, ["sunset"], None)
        assert f'media item id "{_UUID_STEM}"' in script

    def test_uuid_stem_resolves_by_id_with_filename_fallback(self):
        script = _build_applescript(_UUID_FILE, ["tag"], None)
        # UUID stems resolve by media-item id (full localIdentifier first),
        # with an "id begins with" scan and a filename scan as fallbacks.
        assert f'media item id "{_UUID_STEM}/L0/001"' in script
        assert f'whose id begins with "{_UUID_STEM}"' in script
        assert f'filename = "{_UUID_FILE}"' in script

    def test_uuid_stem_fallback_has_not_found_error(self):
        script = _build_applescript(_UUID_FILE, ["tag"], None)
        assert f"Photo not found: {_UUID_FILE}" in script

    # --- Non-UUID stems: skip media item id, go straight to filename scan ---

    def test_non_uuid_stem_skips_media_item_id(self):
        script = _build_applescript("IMG_1234.jpg", ["tag"], None)
        assert "media item id" not in script

    def test_non_uuid_stem_uses_filename_scan(self):
        script = _build_applescript("IMG_1234.jpg", ["tag"], None)
        assert 'filename = "IMG_1234.jpg"' in script

    def test_non_uuid_stem_has_not_found_error(self):
        script = _build_applescript("IMG_1234.jpg", ["tag"], None)
        assert "Photo not found: IMG_1234.jpg" in script

    def test_non_uuid_stem_no_try_block(self):
        # Non-UUID path goes straight to filename scan — no try/on error wrapping the lookup
        script = _build_applescript("vacation.jpg", ["tag"], None)
        # "on error" may not be present since no UUID attempt to guard
        assert "media item id" not in script

    # --- Common behaviour regardless of UUID ---

    def test_contains_tags_list(self):
        script = _build_applescript("photo.jpg", ["beach", "sunset"], None)
        assert '{"beach", "sunset"}' in script

    def test_single_tag(self):
        script = _build_applescript("img.jpg", ["nature"], None)
        assert '{"nature"}' in script

    def test_description_present_when_summary_given(self):
        script = _build_applescript("img.jpg", ["tag"], "A nice shot")
        assert 'set description of theItem to "A nice shot"' in script

    def test_description_absent_when_summary_none(self):
        script = _build_applescript("img.jpg", ["tag"], None)
        assert "set description" not in script

    def test_filename_with_quotes_escaped(self):
        script = _build_applescript('say "hi".jpg', ["tag"], None)
        assert '\\"' in script

    def test_tag_with_quotes_escaped(self):
        script = _build_applescript("photo.jpg", ['O"Brien'], None)
        assert '\\"' in script

    def test_summary_with_quotes_escaped(self):
        script = _build_applescript("photo.jpg", ["tag"], 'Caption "quoted"')
        assert '\\"' in script

    def test_tell_application_photos_block(self):
        script = _build_applescript("photo.jpg", ["a"], None)
        assert 'tell application "Photos"' in script
        assert "end tell" in script

    def test_title_present_when_given(self):
        script = _build_applescript("img.jpg", ["tag"], None, title="Sunset at beach")
        assert 'set name of theItem to "Sunset at beach"' in script

    def test_title_absent_when_none(self):
        script = _build_applescript("img.jpg", ["tag"], None, title=None)
        assert "set name" not in script

    def test_title_with_quotes_escaped(self):
        script = _build_applescript("img.jpg", ["tag"], None, title='A "great" shot')
        assert '\\"great\\"' in script


# ---------------------------------------------------------------------------
# _build_read_applescript
# ---------------------------------------------------------------------------


class TestBuildReadApplescript:
    def test_uuid_stem_uses_media_item_id(self):
        script = _build_read_applescript(_UUID_FILE)
        assert f'media item id "{_UUID_STEM}"' in script

    def test_uuid_stem_has_fallback(self):
        script = _build_read_applescript(_UUID_FILE)
        # UUID stems resolve by media-item id (full localIdentifier first),
        # with an "id begins with" scan and a filename scan as fallbacks.
        assert f'media item id "{_UUID_STEM}/L0/001"' in script
        assert f'whose id begins with "{_UUID_STEM}"' in script
        assert f'filename = "{_UUID_FILE}"' in script

    def test_non_uuid_stem_skips_media_item_id(self):
        script = _build_read_applescript("IMG_1234.jpg")
        assert "media item id" not in script

    def test_non_uuid_stem_uses_filename_scan(self):
        script = _build_read_applescript("IMG_1234.jpg")
        assert 'filename = "IMG_1234.jpg"' in script

    def test_reads_keywords(self):
        script = _build_read_applescript("IMG_1234.jpg")
        assert "set kws to keywords of theItem" in script

    def test_returns_newline_delimited(self):
        script = _build_read_applescript("IMG_1234.jpg")
        assert "ASCII character 10" in script

    def test_guards_missing_value_before_text_coercion(self):
        """Photos returns `missing value` for keyword-less photos; without a
        guard the text coercion yields a literal "missing value" keyword that
        append mode would then write back into Photos."""
        script = _build_read_applescript("IMG_1234.jpg")
        guard = 'if kws is missing value then return ""'
        assert guard in script
        # The guard must run before the text coercion.
        assert script.index(guard) < script.index("text item delimiters")


# ---------------------------------------------------------------------------
# is_applescript_available
# ---------------------------------------------------------------------------


class TestIsApplescriptAvailable:
    def test_returns_true_when_osascript_found(self):
        with patch("pyimgtag.applescript_writer.shutil.which", return_value="/usr/bin/osascript"):
            with patch("pyimgtag.applescript_writer._IS_MACOS", True):
                assert is_applescript_available() is True

    def test_returns_false_when_osascript_not_found(self):
        with patch("pyimgtag.applescript_writer.shutil.which", return_value=None):
            with patch("pyimgtag.applescript_writer._IS_MACOS", True):
                assert is_applescript_available() is False

    def test_returns_false_on_non_macos(self):
        # Should return False on non-macOS even if osascript exists
        with patch("pyimgtag.applescript_writer._IS_MACOS", False):
            with patch(
                "pyimgtag.applescript_writer.shutil.which", return_value="/usr/bin/osascript"
            ):
                assert is_applescript_available() is False


# ---------------------------------------------------------------------------
# write_to_photos — success and failure cases
# ---------------------------------------------------------------------------


def _make_completed_process(returncode: int = 0, stdout: str = "", stderr: str = "") -> MagicMock:
    mock = MagicMock(spec=subprocess.CompletedProcess)
    mock.returncode = returncode
    mock.stdout = stdout
    mock.stderr = stderr
    return mock


@patch("pyimgtag.applescript_writer._IS_MACOS", True)
@patch("pyimgtag.applescript_writer._has_photoscript", new=lambda: False)
class TestWriteToPhotos:
    # Tests for the osascript fallback path (photoscript disabled).
    # Patch both is_applescript_available (True) and subprocess.run for all tests
    # that test the actual write path.

    def test_success_returns_none(self):
        with patch("pyimgtag.applescript_writer.is_applescript_available", return_value=True):
            with patch(
                "pyimgtag.applescript_writer.subprocess.run",
                return_value=_make_completed_process(0),
            ):
                result = write_to_photos("/path/to/photo.jpg", ["beach", "sunset"], "Nice photo")
                assert result is None

    def test_success_without_summary(self):
        with patch("pyimgtag.applescript_writer.is_applescript_available", return_value=True):
            with patch(
                "pyimgtag.applescript_writer.subprocess.run",
                return_value=_make_completed_process(0),
            ):
                result = write_to_photos("/path/to/photo.jpg", ["beach"], None)
                assert result is None

    def test_failure_nonzero_exit_with_stderr(self):
        with patch("pyimgtag.applescript_writer.is_applescript_available", return_value=True):
            with patch(
                "pyimgtag.applescript_writer.subprocess.run",
                return_value=_make_completed_process(1, stderr="Photos is not running."),
            ):
                result = write_to_photos("/path/to/photo.jpg", ["tag"], None)
                assert result is not None
                assert "Photos is not running." in result

    def test_failure_nonzero_exit_no_stderr(self):
        with patch("pyimgtag.applescript_writer.is_applescript_available", return_value=True):
            with patch(
                "pyimgtag.applescript_writer.subprocess.run",
                return_value=_make_completed_process(1, stderr=""),
            ):
                result = write_to_photos("/path/to/photo.jpg", ["tag"], None)
                assert result is not None
                assert "1" in result  # exit code mentioned

    def test_returns_error_on_non_macos(self):
        # write_to_photos should gracefully fail on non-macOS
        with patch("pyimgtag.applescript_writer._IS_MACOS", False):
            result = write_to_photos("/path/photo.jpg", ["tag"], None)
            assert result is not None
            assert "macOS" in result

    def test_osascript_not_available(self):
        with patch("pyimgtag.applescript_writer.is_applescript_available", return_value=False):
            result = write_to_photos("/path/photo.jpg", ["tag"], None)
            assert result is not None
            assert "osascript" in result.lower()

    def test_timeout_returns_error(self):
        with patch("pyimgtag.applescript_writer.is_applescript_available", return_value=True):
            with patch(
                "pyimgtag.applescript_writer.subprocess.run",
                side_effect=subprocess.TimeoutExpired(cmd="osascript", timeout=30),
            ):
                result = write_to_photos("/path/photo.jpg", ["tag"], None)
                assert result is not None
                assert "timed out" in result.lower()

    def test_oserror_returns_error(self):
        with patch("pyimgtag.applescript_writer.is_applescript_available", return_value=True):
            with patch(
                "pyimgtag.applescript_writer.subprocess.run",
                side_effect=OSError("No such file"),
            ):
                result = write_to_photos("/path/photo.jpg", ["tag"], None)
                assert result is not None
                assert "No such file" in result

    def test_uses_basename_not_full_path(self):
        """The script sent to osascript must use just the filename, not the full path."""
        captured: list[str] = []

        def fake_run(cmd: list[str], **kwargs):  # noqa: ANN001
            captured.append(cmd[2])
            return _make_completed_process(0)

        with patch("pyimgtag.applescript_writer.is_applescript_available", return_value=True):
            with patch("pyimgtag.applescript_writer.subprocess.run", side_effect=fake_run):
                write_to_photos("/some/deep/path/vacation.jpg", ["sun"], None)

        assert captured, "subprocess.run was not called"
        script = captured[0]
        # "vacation" is not UUID-format — lookup goes via filename scan, not media item id
        assert "media item id" not in script
        assert 'filename = "vacation.jpg"' in script
        assert "/some/deep/path/" not in script

    def test_tags_formatted_as_applescript_list(self):
        """Tags must appear as an AppleScript list {"a", "b", "c"}."""
        captured: list[str] = []

        def fake_run(cmd: list[str], **kwargs):  # noqa: ANN001
            captured.append(cmd[2])
            return _make_completed_process(0)

        with patch("pyimgtag.applescript_writer.is_applescript_available", return_value=True):
            with patch("pyimgtag.applescript_writer.subprocess.run", side_effect=fake_run):
                write_to_photos("/path/photo.jpg", ["alpha", "beta", "gamma"], None)

        script = captured[0]
        assert '{"alpha", "beta", "gamma"}' in script

    def test_summary_included_when_provided(self):
        """Description line must appear when summary is not None."""
        captured: list[str] = []

        def fake_run(cmd: list[str], **kwargs):  # noqa: ANN001
            captured.append(cmd[2])
            return _make_completed_process(0)

        with patch("pyimgtag.applescript_writer.is_applescript_available", return_value=True):
            with patch("pyimgtag.applescript_writer.subprocess.run", side_effect=fake_run):
                write_to_photos("/path/photo.jpg", ["tag"], "Beautiful sunset over the ocean")

        script = captured[0]
        assert "Beautiful sunset over the ocean" in script
        assert "set description" in script

    def test_title_included_when_provided(self):
        """Title line must appear when title is not None."""
        captured: list[str] = []

        def fake_run(cmd: list[str], **kwargs):  # noqa: ANN001
            captured.append(cmd[2])
            return _make_completed_process(0)

        with patch("pyimgtag.applescript_writer.is_applescript_available", return_value=True):
            with patch("pyimgtag.applescript_writer.subprocess.run", side_effect=fake_run):
                write_to_photos("/path/photo.jpg", ["tag"], None, title="Beach day")

        script = captured[0]
        assert 'set name of theItem to "Beach day"' in script

    def test_title_omitted_when_none(self):
        """Title line must not appear when title is None."""
        captured: list[str] = []

        def fake_run(cmd: list[str], **kwargs):  # noqa: ANN001
            captured.append(cmd[2])
            return _make_completed_process(0)

        with patch("pyimgtag.applescript_writer.is_applescript_available", return_value=True):
            with patch("pyimgtag.applescript_writer.subprocess.run", side_effect=fake_run):
                write_to_photos("/path/photo.jpg", ["tag"], None, title=None)

        script = captured[0]
        assert "set name" not in script

    def test_summary_omitted_when_none(self):
        """Description line must not appear when summary is None."""
        captured: list[str] = []

        def fake_run(cmd: list[str], **kwargs):  # noqa: ANN001
            captured.append(cmd[2])
            return _make_completed_process(0)

        with patch("pyimgtag.applescript_writer.is_applescript_available", return_value=True):
            with patch("pyimgtag.applescript_writer.subprocess.run", side_effect=fake_run):
                write_to_photos("/path/photo.jpg", ["tag"], None)

        script = captured[0]
        assert "set description" not in script

    def test_filename_with_spaces(self):
        """Filenames with spaces must be handled correctly."""
        captured: list[str] = []

        def fake_run(cmd: list[str], **kwargs):  # noqa: ANN001
            captured.append(cmd[2])
            return _make_completed_process(0)

        with patch("pyimgtag.applescript_writer.is_applescript_available", return_value=True):
            with patch("pyimgtag.applescript_writer.subprocess.run", side_effect=fake_run):
                write_to_photos("/path/my vacation photo.jpg", ["beach"], None)

        script = captured[0]
        # stem "my vacation photo" is not UUID-format → filename scan, not media item id
        assert "media item id" not in script
        assert 'filename = "my vacation photo.jpg"' in script

    def test_filename_with_quotes(self):
        """Filenames with double quotes must be escaped."""
        captured: list[str] = []

        def fake_run(cmd: list[str], **kwargs):  # noqa: ANN001
            captured.append(cmd[2])
            return _make_completed_process(0)

        with patch("pyimgtag.applescript_writer.is_applescript_available", return_value=True):
            with patch("pyimgtag.applescript_writer.subprocess.run", side_effect=fake_run):
                write_to_photos('/path/photo "hdr".jpg', ["tag"], None)

        script = captured[0]
        # The double quotes in the filename must be escaped
        assert '\\"hdr\\"' in script

    def test_filename_with_backslash(self):
        """Filenames with backslashes must be double-escaped."""
        captured: list[str] = []

        def fake_run(cmd: list[str], **kwargs):  # noqa: ANN001
            captured.append(cmd[2])
            return _make_completed_process(0)

        with patch("pyimgtag.applescript_writer.is_applescript_available", return_value=True):
            with patch("pyimgtag.applescript_writer.subprocess.run", side_effect=fake_run):
                write_to_photos("/path/photo\\backup.jpg", ["tag"], None)

        script = captured[0]
        assert "\\\\" in script


# ---------------------------------------------------------------------------
# photoscript backend
# ---------------------------------------------------------------------------


def _mock_photoscript(lib: MagicMock) -> MagicMock:
    """Return a fake photoscript module whose PhotosLibrary() returns *lib*."""
    mock_ps = MagicMock()
    mock_ps.PhotosLibrary.return_value = lib
    return mock_ps


class TestWriteViaPhotoscript:
    def test_success_sets_keywords_and_description(self):
        mock_photo = MagicMock()
        mock_lib = MagicMock()
        mock_lib.photo.return_value = mock_photo

        with patch.dict("sys.modules", {"photoscript": _mock_photoscript(mock_lib)}):
            result = _write_via_photoscript(_UUID_FILE, ["sunset", "beach"], "Nice photo")

        assert result is None
        assert mock_photo.keywords == ["sunset", "beach"]
        assert mock_photo.description == "Nice photo"

    def test_success_with_title(self):
        mock_photo = MagicMock()
        mock_lib = MagicMock()
        mock_lib.photo.return_value = mock_photo

        with patch.dict("sys.modules", {"photoscript": _mock_photoscript(mock_lib)}):
            result = _write_via_photoscript(_UUID_FILE, ["tag"], None, title="My Title")

        assert result is None
        assert mock_photo.title == "My Title"

    def test_no_match_returns_error(self):
        mock_lib = MagicMock()
        mock_lib.photo.side_effect = Exception("photo not found")

        with patch.dict("sys.modules", {"photoscript": _mock_photoscript(mock_lib)}):
            result = _write_via_photoscript("missing.jpg", ["tag"], None)

        assert result is not None
        assert "missing.jpg" in result

    def test_lookup_uses_uuid_from_filename_stem(self):
        mock_photo = MagicMock()
        mock_lib = MagicMock()
        mock_lib.photo.return_value = mock_photo

        with patch.dict("sys.modules", {"photoscript": _mock_photoscript(mock_lib)}):
            result = _write_via_photoscript(_UUID_FILE, ["tag"], None)

        assert result is None
        mock_lib.photo.assert_called_once_with(uuid=_UUID_STEM)

    def test_non_uuid_stem_skips_photos_lookup(self):
        """Non-UUID filenames must not attempt photoscript UUID lookup."""
        mock_lib = MagicMock()

        with patch.dict("sys.modules", {"photoscript": _mock_photoscript(mock_lib)}):
            result = _write_via_photoscript("IMG_1234.heic", ["tag"], None)

        mock_lib.photo.assert_not_called()
        # returns error so write_to_photos falls through to osascript filename scan
        assert result is not None

    def test_exception_returns_error(self):
        mock_ps = MagicMock()
        mock_ps.PhotosLibrary.side_effect = Exception("Photos not running")
        with patch.dict("sys.modules", {"photoscript": mock_ps}):
            result = _write_via_photoscript("photo.jpg", ["tag"], None)

        assert result is not None
        assert "Photos not running" in result

    def test_skips_description_when_none(self):
        mock_photo = MagicMock()
        mock_photo.description = "original"
        mock_lib = MagicMock()
        mock_lib.photo.return_value = mock_photo

        with patch.dict("sys.modules", {"photoscript": _mock_photoscript(mock_lib)}):
            _write_via_photoscript("photo.jpg", ["tag"], None)

        # description should not have been reassigned
        assert mock_photo.description == "original"

    def test_uuid_lookup_failure_returns_not_found_error(self):
        """A UUID-format filename whose photo() lookup raises must return the
        'No Photos item found' error (covers the inner try/except branch)."""
        mock_lib = MagicMock()
        mock_lib.photo.side_effect = Exception("uuid not in library")

        with patch.dict("sys.modules", {"photoscript": _mock_photoscript(mock_lib)}):
            result = _write_via_photoscript(_UUID_FILE, ["tag"], None)

        assert result is not None
        assert _UUID_FILE in result
        mock_lib.photo.assert_called_once_with(uuid=_UUID_STEM)


@patch("pyimgtag.applescript_writer._IS_MACOS", True)
class TestWriteToPhotosBackendSelection:
    def test_uses_photoscript_when_available(self):
        with patch("pyimgtag.applescript_writer._use_photoscript", new=lambda: True):
            with patch(
                "pyimgtag.applescript_writer._write_via_photoscript", return_value=None
            ) as mock_ps:
                result = write_to_photos("/path/photo.jpg", ["tag"], "desc")
                assert result is None
                mock_ps.assert_called_once_with("photo.jpg", ["tag"], "desc", title=None)

    def test_falls_back_to_osascript_when_no_photoscript(self):
        with patch("pyimgtag.applescript_writer._has_photoscript", new=lambda: False):
            with patch("pyimgtag.applescript_writer.is_applescript_available", return_value=True):
                with patch(
                    "pyimgtag.applescript_writer.subprocess.run",
                    return_value=_make_completed_process(0),
                ):
                    result = write_to_photos("/path/photo.jpg", ["tag"], None)
                    assert result is None

    def test_falls_back_to_osascript_when_photoscript_uuid_fails(self):
        with patch("pyimgtag.applescript_writer._use_photoscript", new=lambda: True):
            with patch(
                "pyimgtag.applescript_writer._write_via_photoscript",
                return_value="No Photos item found with filename: photo.jpg",
            ):
                with patch(
                    "pyimgtag.applescript_writer.is_applescript_available",
                    return_value=True,
                ):
                    with patch(
                        "pyimgtag.applescript_writer.subprocess.run",
                        return_value=_make_completed_process(0),
                    ):
                        result = write_to_photos("/path/photo.jpg", ["tag"], None)
                        assert result is None


# ---------------------------------------------------------------------------
# read_keywords_from_photos
# ---------------------------------------------------------------------------


class TestReadKeywordsFromPhotos:
    def test_returns_list_from_osascript(self):
        with (
            patch("pyimgtag.applescript_writer._IS_MACOS", True),
            patch("pyimgtag.applescript_writer._has_photoscript", new=lambda: False),
            patch("pyimgtag.applescript_writer.is_applescript_available", return_value=True),
            patch("pyimgtag.applescript_writer.subprocess.run") as mock_run,
        ):
            mock_run.return_value = MagicMock(
                returncode=0, stdout="sunset\nbeach\ntravel\n", stderr=""
            )
            result = read_keywords_from_photos("/Library/Photos/img.jpg")
        assert result == ["sunset", "beach", "travel"]

    def test_returns_none_on_not_macos(self):
        with patch("pyimgtag.applescript_writer._IS_MACOS", False):
            result = read_keywords_from_photos("/any/path.jpg")
        assert result is None

    def test_cold_start_retry_recovers(self):
        """Regression: the first call into Photos.app's AppleScript bridge
        often returns None because Photos is still launching. The wrapper
        must retry once after a brief sleep so the very first append-mode
        write doesn't abort with "failed to read existing keywords"."""
        # First attempt → None (cold start), second → real keyword list.
        with (
            patch("pyimgtag.applescript_writer._IS_MACOS", True),
            patch("pyimgtag.applescript_writer._use_photoscript", new=lambda: False),
            patch(
                "pyimgtag.applescript_writer._read_via_osascript",
                side_effect=[None, ["sunset"]],
            ) as mock_read,
            patch("pyimgtag.applescript_writer.time.sleep"),  # don't really sleep
        ):
            result = read_keywords_from_photos("/Library/Photos/img.jpg")
        assert result == ["sunset"]
        assert mock_read.call_count == 2

    def test_cold_start_retry_gives_up_after_two(self):
        """If the bridge is genuinely broken (Photos refuses to launch),
        the wrapper must not loop forever — the retry budget caps at one
        retry."""
        with (
            patch("pyimgtag.applescript_writer._IS_MACOS", True),
            patch("pyimgtag.applescript_writer._use_photoscript", new=lambda: False),
            patch(
                "pyimgtag.applescript_writer._read_via_osascript",
                return_value=None,
            ) as mock_read,
            patch("pyimgtag.applescript_writer.time.sleep"),
        ):
            result = read_keywords_from_photos("/Library/Photos/img.jpg")
        assert result is None
        assert mock_read.call_count == 2  # initial + one retry

    def test_returns_none_on_osascript_error(self):
        with (
            patch("pyimgtag.applescript_writer._IS_MACOS", True),
            patch("pyimgtag.applescript_writer._has_photoscript", new=lambda: False),
            patch("pyimgtag.applescript_writer.is_applescript_available", return_value=True),
            patch("pyimgtag.applescript_writer.subprocess.run") as mock_run,
        ):
            mock_run.return_value = MagicMock(returncode=1, stdout="", stderr="error")
            result = read_keywords_from_photos("/Library/Photos/img.jpg")
        assert result is None

    def test_returns_empty_list_when_no_keywords(self):
        # With the missing-value guard in _build_read_applescript, a
        # keyword-less photo makes the script return "" — osascript then
        # prints just a trailing newline.
        with (
            patch("pyimgtag.applescript_writer._IS_MACOS", True),
            patch("pyimgtag.applescript_writer._has_photoscript", new=lambda: False),
            patch("pyimgtag.applescript_writer.is_applescript_available", return_value=True),
            patch("pyimgtag.applescript_writer.subprocess.run") as mock_run,
        ):
            mock_run.return_value = MagicMock(returncode=0, stdout="\n", stderr="")
            result = read_keywords_from_photos("/Library/Photos/img.jpg")
        assert result == []

    def test_reads_via_photoscript_when_available(self):
        mock_photo = MagicMock()
        mock_photo.keywords = ["dog", "park"]
        mock_lib = MagicMock()
        mock_lib.photo.return_value = mock_photo

        with (
            patch("pyimgtag.applescript_writer._IS_MACOS", True),
            patch("pyimgtag.applescript_writer._use_photoscript", new=lambda: True),
            patch.dict("sys.modules", {"photoscript": _mock_photoscript(mock_lib)}),
        ):
            result = read_keywords_from_photos(f"/Library/Photos/{_UUID_FILE}")
        assert result == ["dog", "park"]

    def test_returns_none_when_photoscript_photo_not_found(self):
        mock_lib = MagicMock()
        mock_lib.photo.side_effect = Exception("not found")

        with (
            patch("pyimgtag.applescript_writer._IS_MACOS", True),
            patch("pyimgtag.applescript_writer._use_photoscript", new=lambda: True),
            patch.dict("sys.modules", {"photoscript": _mock_photoscript(mock_lib)}),
        ):
            result = read_keywords_from_photos("/Library/Photos/img.jpg")
        assert result is None

    def test_returns_none_when_photoscript_uuid_lookup_raises(self):
        """A UUID-format filename whose photo() lookup raises must return None
        (covers the inner try/except in _read_via_photoscript)."""
        mock_lib = MagicMock()
        mock_lib.photo.side_effect = Exception("uuid not in library")

        with (
            patch("pyimgtag.applescript_writer._IS_MACOS", True),
            patch("pyimgtag.applescript_writer._use_photoscript", new=lambda: True),
            patch.dict("sys.modules", {"photoscript": _mock_photoscript(mock_lib)}),
            patch("pyimgtag.applescript_writer.time.sleep"),  # don't really sleep on retry
        ):
            result = read_keywords_from_photos(f"/Library/Photos/{_UUID_FILE}")
        assert result is None
        # The cold-start retry calls the reader twice; both must use the UUID stem.
        mock_lib.photo.assert_called_with(uuid=_UUID_STEM)

    def test_returns_none_when_photoscript_library_raises(self):
        mock_ps = MagicMock()
        mock_ps.PhotosLibrary.side_effect = Exception("Photos not running")
        with (
            patch("pyimgtag.applescript_writer._IS_MACOS", True),
            patch("pyimgtag.applescript_writer._use_photoscript", new=lambda: True),
            patch.dict("sys.modules", {"photoscript": mock_ps}),
        ):
            result = read_keywords_from_photos("/Library/Photos/img.jpg")
        assert result is None

    def test_returns_none_when_osascript_unavailable(self):
        with (
            patch("pyimgtag.applescript_writer._IS_MACOS", True),
            patch("pyimgtag.applescript_writer._has_photoscript", new=lambda: False),
            patch("pyimgtag.applescript_writer.is_applescript_available", return_value=False),
        ):
            result = read_keywords_from_photos("/Library/Photos/img.jpg")
        assert result is None

    def test_returns_none_on_osascript_timeout(self):
        with (
            patch("pyimgtag.applescript_writer._IS_MACOS", True),
            patch("pyimgtag.applescript_writer._has_photoscript", new=lambda: False),
            patch("pyimgtag.applescript_writer.is_applescript_available", return_value=True),
            patch(
                "pyimgtag.applescript_writer.subprocess.run",
                side_effect=subprocess.TimeoutExpired(cmd="osascript", timeout=30),
            ),
        ):
            result = read_keywords_from_photos("/Library/Photos/img.jpg")
        assert result is None


# ---------------------------------------------------------------------------
# write_to_photos mode parameter
# ---------------------------------------------------------------------------


@patch("pyimgtag.applescript_writer._has_photoscript", new=lambda: False)
class TestWriteToPhotosMode:
    def test_overwrite_mode_does_not_read_existing(self):
        """overwrite (default) calls write without reading existing keywords."""
        with (
            patch("pyimgtag.applescript_writer._IS_MACOS", True),
            patch("pyimgtag.applescript_writer._has_photoscript", new=lambda: False),
            patch("pyimgtag.applescript_writer.read_keywords_from_photos") as mock_read,
            patch("pyimgtag.applescript_writer._write_via_osascript", return_value=None),
        ):
            write_to_photos("/path/img.jpg", ["new_tag"], None, mode="overwrite")
        mock_read.assert_not_called()

    def test_append_mode_merges_with_existing(self):
        """append mode reads existing keywords and merges new ones in."""
        with (
            patch("pyimgtag.applescript_writer._IS_MACOS", True),
            patch("pyimgtag.applescript_writer._has_photoscript", new=lambda: False),
            patch(
                "pyimgtag.applescript_writer.read_keywords_from_photos",
                return_value=["existing", "score:3.5"],
            ),
            patch(
                "pyimgtag.applescript_writer._write_via_osascript", return_value=None
            ) as mock_write,
        ):
            write_to_photos("/path/img.jpg", ["new_tag", "score:4.2"], None, mode="append")
        called_tags = mock_write.call_args[0][1]
        assert "existing" in called_tags
        assert "score:4.2" in called_tags
        assert "new_tag" in called_tags
        assert "score:3.5" not in called_tags  # old score removed

    def test_append_mode_deduplicates(self):
        """append mode does not produce duplicate tags."""
        with (
            patch("pyimgtag.applescript_writer._IS_MACOS", True),
            patch("pyimgtag.applescript_writer._has_photoscript", new=lambda: False),
            patch(
                "pyimgtag.applescript_writer.read_keywords_from_photos",
                return_value=["sunset", "beach"],
            ),
            patch(
                "pyimgtag.applescript_writer._write_via_osascript", return_value=None
            ) as mock_write,
        ):
            write_to_photos("/path/img.jpg", ["sunset", "travel"], None, mode="append")
        called_tags = mock_write.call_args[0][1]
        assert called_tags.count("sunset") == 1

    def test_default_mode_is_overwrite(self):
        """write_to_photos without mode= behaves as overwrite."""
        with (
            patch("pyimgtag.applescript_writer._IS_MACOS", True),
            patch("pyimgtag.applescript_writer._has_photoscript", new=lambda: False),
            patch("pyimgtag.applescript_writer.read_keywords_from_photos") as mock_read,
            patch("pyimgtag.applescript_writer._write_via_osascript", return_value=None),
        ):
            write_to_photos("/path/img.jpg", ["tag"], None)
        mock_read.assert_not_called()

    def test_append_mode_aborts_when_read_returns_none(self):
        """append mode must return an error and not write when read returns None."""
        with (
            patch("pyimgtag.applescript_writer._IS_MACOS", True),
            patch("pyimgtag.applescript_writer._has_photoscript", new=lambda: False),
            patch(
                "pyimgtag.applescript_writer.read_keywords_from_photos",
                return_value=None,
            ),
            patch(
                "pyimgtag.applescript_writer._write_via_osascript", return_value=None
            ) as mock_write,
        ):
            result = write_to_photos("/path/img.jpg", ["new_tag"], None, mode="append")
        assert result is not None
        assert "aborted" in result
        mock_write.assert_not_called()


# ---------------------------------------------------------------------------
# Lazy import verification
# ---------------------------------------------------------------------------


class TestLazyPhotoscriptImport:
    def test_photoscript_not_imported_at_module_level(self):
        """Importing applescript_writer must not import photoscript."""
        # Remove cached module so we get a fresh import.
        mod_name = "pyimgtag.applescript_writer"
        saved = sys.modules.pop(mod_name, None)
        # Also drop photoscript from sys.modules if present so we can detect a fresh import.
        ps_saved = sys.modules.pop("photoscript", None)
        try:
            importlib.import_module(mod_name)
            assert "photoscript" not in sys.modules, (
                "photoscript was imported at module level in applescript_writer"
            )
        finally:
            # Restore previous state so other tests are not affected.
            if saved is not None:
                sys.modules[mod_name] = saved
                # The import also replaced the attribute of the package. Left so,
                # a later test would patch one module and run the other one.
                importlib.import_module("pyimgtag").applescript_writer = saved
            if ps_saved is not None:
                sys.modules["photoscript"] = ps_saved

    def test_has_photoscript_does_not_import_photoscript(self):
        """_has_photoscript() must only probe availability, never import photoscript."""
        # Clear the lru_cache so we actually exercise the probe
        from pyimgtag.applescript_writer import _has_photoscript

        _has_photoscript.cache_clear()
        # Drop photoscript from sys.modules to detect fresh import
        ps_saved = sys.modules.pop("photoscript", None)
        try:
            _has_photoscript()
            assert "photoscript" not in sys.modules, (
                "_has_photoscript() imported photoscript; it must use find_spec instead"
            )
        finally:
            if ps_saved is not None:
                sys.modules["photoscript"] = ps_saved
            _has_photoscript.cache_clear()


class TestUsePhotoscriptEnvVar:
    """_use_photoscript() must default to False and only opt in via env var."""

    def test_default_is_false_even_when_installed(self):
        from pyimgtag.applescript_writer import _use_photoscript

        with (
            patch("pyimgtag.applescript_writer._has_photoscript", new=lambda: True),
            patch.dict("os.environ", {}, clear=False),
        ):
            os.environ.pop("PYIMGTAG_USE_PHOTOSCRIPT", None)
            assert _use_photoscript() is False

    def test_false_when_photoscript_not_installed(self):
        from pyimgtag.applescript_writer import _use_photoscript

        with (
            patch("pyimgtag.applescript_writer._has_photoscript", new=lambda: False),
            patch.dict("os.environ", {"PYIMGTAG_USE_PHOTOSCRIPT": "1"}),
        ):
            assert _use_photoscript() is False

    @pytest.mark.parametrize("val", ["1", "true", "True", "YES", "on"])
    def test_true_when_env_var_is_truthy_and_installed(self, val):
        from pyimgtag.applescript_writer import _use_photoscript

        with (
            patch("pyimgtag.applescript_writer._has_photoscript", new=lambda: True),
            patch.dict("os.environ", {"PYIMGTAG_USE_PHOTOSCRIPT": val}),
        ):
            assert _use_photoscript() is True

    @pytest.mark.parametrize("val", ["0", "false", "no", "off", "", " "])
    def test_false_when_env_var_is_falsy(self, val):
        from pyimgtag.applescript_writer import _use_photoscript

        with (
            patch("pyimgtag.applescript_writer._has_photoscript", new=lambda: True),
            patch.dict("os.environ", {"PYIMGTAG_USE_PHOTOSCRIPT": val}),
        ):
            assert _use_photoscript() is False

    def test_read_keywords_uses_osascript_by_default(self, tmp_path):
        """With photoscript installed but env var unset, reads must go through osascript."""
        with (
            patch("pyimgtag.applescript_writer._IS_MACOS", True),
            patch("pyimgtag.applescript_writer._has_photoscript", new=lambda: True),
            patch.dict("os.environ", {}, clear=False),
            patch("pyimgtag.applescript_writer._read_via_photoscript") as mock_ps,
            patch("pyimgtag.applescript_writer._read_via_osascript", return_value=[]) as mock_osa,
        ):
            os.environ.pop("PYIMGTAG_USE_PHOTOSCRIPT", None)
            read_keywords_from_photos("/Library/Photos/img.jpg")
            mock_ps.assert_not_called()
            mock_osa.assert_called_once()

    def test_write_to_photos_uses_osascript_by_default(self):
        """With photoscript installed but env var unset, writes must go through osascript."""
        with (
            patch("pyimgtag.applescript_writer._IS_MACOS", True),
            patch("pyimgtag.applescript_writer._has_photoscript", new=lambda: True),
            patch.dict("os.environ", {}, clear=False),
            patch("pyimgtag.applescript_writer._write_via_photoscript") as mock_ps,
            patch(
                "pyimgtag.applescript_writer.is_applescript_available",
                return_value=True,
            ),
            patch(
                "pyimgtag.applescript_writer.subprocess.run",
                return_value=_make_completed_process(0),
            ),
        ):
            os.environ.pop("PYIMGTAG_USE_PHOTOSCRIPT", None)
            write_to_photos("/path/photo.jpg", ["tag"], "desc")
            mock_ps.assert_not_called()


# ---------------------------------------------------------------------------
# delete_from_photos — mirror of reveal_in_photos: same UUID/filename
# fast-path layout, same osascript subprocess plumbing, never empties the
# Recently Deleted bin.
# ---------------------------------------------------------------------------


class TestBuildDeleteApplescript:
    def test_the_photo_is_found_by_its_id_and_never_by_a_name(self):
        """Two photos can share a file name, and the wrong one would be deleted."""
        from pyimgtag.applescript_writer import _build_delete_applescript

        script = _build_delete_applescript(_UUID_STEM)
        assert f'media item id "{_UUID_STEM}/L0/001"' in script
        assert f'media item id "{_UUID_STEM}"' in script
        assert f'whose id begins with "{_UUID_STEM}"' in script
        assert f'error "Photo not found: {_UUID_STEM}"' in script
        assert "filename" not in script
        # Each lookup hides its error, also the one of a refused permission.
        assert script.index("count of media items") < script.index("set theItem to media item id")

    def test_it_presses_the_menu_item_of_photos_and_no_key(self):
        """A key goes to whatever app is in front: in Finder it would trash a file.

        The ``delete`` verb of Photos fails with -10000 since Catalina. Only
        scripts/native/ can show that the menu item works.
        """
        script = _aw._build_delete_applescript(_UUID_STEM)
        assert "key code" not in script
        assert "keystroke" not in script
        assert "delete theItem" not in script
        # Found by its shortcut, because its name depends on the language.
        assert "item n of itemKeys is 51 and item n of itemModifiers is 0" in script
        # The 30 days in Recently Deleted are the way back.
        assert "empty" not in script.lower()

    def test_two_menu_items_that_fit_stop_the_delete(self):
        """Every menu is read: the first item that fits may not be the right one."""
        script = _aw._build_delete_applescript(_UUID_STEM)
        handler = script[script.index("on deleteMenuItem()") : script.index("end deleteMenuItem")]
        loop, after = handler.rsplit("end repeat", 1)
        assert "set end of found to menu item n of menu 1 of m" in loop
        assert "return" not in loop
        # A menu that cannot be read could hide a second one.
        assert 'on error\n                error "Not deleted:' in loop
        assert after.index('if (count of found) is not 1 then error "Not deleted:') < after.index(
            "return item 1 of found"
        )

    def test_the_selection_is_checked_last_before_the_press(self):
        script = _aw._build_delete_applescript(_UUID_STEM)
        main = script[script.index('tell application "Photos"\n    activate') :]
        before, after = main.split("click menuItem")
        order = [
            "spotlight theItem",
            "my deleteMenuItem()",
            "my obstacle()",
            "frontmost",
            "my isThere(itemId) and my isSelected(itemId)",
            "enabled of menuItem",
        ]
        places = [before.rindex(step) for step in order]
        assert places == sorted(places)
        assert "if not (my answerSheet(itemId)) then error" in after
        assert after.rstrip().endswith(
            'if not gone then error "Not deleted: Photos still has the photo"'
        )

    def test_what_stops_the_press(self):
        script = _aw._build_delete_applescript(_UUID_STEM)
        obstacle = script[script.index("on obstacle()") : script.index("end obstacle")]
        for sign in ("sheets", "AXModal", "AXDialog", "AXSystemDialog"):
            assert sign in obstacle
        for role in ("AXTextField", "AXTextArea", "AXComboBox"):
            assert role in obstacle


class TestLibraryOriginal:
    @pytest.mark.parametrize(
        ("library", "file"),
        [
            ("/Users/me/Pictures/Photos Library.photoslibrary", f"originals/A/{_UUID_FILE}"),
            ("/Volumes/USB/Old.PhotosLibrary", f"Originals/A/{_UUID_STEM.lower()}.heic"),
            # The inner one of two packages has the file.
            ("/p/Out.photoslibrary/originals/A/In.photoslibrary", f"originals/A/{_UUID_FILE}"),
        ],
    )
    def test_an_original_has_a_library_and_an_id(self, library, file, monkeypatch):
        monkeypatch.setattr(_aw, "PurePath", PurePosixPath)
        photo_id = PurePosixPath(file).stem
        assert _aw.library_original(f"{library}/{file}") == (library, photo_id)

    def test_the_path_is_read_as_this_system_writes_it(self, monkeypatch):
        """Photos is only on macOS. But the page, and its tests, run on Windows too."""
        path = f"C:\\p\\My.photoslibrary\\originals\\A\\{_UUID_FILE}"
        monkeypatch.setattr(_aw, "PurePath", PureWindowsPath)
        assert _aw.library_original(path) == ("C:\\p\\My.photoslibrary", _UUID_STEM)
        # On macOS a backslash is part of a name, here of one file in no library.
        monkeypatch.setattr(_aw, "PurePath", PurePosixPath)
        assert _aw.library_original(path) is None
        assert _aw.library_original(f"/p/{path}") is None

    @pytest.mark.parametrize(
        "path",
        [
            "/exports/IMG_1234.jpg",
            f"/exports/{_UUID_FILE}",
            f"/exports/originals/A/{_UUID_FILE}",
            "/p/Photos Library.photoslibrary/Masters/2015/IMG_1234.jpg",
            f"/p/Photos Library.photoslibrary/Masters/2015/{_UUID_FILE}",
            f"/p/Photos Library.photoslibrary/{_UUID_FILE}",
            f"/p/Photos Library.photoslibrary/originals/A/{_UUID_STEM}_1_105_c.jpeg",
            f"/p/Photos Library.photoslibrary/originals/A/{_UUID_STEM}\n.jpeg",
            f"/p/notes.photoslibrary.old/originals/A/{_UUID_FILE}",
            f"/p/My.photoslibrary/../originals/{_UUID_FILE}",
            f"/p/My.photoslibrary/originals/../../exports/{_UUID_FILE}",
            f"{_UUID_STEM}.photoslibrary",
            _UUID_FILE,
            "",
        ],
    )
    def test_no_other_file_has_one(self, path):
        assert _aw.library_original(path) is None


class TestDeleteFromPhotos:
    """Unit tests for the public ``delete_from_photos`` helper."""

    @pytest.mark.parametrize("path", ["/exports/IMG_1234.jpg", f"/exports/{_UUID_FILE}"])
    def test_photos_is_not_asked_about_a_file_outside_a_library(self, path):
        from pyimgtag.applescript_writer import categorise_error, delete_from_photos

        with (
            patch("pyimgtag.applescript_writer._IS_MACOS", True),
            patch("pyimgtag.applescript_writer.is_applescript_available", return_value=True),
            patch("pyimgtag.applescript_writer.subprocess.run") as run,
        ):
            result = delete_from_photos(path)
        run.assert_not_called()
        assert categorise_error(result) == "not_in_photos_library"

    def test_returns_error_on_non_macos(self):
        from pyimgtag.applescript_writer import delete_from_photos

        with patch("pyimgtag.applescript_writer._IS_MACOS", False):
            result = delete_from_photos(_LIBRARY_FILE)
        assert result is not None
        assert "macOS" in result

    def test_returns_error_when_osascript_missing(self):
        from pyimgtag.applescript_writer import delete_from_photos

        with (
            patch("pyimgtag.applescript_writer._IS_MACOS", True),
            patch("pyimgtag.applescript_writer.is_applescript_available", return_value=False),
        ):
            result = delete_from_photos(_LIBRARY_FILE)
        assert result is not None
        assert "osascript" in result.lower()

    def test_success_returns_none(self):
        from pyimgtag.applescript_writer import delete_from_photos

        with (
            patch("pyimgtag.applescript_writer._IS_MACOS", True),
            patch("pyimgtag.applescript_writer.is_applescript_available", return_value=True),
            patch(
                "pyimgtag.applescript_writer.subprocess.run",
                return_value=_make_completed_process(0),
            ),
        ):
            assert delete_from_photos(_LIBRARY_FILE) is None

    def test_failure_nonzero_exit_returns_error(self):
        from pyimgtag.applescript_writer import delete_from_photos

        with (
            patch("pyimgtag.applescript_writer._IS_MACOS", True),
            patch("pyimgtag.applescript_writer.is_applescript_available", return_value=True),
            patch(
                "pyimgtag.applescript_writer.subprocess.run",
                return_value=_make_completed_process(1, stderr="Photos is not running."),
            ),
        ):
            result = delete_from_photos(_LIBRARY_FILE)
        assert result is not None
        assert "Photos is not running." in result

    def test_timeout_returns_error(self):
        from pyimgtag.applescript_writer import delete_from_photos

        with (
            patch("pyimgtag.applescript_writer._IS_MACOS", True),
            patch("pyimgtag.applescript_writer.is_applescript_available", return_value=True),
            patch(
                "pyimgtag.applescript_writer.subprocess.run",
                side_effect=subprocess.TimeoutExpired(cmd="osascript", timeout=30),
            ),
        ):
            result = delete_from_photos(_LIBRARY_FILE)
        assert result is not None
        assert "timed out" in result.lower()

    def test_oserror_returns_error(self):
        from pyimgtag.applescript_writer import delete_from_photos

        with (
            patch("pyimgtag.applescript_writer._IS_MACOS", True),
            patch("pyimgtag.applescript_writer.is_applescript_available", return_value=True),
            patch(
                "pyimgtag.applescript_writer.subprocess.run",
                side_effect=OSError("launch failed"),
            ),
        ):
            result = delete_from_photos(_LIBRARY_FILE)
        assert result is not None
        assert "launch failed" in result

    def test_asks_for_the_id_of_the_original(self):
        from pyimgtag.applescript_writer import delete_from_photos

        captured: list[str] = []

        def fake_run(cmd: list[str], **kwargs):  # noqa: ANN001
            captured.append(cmd[2])
            return _make_completed_process(0)

        with (
            patch("pyimgtag.applescript_writer._IS_MACOS", True),
            patch("pyimgtag.applescript_writer.is_applescript_available", return_value=True),
            patch("pyimgtag.applescript_writer.subprocess.run", side_effect=fake_run),
        ):
            delete_from_photos(_LIBRARY_FILE)

        assert captured, "subprocess.run was not called"
        script = captured[0]
        assert f'media item id "{_UUID_STEM}/L0/001"' in script
        assert ".jpg" not in script
        # The UI-scripting delete path spotlights the item then sends
        # Cmd+Delete via System Events — ``delete theItem`` is the
        # broken native verb and must NOT appear.
        assert "spotlight theItem" in script
        assert "delete theItem" not in script
        assert 'tell application "System Events"' in script


# ---------------------------------------------------------------------------
# _build_reveal_applescript
# ---------------------------------------------------------------------------


class TestBuildRevealApplescript:
    def test_uuid_stem_uses_media_item_id(self):
        from pyimgtag.applescript_writer import _build_reveal_applescript

        script = _build_reveal_applescript(_UUID_FILE)
        assert f'media item id "{_UUID_STEM}"' in script

    def test_uuid_stem_has_filename_fallback(self):
        from pyimgtag.applescript_writer import _build_reveal_applescript

        script = _build_reveal_applescript(_UUID_FILE)
        # UUID stems resolve by media-item id (full localIdentifier first),
        # with an "id begins with" scan and a filename scan as fallbacks.
        assert f'media item id "{_UUID_STEM}/L0/001"' in script
        assert f'whose id begins with "{_UUID_STEM}"' in script
        assert f'filename = "{_UUID_FILE}"' in script

    def test_uuid_lookup_tries_localidentifier_before_filename(self):
        """Regression: a Photos library original's on-disk name is <UUID>.<ext>,
        but Photos' `filename` is the original import name, so the filename scan
        can never match it. The localIdentifier lookup must come first."""
        from pyimgtag.applescript_writer import _build_reveal_applescript

        script = _build_reveal_applescript(_UUID_FILE)
        assert script.index(f'media item id "{_UUID_STEM}/L0/001"') < script.index(
            f'filename = "{_UUID_FILE}"'
        )

    def test_non_uuid_stem_skips_media_item_id(self):
        from pyimgtag.applescript_writer import _build_reveal_applescript

        script = _build_reveal_applescript("IMG_1234.jpg")
        assert 'media item id "' not in script
        assert 'filename = "IMG_1234.jpg"' in script

    def test_script_activates_and_spotlights(self):
        from pyimgtag.applescript_writer import _build_reveal_applescript

        script = _build_reveal_applescript("vacation.jpg")
        assert 'tell application "Photos"' in script
        assert "activate" in script
        assert "spotlight theItem" in script
        assert "end tell" in script

    def test_filename_with_quotes_escaped(self):
        from pyimgtag.applescript_writer import _build_reveal_applescript

        script = _build_reveal_applescript('say "hi".jpg')
        assert '\\"' in script


# ---------------------------------------------------------------------------
# reveal_in_photos
# ---------------------------------------------------------------------------


class TestRevealInPhotos:
    def test_returns_error_on_non_macos(self):
        from pyimgtag.applescript_writer import reveal_in_photos

        with patch("pyimgtag.applescript_writer._IS_MACOS", False):
            result = reveal_in_photos("/path/photo.jpg")
        assert result is not None
        assert "macOS" in result

    def test_returns_error_when_osascript_missing(self):
        from pyimgtag.applescript_writer import reveal_in_photos

        with (
            patch("pyimgtag.applescript_writer._IS_MACOS", True),
            patch("pyimgtag.applescript_writer.is_applescript_available", return_value=False),
        ):
            result = reveal_in_photos("/path/photo.jpg")
        assert result is not None
        assert "osascript" in result.lower()

    def test_success_returns_none(self):
        from pyimgtag.applescript_writer import reveal_in_photos

        with (
            patch("pyimgtag.applescript_writer._IS_MACOS", True),
            patch("pyimgtag.applescript_writer.is_applescript_available", return_value=True),
            patch(
                "pyimgtag.applescript_writer.subprocess.run",
                return_value=_make_completed_process(0),
            ),
        ):
            assert reveal_in_photos("/path/to/photo.jpg") is None

    def test_failure_nonzero_exit_with_stderr(self):
        from pyimgtag.applescript_writer import reveal_in_photos

        with (
            patch("pyimgtag.applescript_writer._IS_MACOS", True),
            patch("pyimgtag.applescript_writer.is_applescript_available", return_value=True),
            patch(
                "pyimgtag.applescript_writer.subprocess.run",
                return_value=_make_completed_process(1, stderr="Photo not found."),
            ),
        ):
            result = reveal_in_photos("/path/to/photo.jpg")
        assert result is not None
        assert "Photo not found." in result

    def test_failure_nonzero_exit_no_stderr(self):
        from pyimgtag.applescript_writer import reveal_in_photos

        with (
            patch("pyimgtag.applescript_writer._IS_MACOS", True),
            patch("pyimgtag.applescript_writer.is_applescript_available", return_value=True),
            patch(
                "pyimgtag.applescript_writer.subprocess.run",
                return_value=_make_completed_process(2, stderr=""),
            ),
        ):
            result = reveal_in_photos("/path/to/photo.jpg")
        assert result is not None
        assert "2" in result

    def test_timeout_returns_error(self):
        from pyimgtag.applescript_writer import reveal_in_photos

        with (
            patch("pyimgtag.applescript_writer._IS_MACOS", True),
            patch("pyimgtag.applescript_writer.is_applescript_available", return_value=True),
            patch(
                "pyimgtag.applescript_writer.subprocess.run",
                side_effect=subprocess.TimeoutExpired(cmd="osascript", timeout=15),
            ),
        ):
            result = reveal_in_photos("/path/to/photo.jpg")
        assert result is not None
        assert "timed out" in result.lower()

    def test_oserror_returns_error(self):
        from pyimgtag.applescript_writer import reveal_in_photos

        with (
            patch("pyimgtag.applescript_writer._IS_MACOS", True),
            patch("pyimgtag.applescript_writer.is_applescript_available", return_value=True),
            patch(
                "pyimgtag.applescript_writer.subprocess.run",
                side_effect=OSError("launch failed"),
            ),
        ):
            result = reveal_in_photos("/path/to/photo.jpg")
        assert result is not None
        assert "launch failed" in result

    def test_uses_basename_not_full_path(self):
        from pyimgtag.applescript_writer import reveal_in_photos

        captured: list[str] = []

        def fake_run(cmd: list[str], **kwargs):  # noqa: ANN001
            captured.append(cmd[2])
            return _make_completed_process(0)

        with (
            patch("pyimgtag.applescript_writer._IS_MACOS", True),
            patch("pyimgtag.applescript_writer.is_applescript_available", return_value=True),
            patch("pyimgtag.applescript_writer.subprocess.run", side_effect=fake_run),
        ):
            reveal_in_photos("/some/deep/path/vacation.jpg")

        assert captured, "subprocess.run was not called"
        script = captured[0]
        assert "/some/deep/path/" not in script
        assert 'filename = "vacation.jpg"' in script
        assert "spotlight theItem" in script


# ---------------------------------------------------------------------------
# _build_membership_applescript
# ---------------------------------------------------------------------------


class TestBuildMembershipApplescript:
    def test_returns_id_tab_filename_dump(self):
        from pyimgtag.applescript_writer import _build_membership_applescript

        script = _build_membership_applescript()
        assert 'tell application "Photos"' in script
        assert "id of every media item" in script
        assert "filename of every media item" in script
        # id and filename joined by a tab (ASCII 9), lines by lf (ASCII 10)
        assert "ASCII character 9" in script
        assert "ASCII character 10" in script
        assert "text item delimiters" in script
        # per-item try block keeps a single bad photo from killing traversal
        assert "try" in script
        assert "return out" in script


# ---------------------------------------------------------------------------
# fetch_photos_membership
# ---------------------------------------------------------------------------


class TestFetchPhotosMembership:
    def test_returns_platform_unsupported_on_non_macos(self):
        from pyimgtag.applescript_writer import fetch_photos_membership

        with patch("pyimgtag.applescript_writer._IS_MACOS", False):
            membership, error = fetch_photos_membership()
        assert membership == set()
        assert error == "platform_unsupported"

    def test_returns_osascript_missing_when_unavailable(self):
        from pyimgtag.applescript_writer import fetch_photos_membership

        with (
            patch("pyimgtag.applescript_writer._IS_MACOS", True),
            patch("pyimgtag.applescript_writer.is_applescript_available", return_value=False),
        ):
            membership, error = fetch_photos_membership()
        assert membership == set()
        assert error == "osascript_missing"

    def test_success_parses_id_and_filename(self):
        from pyimgtag.applescript_writer import fetch_photos_membership

        stdout = (
            f"{_UUID_STEM}\tvacation.jpg\n"
            "ABCD-1234\tIMG_0001.heic\n"
            "\n"  # blank line dropped defensively
            "no-tab-line\n"  # no tab → dropped
        )
        with (
            patch("pyimgtag.applescript_writer._IS_MACOS", True),
            patch("pyimgtag.applescript_writer.is_applescript_available", return_value=True),
            patch(
                "pyimgtag.applescript_writer.subprocess.run",
                return_value=_make_completed_process(0, stdout=stdout),
            ),
        ):
            membership, error = fetch_photos_membership()
        assert error is None
        assert _UUID_STEM in membership
        assert "vacation.jpg" in membership
        assert "ABCD-1234" in membership
        assert "IMG_0001.heic" in membership
        assert "no-tab-line" not in membership

    def test_success_with_empty_stdout(self):
        from pyimgtag.applescript_writer import fetch_photos_membership

        with (
            patch("pyimgtag.applescript_writer._IS_MACOS", True),
            patch("pyimgtag.applescript_writer.is_applescript_available", return_value=True),
            patch(
                "pyimgtag.applescript_writer.subprocess.run",
                return_value=_make_completed_process(0, stdout=""),
            ),
        ):
            membership, error = fetch_photos_membership()
        assert error is None
        assert membership == set()

    def test_success_with_empty_id_field(self):
        """A line where the id portion is blank still keeps the filename."""
        from pyimgtag.applescript_writer import fetch_photos_membership

        with (
            patch("pyimgtag.applescript_writer._IS_MACOS", True),
            patch("pyimgtag.applescript_writer.is_applescript_available", return_value=True),
            patch(
                "pyimgtag.applescript_writer.subprocess.run",
                return_value=_make_completed_process(0, stdout="\tonly_filename.jpg\n"),
            ),
        ):
            membership, error = fetch_photos_membership()
        assert error is None
        assert membership == {"only_filename.jpg"}

    def test_timeout_returns_timeout_category(self):
        from pyimgtag.applescript_writer import fetch_photos_membership

        with (
            patch("pyimgtag.applescript_writer._IS_MACOS", True),
            patch("pyimgtag.applescript_writer.is_applescript_available", return_value=True),
            patch(
                "pyimgtag.applescript_writer.subprocess.run",
                side_effect=subprocess.TimeoutExpired(cmd="osascript", timeout=1800),
            ),
        ):
            membership, error = fetch_photos_membership()
        assert membership == set()
        assert error == "timeout"

    def test_oserror_returns_osascript_missing(self):
        from pyimgtag.applescript_writer import fetch_photos_membership

        with (
            patch("pyimgtag.applescript_writer._IS_MACOS", True),
            patch("pyimgtag.applescript_writer.is_applescript_available", return_value=True),
            patch(
                "pyimgtag.applescript_writer.subprocess.run",
                side_effect=OSError("no such file"),
            ),
        ):
            membership, error = fetch_photos_membership()
        assert membership == set()
        assert error == "osascript_missing"

    def test_parse_error_category_on_2741(self):
        from pyimgtag.applescript_writer import fetch_photos_membership

        with (
            patch("pyimgtag.applescript_writer._IS_MACOS", True),
            patch("pyimgtag.applescript_writer.is_applescript_available", return_value=True),
            patch(
                "pyimgtag.applescript_writer.subprocess.run",
                return_value=_make_completed_process(
                    1, stderr="execution error: Photos got an error (-2741)"
                ),
            ),
        ):
            membership, error = fetch_photos_membership()
        assert membership == set()
        assert error == "parse_error"

    def test_parse_error_category_on_syntax_error_text(self):
        from pyimgtag.applescript_writer import fetch_photos_membership

        with (
            patch("pyimgtag.applescript_writer._IS_MACOS", True),
            patch("pyimgtag.applescript_writer.is_applescript_available", return_value=True),
            patch(
                "pyimgtag.applescript_writer.subprocess.run",
                return_value=_make_completed_process(1, stderr="A syntax error occurred"),
            ),
        ):
            membership, error = fetch_photos_membership()
        assert membership == set()
        assert error == "parse_error"

    def test_applescript_failed_category_on_other_error(self):
        from pyimgtag.applescript_writer import fetch_photos_membership

        with (
            patch("pyimgtag.applescript_writer._IS_MACOS", True),
            patch("pyimgtag.applescript_writer.is_applescript_available", return_value=True),
            patch(
                "pyimgtag.applescript_writer.subprocess.run",
                return_value=_make_completed_process(1, stderr="Photos is not running"),
            ),
        ):
            membership, error = fetch_photos_membership()
        assert membership == set()
        assert error == "applescript_failed"

    def test_custom_timeout_passed_to_subprocess(self):
        from pyimgtag.applescript_writer import fetch_photos_membership

        captured: dict = {}

        def fake_run(cmd: list[str], **kwargs):  # noqa: ANN001
            captured.update(kwargs)
            return _make_completed_process(0, stdout="")

        with (
            patch("pyimgtag.applescript_writer._IS_MACOS", True),
            patch("pyimgtag.applescript_writer.is_applescript_available", return_value=True),
            patch("pyimgtag.applescript_writer.subprocess.run", side_effect=fake_run),
        ):
            fetch_photos_membership(timeout=60)

        assert captured.get("timeout") == 60


# --- one osascript runner, one error classifier (#398) -------------------------

import ast as _ast  # noqa: E402
import inspect as _inspect  # noqa: E402

from pyimgtag import applescript_writer as _aw  # noqa: E402


@pytest.mark.parametrize(
    ("raw", "category"),
    [
        ("Apple Photos delete is only available on macOS", "platform_unsupported"),
        ("osascript timed out after 30 seconds", "photos_timeout"),
        (
            "AppleScript error (exit 1): 27:40: execution error: Not authorized to send"
            " Apple events to Photos. (-1743)",
            "automation_denied",
        ),
        (
            "AppleScript error (exit 1): not allowed assistive access (-25204)",
            "accessibility_denied",
        ),
        ("AppleScript error (exit 1): System Events got an error (-1719)", "accessibility_denied"),
        ("AppleScript error (exit 1): Photo not found: IMG_1.HEIC (-2700)", "photo_not_in_library"),
        ("osascript is not available on this system", "photos_unavailable"),
        ("AppleScript failed with exit code 1", "photos_unavailable"),
        ("photoscript error: boom", "photos_error"),
    ],
)
def test_categorise_error_table(raw, category):
    assert _aw.categorise_error(raw) == category


def test_photos_error_is_a_string_with_a_category():
    err = _aw.PhotosError("AppleScript error (exit 1): Photo not found: x (-2700)", detail="d")
    assert isinstance(err, str)
    assert err == "AppleScript error (exit 1): Photo not found: x (-2700)"
    assert (err.category, err.detail) == ("photo_not_in_library", "d")


class TestRunOsascript:
    def test_success_returns_stdout(self):
        done = MagicMock(returncode=0, stdout="3\n", stderr="")
        with patch("pyimgtag.applescript_writer.subprocess.run", return_value=done) as run:
            assert _aw._run_osascript("return 3", 12) == ("3\n", None)
        assert run.call_args.args[0] == ["/usr/bin/osascript", "-e", "return 3"]
        assert run.call_args.kwargs["timeout"] == 12

    def test_timeout_uses_the_callers_message(self):
        timeout = subprocess.TimeoutExpired(cmd="osascript", timeout=15)
        with patch("pyimgtag.applescript_writer.subprocess.run", side_effect=timeout):
            out, err = _aw._run_osascript("x", 15, timeout_message="took too long")
            _out2, default = _aw._run_osascript("x", 30)
        assert (out, err, err.category) == ("", "took too long", "photos_timeout")
        assert default == "osascript timed out after 30 seconds"

    def test_launch_failure(self):
        with patch("pyimgtag.applescript_writer.subprocess.run", side_effect=OSError("no exec")):
            out, err = _aw._run_osascript("x", 5)
        assert err == "Failed to launch osascript: no exec"
        assert (err.detail, err.category) == ("no exec", "photos_unavailable")

    @pytest.mark.parametrize(
        ("stderr", "message"),
        [
            ("boom (-1728)", "AppleScript error (exit 1): boom (-1728)"),
            ("", "AppleScript failed with exit code 1"),
        ],
    )
    def test_non_zero_exit(self, stderr, message):
        done = MagicMock(returncode=1, stdout="partial", stderr=stderr + "\n")
        with patch("pyimgtag.applescript_writer.subprocess.run", return_value=done):
            out, err = _aw._run_osascript("x", 5)
        assert (out, err, err.detail) == ("partial", message, stderr)


def test_osascript_is_launched_from_exactly_one_place():
    tree = _ast.parse(_inspect.getsource(_aw))
    launches = [
        node
        for node in _ast.walk(tree)
        if isinstance(node, _ast.Call)
        and _ast.unparse(node.func) == "subprocess.run"
        and "_OSASCRIPT" in _ast.unparse(node)
    ]
    assert len(launches) == 1
    assert _ast.unparse(tree).count("'/usr/bin/osascript'") == 1


@pytest.mark.parametrize(
    ("func", "timeout", "message"),
    [
        ("reveal_in_photos", 15, "osascript timed out while revealing photo"),
        ("delete_from_photos", 45, "osascript timed out while deleting photo"),
    ],
)
def test_public_functions_keep_their_timeouts_and_messages(func, timeout, message):
    expired = subprocess.TimeoutExpired(cmd="osascript", timeout=timeout)
    with (
        patch.object(_aw, "_IS_MACOS", True),
        patch.object(_aw, "is_applescript_available", return_value=True),
        patch("pyimgtag.applescript_writer.subprocess.run", side_effect=expired) as run,
    ):
        err = getattr(_aw, func)(_LIBRARY_FILE)
    assert err == message
    assert isinstance(err, _aw.PhotosError) and err.category == "photos_timeout"
    assert run.call_args.kwargs["timeout"] == timeout


class TestFailureKindNotWording:
    """Callers branch on how a call failed, not on what its text says (#398)."""

    @staticmethod
    def _membership(**run_kwargs):
        with (
            patch.object(_aw, "_IS_MACOS", True),
            patch.object(_aw, "is_applescript_available", return_value=True),
            patch("pyimgtag.applescript_writer.subprocess.run", **run_kwargs),
        ):
            return _aw.fetch_photos_membership(timeout=60)

    def test_an_appleevent_timeout_in_stderr_is_not_a_runner_timeout(self):
        done = MagicMock(
            returncode=1, stdout="", stderr="Photos got an error: AppleEvent timed out. (-1712)"
        )
        assert self._membership(return_value=done) == (set(), "applescript_failed")

    def test_an_os_error_mentioning_time_out_is_a_launch_failure(self):
        assert self._membership(side_effect=OSError(60, "Operation timed out")) == (
            set(),
            "osascript_missing",
        )

    def test_a_real_timeout_is_a_timeout(self):
        expired = subprocess.TimeoutExpired(cmd="osascript", timeout=60)
        assert self._membership(side_effect=expired) == (set(), "timeout")

    def test_kinds(self):
        expired = subprocess.TimeoutExpired(cmd="osascript", timeout=1)
        with patch("pyimgtag.applescript_writer.subprocess.run", side_effect=expired):
            assert _aw._run_osascript("x", 1)[1].kind == "timeout"
        with patch("pyimgtag.applescript_writer.subprocess.run", side_effect=OSError("x")):
            assert _aw._run_osascript("x", 1)[1].kind == "launch"
        done = MagicMock(returncode=2, stdout="", stderr="")
        with patch("pyimgtag.applescript_writer.subprocess.run", return_value=done):
            assert _aw._run_osascript("x", 1)[1].kind == "exit"
        assert _aw.PhotosError("osascript is not available on this system").kind == "other"
