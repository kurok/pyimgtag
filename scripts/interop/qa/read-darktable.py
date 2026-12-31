import sqlite3
from pathlib import Path

from pyimgtag.interop_fixture import (
    DESCRIPTION,
    EMBEDDED_NAME,
    SIDECAR_NAME,
    expected_paths,
    expected_rating,
    flat_keywords,
)

work = Path("/tmp/dt")
with sqlite3.connect(f"file:{work}/library.db?mode=ro", uri=True) as db:
    db.execute("ATTACH DATABASE 'file:{work}/config/data.db?mode=ro' AS data")
    rows = list(db.execute("SELECT id,filename,flags & 7 FROM images ORDER BY filename"))
    assert [row[1] for row in rows] == sorted([EMBEDDED_NAME, SIDECAR_NAME]), rows
    for image, name, rating in rows:
        tags = {
            r[0]
            for r in db.execute(
                "SELECT t.name FROM tagged_images ti JOIN data.tags t ON t.id=ti.tagid "
                "WHERE ti.imgid=?",
                (image,),
            )
        }
        print(name, rating, sorted(tags))
        assert rating == expected_rating()
        assert set(expected_paths()) <= tags, set(expected_paths()) - tags
        assert set(flat_keywords()) <= tags, set(flat_keywords()) - tags
        assert db.execute(
            "SELECT 1 FROM meta_data WHERE id=? AND value=?", (image, DESCRIPTION)
        ).fetchone()
