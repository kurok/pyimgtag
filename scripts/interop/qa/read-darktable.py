"""Compare a darktable catalog with the expected manifest, file by file.

Usage: read-darktable.py LIBRARY_DB DATA_DB EXPECTED_JSON REPORT_JSON

Every file is read, printed and written to REPORT_JSON before the exit code is
set: 0 all files match, 1 the reader differs, 2 the catalog cannot be read.
Nothing here imports pyimgtag, so the writer cannot influence the expectation.
"""

from __future__ import annotations

import json
import sqlite3
import sys
from collections import Counter
from contextlib import closing
from pathlib import Path

#: darktable's key for Xmp.dc.description in the meta_data table.
DESCRIPTION_KEY = 3
#: Tags that darktable assigns itself, such as darktable|format|jpg.
OWN_TAGS = "darktable|"


def read_catalog(library: Path, data: Path) -> list[dict]:
    """Return what darktable stored for each image, sorted by file name."""
    with closing(sqlite3.connect(f"{library.resolve().as_uri()}?mode=ro", uri=True)) as db:
        db.execute("ATTACH DATABASE ? AS data", (f"{data.resolve().as_uri()}?mode=ro",))
        return [
            {"file": name, "observed": _observed(db, image, stars)}
            for image, name, stars in db.execute(
                "SELECT id, filename, flags & 7 FROM images ORDER BY filename, id"
            ).fetchall()
        ]


def _observed(db: sqlite3.Connection, image: int, stars: int) -> dict:
    tags = sorted(
        name
        for (name,) in db.execute(
            "SELECT t.name FROM tagged_images ti JOIN data.tags t ON t.id = ti.tagid "
            "WHERE ti.imgid = ?",
            (image,),
        )
    )
    metadata: dict[int, list[str]] = {}
    for key, value in db.execute(
        "SELECT key, value FROM meta_data WHERE id = ? ORDER BY key, value", (image,)
    ):
        metadata.setdefault(key, []).append(value)
    captions = metadata.pop(DESCRIPTION_KEY, [None])
    return {
        "paths": [t for t in tags if "|" in t and not t.startswith(OWN_TAGS)],
        "subjects": [t for t in tags if "|" not in t],
        "reader_tags": [t for t in tags if t.startswith(OWN_TAGS)],
        "rating": stars,
        "caption": captions[0] if len(captions) == 1 else captions,
        "other_metadata": {str(key): values for key, values in metadata.items()},
    }


def compare(rows: list[dict], expected: dict[str, dict]) -> list[dict]:
    """Add the differences to each row, and a row for each missing file."""
    copies = Counter(row["file"] for row in rows)
    result = [
        {**row, "differences": _differences(row["observed"], expected.get(row["file"]))}
        for row in rows
    ]
    for row in result:
        if copies[row["file"]] > 1:
            row["differences"]["file"] = f"repeated {copies[row['file']]} times"
    for name in expected.keys() - copies.keys():
        result.append({"file": name, "observed": None, "differences": {"file": "missing"}})
    return sorted(result, key=lambda row: row["file"])


def _differences(seen: dict, want: dict | None) -> dict:
    if want is None:
        return {"file": "unexpected"}
    found: dict = {}
    for field in ("paths", "subjects"):
        names = {
            "missing": sorted(set(want[field]) - set(seen[field])),
            "unexpected": sorted(set(seen[field]) - set(want[field])),
            "repeated": sorted(t for t, n in Counter(seen[field]).items() if n > 1),
        }
        if any(names.values()):
            found[field] = {kind: values for kind, values in names.items() if values}
    for field in ("rating", "caption"):
        if seen[field] != want[field]:
            found[field] = {"expected": want[field], "observed": seen[field]}
    if seen["other_metadata"]:
        found["other_metadata"] = seen["other_metadata"]
    return found


def show(row: dict) -> None:
    """Print one file: what was stored, then each difference."""
    print(f"{row['file']}: {'DIFFERS' if row['differences'] else 'MATCHES'}")
    for field, value in (row["observed"] or {}).items():
        print(f"    {field}: {json.dumps(value, ensure_ascii=False)}")
    for field, value in row["differences"].items():
        print(f"  ! {field}: {json.dumps(value, ensure_ascii=False)}")


def main(argv: list[str]) -> int:
    library, data, manifest, out = (Path(arg) for arg in argv)
    sys.stdout.reconfigure(encoding="utf-8")
    expected = json.loads(manifest.read_text(encoding="utf-8"))["files"]
    try:
        rows = compare(read_catalog(library, data), expected)
    except sqlite3.Error as exc:
        print(f"cannot read the catalog {library}: {exc}", file=sys.stderr)
        return 2
    for row in rows:
        show(row)
    match = not any(row["differences"] for row in rows)
    text = json.dumps({"match": match, "files": rows}, indent=2, ensure_ascii=False)
    out.write_text(text + "\n", encoding="utf-8")
    return 0 if match else 1


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
