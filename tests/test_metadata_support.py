"""The field filter of ``tests/workflows/metadata_support.py``, without ExifTool.

The record is made up, but its tags are the ones that ``exiftool -G1 -a`` prints,
including the group that only macOS has.
"""

from __future__ import annotations

from tests.workflows.metadata_support import photo_fields

PHOTO = {
    "File:ImageDataHash": "0cc175b9c0f1b6a831c399e269772661",
    "JFIF:JFIFVersion": 1.01,
    "IFD0:ModifyDate": "2026:07:01 08:00:00",
    "ExifIFD:CreateDate": "2026:06:14 10:11:13",
    "GPS:GPSLatitude": 39.36,
    "IPTC:DateCreated": "2026:06:14",
    "QuickTime:CreateDate": "2026:06:14 10:11:12",
    "XMP-xmp:CreateDate": "2026:06:14 10:11:13.55+02:00",
    "XMP-xmp:Label": "Green",
    "XMP-dc:Creator": ["Jane Roe"],
}
NOT_THE_PHOTO = {
    "SourceFile": "/photos/one.jpg",
    "ExifTool:ExifToolVersion": 13.25,
    "System:FileModifyDate": "2027:01:01 15:01:07+00:00",
    "System:FileInodeChangeDate": "2027:01:01 15:01:07+00:00",
    "File:FileType": "JPEG",
    "Composite:ImageSize": "48x32",
    "MacOS:FileCreateDate": "2027:01:01 15:01:07+00:00",
    "MacOS:MDItemFSContentChangeDate": "2027:01:01 15:01:07+00:00",
    "MacOS:MDItemFSCreationDate": "2027:01:01 15:01:07+00:00",
    "MacOS:MDItemFSNodeCount": 5147,
    "MacOS:MDItemFSSize": 5147,
}


def test_the_photo_keeps_its_fields_and_the_file_system_is_left_out() -> None:
    assert photo_fields({**NOT_THE_PHOTO, **PHOTO}) == PHOTO


def test_lists_of_names_are_sorted_and_other_lists_keep_their_order() -> None:
    record = {"XMP-dc:Subject": ["sea", "beach"], "XMP-tiff:BitsPerSample": [8, 1]}
    assert photo_fields(record) == {
        "XMP-dc:Subject": ["beach", "sea"],
        "XMP-tiff:BitsPerSample": [8, 1],
    }
