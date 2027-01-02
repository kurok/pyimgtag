# Keyword interoperability checks

**digiKam 8.6.0 passed** with the current seven-subject JPEG and sidecar on
1 January 2027. **darktable** reads every path, but it
[misses the flat Óbidos keyword](#darktable-and-the-current-fixture) of the JPEG.
**Lightroom Classic is pending** on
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

digiKam 8.6.0 on Debian 13 (arm64), in Docker with Xvfb, a new SQLite catalog and
no network, 1 January 2027. The sidecar JPEG has no tags of its own.

- [x] Both images have all seven paths, including
      `Places|Portugal|Leiria|Óbidos` and `Tags|Nature|Coast|beach`.
- [x] Both have four stars and the exact caption.
- [x] Selecting **Óbidos** shows both images.
- [x] `photo.jpg.xmp` gives the same result when compatible filenames are off.

digiKam does not repeat the seven flat keywords as tags of their own. That is
correct: it builds its tree from `XMP-digiKam:TagsList`.

Do not put byte-identical copies into one catalog. digiKam recognizes them by
their hash and gives each copy the data of the first one, so a sidecar next to
the second copy has no effect.

`python3 run-controls.py` repeats the import, see
[local testing](testing/LOCAL-TESTING.md#import-all-controls-into-darktable-and-digikam).
The screenshot is from the earlier check of the six-subject fixture on
31 December 2026.

![digiKam 8.6.0 with Óbidos selected, all four branches expanded and both fixture images rated four stars](assets/interop/digikam-tag-tree.png)

### Edit in digiKam and read again

On copies, the rating was changed from four to two stars in digiKam. Then ExifTool
and a new catalog read the files.

| Where digiKam writes | Embedded JPEG | JPEG with a sidecar |
|---|---|---|
| To the file only (default) | Two stars. All seven paths and keywords and the caption are unchanged | **The edit is lost.** digiKam writes two stars and all tags into the JPEG, and leaves four stars in the sidecar. A new catalog reads the sidecar |
| To the sidecar only | Not edited | Two stars. The JPEG is unchanged, byte for byte |

So with sidecars, open **Settings → Configure digiKam → Metadata → Sidecars** and
select **Write to sidecar files** with **Write to XMP sidecar only** before you edit. A later `faces apply` on the edited JPEG
added its keyword once and kept the two stars.

### The standalone tag XML

`pyimgtag export --format digikam` writes a `<digikam-tags>` file. **digiKam 8.6.0
cannot import it.** Its source code and its programs have no reader for such a
file. The Tag Manager can only read tags from images, write tags to images, and
wipe them. The export has correct XML and the same branches as the XMP in the
photos, also in `TagsList`, the field that digiKam reads. Tests check both. Use `--hierarchical-keywords` to move the tree to
digiKam.

### Query the catalog by hand

Open the test database with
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

[The results](testing/VM-RESULTS.md) cover darktable 5.0.1 on Linux and 5.8.0 on
macOS. Both give the same answer for all seven controls.

- All seven paths and four stars arrive from the JPEG and from both sidecar names.
- **The separate flat `Óbidos` is missing for the embedded JPEG.** darktable takes
  the flat keywords of a JPEG from IPTC only, and pyimgtag does not write added
  leaves there. The nested Óbidos path is assigned, so the photo is under
  **Places → Portugal → Leiria → Óbidos**.
- `photo.xmp` gives all seven flat names. `photo.jpg.xmp` gives none.
- darktable 5.8.0 imports the caption only with
  `plugins/lighttable/metadata/description_flag=4`. 5.0.1 does it by default.

The strict check still fails on the missing keyword. It has no exception.

### Should the leaves go to IPTC too?

Not by default. This is an evaluation for a possible option, and nothing was
changed. With `--hierarchical-keywords` the added leaves (a city, a bare person or
event name) go to `XMP-dc:Subject` only. A test copy with Óbidos in IPTC showed all
seven flat names in darktable on both systems.

| Question | Finding |
|---|---|
| Who gains? | darktable users who filter embedded JPEGs by the flat name. digiKam, Bridge and darktable with `photo.xmp` have the leaf already |
| Privacy | IPTC already has `person:Alice` and `Event/Trip`, because these are flat keywords. New would be the city and the bare names. The place would then stay readable in one more field, also after somebody removes the GPS data |
| Length | IPTC allows 64 bytes, not letters: 32 Cyrillic or accented letters, 21 Chinese ones. XMP has no limit. pyimgtag cuts a longer keyword between letters, so the cut leaf is another name than the one in the tree |
| Duplicates | Two paths with one leaf give one keyword. Two long names that differ only after byte 64 become one. In merge mode the cut value must be removed and added, as the writer now does |
| Preview | `run --dry-run --verbose` lists the added leaves as `XMP subjects`. It would need the same line for IPTC, after the cut to 64 bytes |

If it is wanted: a separate option that is off by default, needs
`--hierarchical-keywords`, works for the formats `auto` and `iptc` only, can leave
out places and people, and lists the new names in the preview. Windows XP keywords
stay as they are. The option is done when the strict darktable check passes with
the output of the real writer.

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

This check covers XMP only. For the separate export file, see
[the standalone tag XML](#the-standalone-tag-xml).
