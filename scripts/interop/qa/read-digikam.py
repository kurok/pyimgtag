"""Compare a digiKam catalog with an expected manifest, file by file.

Usage: read-digikam.py DIGIKAM4_DB EXPECTED_JSON REPORT_JSON

The report, the output and the exit codes are those of read-darktable.py, which
must be in the same directory. digiKam builds its tree from the paths and does
not repeat a leaf as a tag of its own. So the flat names of the manifest are not
expected here, and every tag without a parent is reported as unexpected.
"""

from __future__ import annotations

import json
import sqlite3
import sys
from contextlib import closing
from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path

#: digiKam keeps its pick and color labels as tags below this one.
OWN_TAGS = "_Digikam_Internal_Tags_"
COMMENT = 1  # DatabaseComment::Comment, next to headlines and titles

_TREE = """
WITH RECURSIVE tree(id, path) AS (
  SELECT id, name FROM Tags WHERE pid = 0
  UNION ALL
  SELECT t.id, tree.path || '|' || t.name FROM Tags t JOIN tree ON t.pid = tree.id
)
SELECT tree.path, t.name FROM ImageTags it
JOIN tree ON tree.id = it.tagid JOIN Tags t ON t.id = it.tagid
WHERE it.imageid = ? ORDER BY tree.path
"""


def read_catalog(path: Path) -> list[dict]:
    """Return what digiKam stored for each image, sorted by file name."""
    with closing(sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True)) as db:
        images = db.execute(
            "SELECT i.id, i.name, info.rating FROM Images i "
            "LEFT JOIN ImageInformation info ON info.imageid = i.id ORDER BY i.name, i.id"
        ).fetchall()
        return [
            {"file": name, "observed": _observed(db, image, rating)}
            for image, name, rating in images
        ]


def _observed(db: sqlite3.Connection, image: int, rating: int | None) -> dict:
    # A pipe inside one name is a tree that digiKam did not understand.
    tags = [
        f"flattened: {name}" if "|" in name else path
        for path, name in db.execute(_TREE, (image,)).fetchall()
    ]
    captions = [
        text
        for (text,) in db.execute(
            "SELECT comment FROM ImageComments WHERE imageid = ? AND type = ? ORDER BY comment",
            (image, COMMENT),
        )
    ]
    return {
        "paths": [t for t in tags if "|" in t and not t.startswith(OWN_TAGS)],
        "subjects": [t for t in tags if "|" not in t],
        "reader_tags": [t for t in tags if t.startswith(OWN_TAGS)],
        "rating": None if rating in (None, -1) else rating,
        "caption": captions[0] if len(captions) == 1 else captions or None,
        "other_metadata": {},
    }


def main(argv: list[str]) -> int:
    database, manifest, out = (Path(arg) for arg in argv)
    spec = spec_from_file_location("read_darktable", Path(__file__).with_name("read-darktable.py"))
    assert spec and spec.loader
    common = module_from_spec(spec)
    spec.loader.exec_module(common)
    sys.stdout.reconfigure(encoding="utf-8")
    expected = json.loads(manifest.read_text(encoding="utf-8"))["files"]
    expected = {name: {**want, "subjects": []} for name, want in expected.items()}
    try:
        rows = common.compare(read_catalog(database), expected)
    except sqlite3.Error as exc:
        print(f"cannot read the catalog {database}: {exc}", file=sys.stderr)
        return 2
    for row in rows:
        common.show(row)
    match = not any(row["differences"] for row in rows)
    text = json.dumps({"match": match, "files": rows}, indent=2, ensure_ascii=False)
    out.write_text(text + "\n", encoding="utf-8")
    return 0 if match else 1


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
