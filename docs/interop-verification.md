# Keyword interoperability checks

**digiKam 8.6.0 passed** the earlier six-subject JPEG and sidecar imports on
31 December 2026. **Lightroom Classic is pending** on
[#357](https://github.com/kurok/pyimgtag/issues/357).

CI checks both namespaces with ExifTool. A separate application import
checks how the reader interprets them. The original fixture passed its
ExifTool tests even though digiKam displayed seven single-level labels
containing literal pipes. The writer now uses `/` in `XMP-digiKam:TagsList`
and keeps `|` in `XMP-lr:HierarchicalSubject`.

## Generate the fixture

```bash
python -m pyimgtag.interop_fixture --out-dir ~/Desktop/pyimgtag-interop
```

Use an empty directory and a test catalog. The fixture needs Pillow and
ExifTool. It uses synthetic images and runs offline.

| File | What it checks |
|---|---|
| `pyimgtag-interop-embedded.jpg` | Metadata embedded in the JPEG |
| `pyimgtag-interop-sidecar.jpg` | Bare image to detect a skipped sidecar |
| `pyimgtag-interop-sidecar.xmp` | Standalone XMP paired with the bare image |

## The tree to expect

Each image should have these seven paths. Here `|` denotes a level in
the tree. The tags panel should display nested names.

<!-- expected-tree: kept in sync with pyimgtag.interop_fixture.expected_paths()
     by tests/test_interop_fixture.py — edit the sample there, not here. -->

```
Events|Portugal 2026
People|Alice Marques
People|Bo Nilsson
Places|Portugal|Leiria|Óbidos
Tags|Nature|Coast|beach
Tags|castle
Tags|sunset
```

Alongside the tree, both files carry:

- the flat keywords `Alice Marques, Bo Nilsson, Portugal 2026, beach, castle, sunset, Óbidos`
- a rating of **4 of 5 stars**
- the description `pyimgtag interop fixture: sunset over the castle at Obidos`

## digiKam

1. Open **Settings → Configure digiKam → Metadata → Sidecars**. Enable
   **Read from sidecar files** and **Sidecar file names are compatible with
   commercial programs**. pyimgtag uses `photo.xmp`, while digiKam's default
   naming convention is `photo.jpg.xmp`. See the
   [digiKam sidecar settings](https://docs.digikam.org/en/setup_application/metadata_settings.html#sidecars-settings).
2. Add the fixture directory under **Settings → Configure digiKam →
   Collections**. For previously indexed files, select both and use
   **Item → Reread Metadata from File**.
3. Open **Tags**, expand the four branches and select **Óbidos**. Both
   images should appear. Check the remaining six leaves the same way.

### Verified result

The original six-subject fixture ran in Docker Desktop on Linux arm64 with Debian 13, Python 3.12,
ExifTool 13.25 and digiKam 8.6.0 under Xvfb. A fresh SQLite catalog scanned
the two JPEGs with compatible filenames and sidecar reading enabled. The
sidecar JPEG contained no tags of its own.

![digiKam 8.6.0 with Óbidos selected, all four branches expanded and both fixture images rated four stars](assets/interop/digikam-tag-tree.png)

- [x] Both images had all seven paths in the digiKam catalog, including
      `Places|Portugal|Leiria|Óbidos` and `Tags|Nature|Coast|beach`.
- [x] Both ratings were four stars. ExifTool confirmed the six flat
      `XMP-dc:Subject` keywords remained present in the JPEG and the XMP.
      They do not need to appear again as separate root tags.
- [x] Both the embedded image and the sidecar image appeared under **Óbidos**.

To repeat the catalog check, open the test database with
`sqlite3 -readonly /path/to/digikam4.db` and run this query. Expect
14 rows, the seven paths above for each filename, all with rating 4.
A pipe inside a single stored name indicates a flattened tag and is flagged
in the last column.

```sql
WITH RECURSIVE tree(id, path, flattened) AS (
  SELECT id, name, instr(name, '|') > 0 FROM Tags WHERE pid = 0
  UNION ALL
  SELECT t.id, tree.path || '|' || t.name, tree.flattened OR instr(t.name, '|') > 0
  FROM Tags AS t JOIN tree ON t.pid = tree.id
)
SELECT i.name, info.rating, tree.path, tree.flattened
FROM Images AS i
JOIN ImageInformation AS info ON info.imageid = i.id
JOIN ImageTags AS it ON it.imageid = i.id
JOIN tree ON tree.id = it.tagid
WHERE i.name IN ('pyimgtag-interop-embedded.jpg', 'pyimgtag-interop-sidecar.jpg')
ORDER BY i.name, tree.path;
```

## darktable and the current fixture

The [Docker and macOS results](testing/VM-RESULTS.md) cover the updated
seven-subject fixture. darktable 5.8.0 read all seven paths and four stars
from both inputs. It imported the flat city from the standard sidecar but
omitted that separate keyword from the JPEG. The strict Linux reader
check also failed on this keyword. The [local setup](testing/LOCAL-TESTING.md)
and [testing roadmap](testing/TEST-ROADMAP.md) describe the controls and
remaining checks, including a fresh digiKam import.

## Adobe Bridge

1. Open the directory in Bridge and select the embedded JPEG. Choose
   **Window → Workspace → Keywords**. Look for all seven assigned names
   and a checked **Óbidos** under **Places → Portugal → Leiria**.
2. In **File → File Info → Basic**, compare the description and rating.
   **Raw Data** shows the stored paths even if Bridge leaves them unchecked.
3. Select the bare JPEG separately. Check whether Bridge picked up the
   keywords, description and rating from the companion file.

In Bridge 2027 (17.0.2.16) on macOS, the original fixture showed all seven
paths in Raw Data but only six assigned keywords. Adding just `Óbidos` to
`dc:subject` in a control copy made the city appear checked under Leiria.
The writer now includes the leaf of each path in this field.

The bare JPEG showed no keywords, description or rating with either
`photo.xmp` or `photo.jpg.xmp`. Use embedded metadata for JPEGs in Bridge.
This check covers JPEGs only.

## Lightroom Classic

1. In a test catalog, choose **File → Import Photos and Video** and **Add**
   the embedded JPEG. Leave metadata presets and additional keywords empty.
2. Open **Library → Keyword List**. Expand **Places** and **Tags**, select
   the photo and compare all seven paths and its rating with the list above.
3. For a sidecar check, use a disposable copy of a supported proprietary
   camera RAW file with no existing sidecar. Copy the fixture XMP beside
   it under the same base name (e.g. `test.NEF` and `test.xmp`) before
   importing. If it was already indexed, use **Metadata → Read Metadata
   from File** on the test copy. Adobe documents
   [embedded XMP for JPEGs and separate XMP for proprietary RAW](https://helpx.adobe.com/lightroom-classic/desktop/organize-photos-in-lightroom-classic/metadata-basics-actions.html).
   Record any JPEG-sidecar behavior separately.

- [ ] All seven paths nest correctly, including the accented **Óbidos**.
- [ ] The rating reads four stars.
- [ ] The RAW sidecar supplies the same keywords and rating as the embedded JPEG.
- [ ] Record the Lightroom Classic version and add
      `docs/assets/interop/lightroom-keyword-list.png` to this page.

## Troubleshooting

Compare each namespace and the rating before importing. The bare JPEG
should have none of these fields.

```bash
exiftool -G1 -XMP-lr:HierarchicalSubject -XMP-digiKam:TagsList \
    -XMP:Rating -XMP:Subject ~/Desktop/pyimgtag-interop/*.jpg \
    ~/Desktop/pyimgtag-interop/*.xmp
```

This check covers XMP only. The standalone XML produced by
`pyimgtag export --format digikam` requires its own import test.
