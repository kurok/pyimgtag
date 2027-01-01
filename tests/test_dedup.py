"""Tests for perceptual hash duplicate detection."""

from __future__ import annotations

import os
import tempfile

from PIL import Image

from pyimgtag.dedup import RemovalCheck, compute_phash, find_duplicate_groups, hamming_distance


class TestComputePhash:
    def test_returns_hex_string_for_valid_image(self):
        with tempfile.NamedTemporaryFile(suffix=".png", delete=False) as f:
            img = Image.new("RGB", (64, 64), color="red")
            img.save(f, format="PNG")
            f.flush()
            result = compute_phash(f.name)
        assert result is not None
        assert isinstance(result, str)
        assert len(result) > 0
        # Should be a valid hex string
        int(result, 16)

    def test_returns_none_for_nonexistent_file(self):
        result = compute_phash("/nonexistent/path/to/image.png")
        assert result is None


class TestHammingDistance:
    def test_identical_hashes_distance_zero(self):
        with tempfile.NamedTemporaryFile(suffix=".png", delete=False) as f:
            img = Image.new("RGB", (64, 64), color="blue")
            img.save(f, format="PNG")
            f.flush()
            h = compute_phash(f.name)
        assert h is not None
        assert hamming_distance(h, h) == 0

    def test_different_hashes_nonzero_distance(self, tmp_path):
        # Structured images with different low-frequency content (horizontal
        # gradient vs coarse checkerboard) provably produce different phashes,
        # unlike solid colors which can collide.
        gradient = Image.new("L", (64, 64))
        gradient.putdata([x * 4 for _ in range(64) for x in range(64)])
        gradient_path = tmp_path / "gradient.png"
        gradient.save(gradient_path, format="PNG")
        h1 = compute_phash(gradient_path)

        checker = Image.new("L", (64, 64))
        checker.putdata(
            [255 if (x // 32 + y // 32) % 2 else 0 for y in range(64) for x in range(64)]
        )
        checker_path = tmp_path / "checker.png"
        checker.save(checker_path, format="PNG")
        h2 = compute_phash(checker_path)

        assert h1 is not None
        assert h2 is not None
        dist = hamming_distance(h1, h2)
        assert isinstance(dist, int)
        assert dist > 0


class TestFindDuplicateGroups:
    def test_groups_similar_images(self):
        # Two identical hashes and one different
        h_same = "d4c4d4e4f4a4b4c4"
        h_diff = "0000000000000000"
        records = [
            ("/a/img1.png", h_same),
            ("/a/img2.png", h_same),
            ("/a/img3.png", h_diff),
        ]
        groups = find_duplicate_groups(records, threshold=5)
        assert len(groups) == 1
        assert sorted(groups[0]) == ["/a/img1.png", "/a/img2.png"]

    def test_exact_match_only_with_threshold_zero(self):
        h1 = "d4c4d4e4f4a4b4c4"
        h2 = "d4c4d4e4f4a4b4c5"  # 1 bit different in last nibble
        records = [
            ("/a/img1.png", h1),
            ("/a/img2.png", h1),
            ("/a/img3.png", h2),
        ]
        groups = find_duplicate_groups(records, threshold=0)
        # Only exact matches grouped
        assert len(groups) == 1
        assert sorted(groups[0]) == ["/a/img1.png", "/a/img2.png"]

    def test_returns_empty_for_all_unique(self):
        records = [
            ("/a/img1.png", "0000000000000000"),
            ("/a/img2.png", "ffffffffffffffff"),
        ]
        groups = find_duplicate_groups(records, threshold=0)
        assert groups == []

    def test_empty_input(self):
        assert find_duplicate_groups([]) == []

    def test_single_record(self):
        assert find_duplicate_groups([("/a/img.png", "abcd1234abcd1234")]) == []


class TestHammingDistanceEdgeCases:
    def test_invalid_hash_raises_value_error(self):
        import pytest

        with pytest.raises(ValueError, match="Invalid perceptual hash"):
            hamming_distance("not-hex!", "d4c4d4e4f4a4b4c4")

    def test_empty_string_raises_value_error(self):
        import pytest

        with pytest.raises(ValueError, match="Invalid perceptual hash"):
            hamming_distance("", "d4c4d4e4f4a4b4c4")

    def test_mismatched_hash_lengths_raise_value_error(self):
        # Two individually valid hex hashes of different sizes must raise the
        # documented ValueError, not leak imagehash's raw TypeError.
        import pytest

        with pytest.raises(ValueError, match="Invalid perceptual hash"):
            hamming_distance("ffff", "ffffffffffffffff")


def test_the_picture_to_keep_is_decoded_again_only_when_it_changed(tmp_path, monkeypatch):
    decoded = []

    def measure(path):
        decoded.append(path)
        return "0" * 16, 10, 10

    monkeypatch.setattr("pyimgtag.dedup.measure_image", measure)
    members = []
    for name in ("keep.jpg", "one.jpg", "two.jpg", "three.jpg"):
        path = tmp_path / name
        path.write_bytes(b"picture")
        found = path.stat()
        members.append(
            {
                "file_path": str(path),
                "phash": "0" * 16,
                "width": 10,
                "height": 10,
                "file_size": found.st_size,
                "file_mtime": found.st_mtime,
            }
        )
    keeper, *losers = members
    check = RemovalCheck({"threshold": 5, "members": members}, keeper)

    assert [check.problem(loser) for loser in losers[:2]] == [None, None]
    assert decoded.count(keeper["file_path"]) == 1
    os.utime(keeper["file_path"], (1, 1))
    assert check.problem(losers[2]) is None
    assert decoded.count(keeper["file_path"]) == 2
