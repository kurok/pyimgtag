# pyimgtag 357 · local import results

[All seven controls](#all-seven-controls) in darktable and digiKam: 1 January 2027. Earlier macOS check: 31 December 2026, in the Tart guest `pyimgtag-357` running macOS 27.2 (26B123). Linux: 1 January 2027, in Docker Desktop on arm64.

**The seven paths and four-star rating survive both macOS imports.** The JPEG still lacks a separate flat Óbidos tag in darktable. Adding just that keyword to the JPEG's IPTC list fixed the discrepancy in a test copy. The standard `photo.xmp` pairing already works with the current writer.

## All seven controls

1 January 2027, on the output of the current writer. Linux is darktable 5.0.1 and digiKam 8.6.0 in Docker on arm64. macOS is darktable 5.8.0 in a clone of the Tart guest (macOS 27.2), with the network denied to the application. Every catalog was new, and all input hashes matched after each import.

**darktable gives the same answer on both systems.** Flat names out of 7, separate Óbidos, and the nested Óbidos path:

| Input | Paths | Flat names | Separate Óbidos | Óbidos path | Stars |
|---|---:|---:|---|---|---:|
| Current embedded JPEG | 7 | 6 | **No** | Yes | 4 |
| Bare JPEG + `photo.xmp` | 7 | 7 | Yes | Yes | 4 |
| Óbidos added to IPTC | 7 | 7 | Yes | Yes | 4 |
| No IPTC block | 7 | 0 | No | Yes | 4 |
| Bare JPEG + `photo.jpg.xmp` | 7 | 0 | No | Yes | 4 |
| Previous six-subject JPEG | 7 | 6 | No | Yes | 4 |
| Bare JPEG alone | 0 | 0 | No | No | 1, darktable's default |

**Caption.** With `description_flag=4`, all six tagged inputs have the exact caption on both systems. Without a setting, 5.0.1 imports it too, and 5.8.0 imports none. On macOS the values 1, 2 and 8 import none either. The setting changes nothing else.

**digiKam 8.6.0 matches for every input.** All six tagged inputs have seven paths, four stars and the caption. The bare JPEG has nothing. IPTC makes no difference here. `photo.jpg.xmp` was read with compatible filenames off, and the other inputs with them on. Selecting Óbidos shows both fixture photos. See also [editing in digiKam](../interop-verification.md#edit-in-digikam-and-read-again) and [the standalone tag XML](../interop-verification.md#the-standalone-tag-xml).

[`run-controls.py`](LOCAL-TESTING.md#import-all-controls-into-darktable-and-digikam) repeats the Linux part. The macOS part used `darktable-cli` and the same `read-darktable.py` in the guest. Its `darktable.app` is the copy from the earlier check. `codesign` reports it as ad-hoc signed with one missing resource link (`Contents/share`), so the signature does not prove where it comes from. The graphical application was not opened again.

## Formats and writers

The tests in `tests/workflows/test_metadata_*.py` run the real CLI and read the files with ExifTool. They pass in Docker with ExifTool 13.25 and FFmpeg 7.1.6. They also pass in a macOS 27.2 guest with ExifTool 13.55 and FFmpeg 9.0.2. Some FFmpeg versions cannot read the HEIC file. The comparison of its picture is then skipped.

| Input | Real or synthetic | Result |
|---|---|---|
| JPEG, PNG, TIFF, HEIC | Real files with synthetic pictures | Written in the file. Dates, other metadata and decoded pixels are unchanged. ExifTool stores no IPTC in HEIC |
| DNG | A TIFF with DNG tags, not a camera file | Same |
| WebP | Real file, synthetic picture | Sidecar. The photo is unchanged, byte for byte |
| 14 proprietary RAW extensions | **Text files with a RAW extension** | Sidecar, source unchanged. This proves the routing only. Real NEF, CR3 and ARW files passed later, see [camera RAW files](#camera-raw-files) |
| MP4, MOV, M4V | Real H.264 clips of a test pattern | Sidecar, clip unchanged |
| Live Photo | A JPEG or HEIC with a MOV of the same name, not from an iPhone | The still is written once. The clip is left out |
| Damaged, empty and renamed files | Synthetic | Reported, unchanged, and no sidecar |
| No FFmpeg | Not run on Windows | Clips are left out with a warning. Photos are written |

## macOS darktable 5.8.0

The desktop application and CLI each used a new catalog, cache and private copies. Both produced these results with `--conf plugins/lighttable/metadata/description_flag=4`. The checks compared exact stored names and the full caption text in SQLite. All original input hashes matched after import.

| Input | Paths out of 7 | Flat names out of 7 | Standalone Óbidos | Óbidos path | Stars | Caption |
|---|---:|---:|---|---|---:|---|
| Current embedded JPEG | 7 | 6 | No | Yes | 4 | Yes |
| Bare JPEG + photo.xmp | 7 | 7 | Yes | Yes | 4 | Yes |
| Test copy with Óbidos added to IPTC | 7 | 7 | Yes | Yes | 4 | Yes |
| Test copy without the IPTC block | 7 | 0 | No | Yes | 4 | Yes |
| Bare JPEG + photo.jpg.xmp | 7 | 0 | No | Yes | 4 | Yes |
| Previous six-subject JPEG | 7 | 6 | No | Yes | 4 | Yes |
| Bare JPEG alone | 0 | 0 | No | No | 1 | No |

The untagged photo picked up darktable's default one star. A full path here means an exact match to the stored hierarchy, including `Places|Portugal|Leiria|Óbidos`. Flat names count assignments of the seven expected words without a parent. The control JPEGs retain the same XMP and compressed image data as the current JPEG. These controls isolate IPTC as the source of the difference for this reader. No change to the project's IPTC output was made during this check.

**Caption checks.** On clean catalogs the initial desktop editor was blank and the CLI catalog contained no description. Separate CLI runs tested the default and values 1, 2, 4 and 8 for `plugins/lighttable/metadata/description_flag`. Only 4 imported the exact caption for the embedded, standard sidecar and matched-IPTC cases. The final desktop run confirmed the caption in the editor and database. All six tagged cases matched the caption with this setting. The flag applied only to the test processes. The desktop showed a transient error naming `config/library.db` as an input file. Both desktop runs wrote readable databases with all seven image rows.

## Docker Desktop

1 January 2027, commit `eb0eacc`, Debian 13 on arm64, Python 3.12.16, ExifTool 13.25, FFmpeg 7.1.6 and darktable 5.0.1. The check containers had no network and read-only inputs. Two questions have separate answers here.

**Does the harness work? Yes.**

- Two complete runs exited with code 1 and wrote byte-identical normalized results, SHA-256 `a8f6f4c66b58c01320e515ee61f6a77aa64d34d5ecb270cc5031b2dcf54839d7`. Both reused the same dependency images. They took under a minute each.
- All eight project checks passed. The default suite passed 3,964 tests with none failed or skipped. The focused run passed 168 of the same tests. The browser and screenshot suites were not part of this run.
- A manifest with one wrong path for the first photo also exited with code 1. It listed the missing and the unexpected path, and every row after it was complete in both catalogs.
- A build that was broken on purpose exited with code 2. An interrupted run left no container, and `--status` then exited with code 3. These two checks and the one with the wrong path ran on commit `215f54b`.

**Does darktable 5.0.1 show what we expect? Not for the JPEG.** This is the reason for exit code 1. It stays strict, with no exception in the manifest.

| Input | Catalog | Paths out of 7 | Flat names out of 7 | Missing | Stars | Caption |
|---|---|---:|---:|---|---:|---|
| Current embedded JPEG | Default | 7 | 6 | Óbidos | 4 | Yes |
| Bare JPEG + photo.xmp | Default | 7 | 7 | None | 4 | Yes |
| Current embedded JPEG | `description_flag=4` | 7 | 6 | Óbidos | 4 | Yes |
| Bare JPEG + photo.xmp | `description_flag=4` | 7 | 7 | None | 4 | Yes |

Neither catalog had unexpected or repeated names or files. The only extra tag was darktable's own `darktable|format|jpg`.

**Effect of `description_flag`.** Each value had its own new catalog, and the count is the number of photos with the exact caption.

| Version | Default | 1 | 2 | 4 | 8 |
|---|---|---|---|---|---|
| 5.0.1 on Linux | 2 of 2. It saves 4 as its default | 0 of 2 | 0 of 2 | 2 of 2 | 0 of 2 |
| 5.8.0 on macOS, 31 December 2026 | None | None | None | All tagged cases | None |

So the setting means the same in both versions, and only the default differs. The flag changed nothing else on Linux. The JPEG misses the flat Óbidos tag with every value, so the run lists it five times.

An earlier run on 31 December 2026 stopped at the first missing name and could not report the sidecar or the caption. The version of `read-darktable.py` that was committed afterwards could not open the tag database at all, because of a missing `f` prefix. Its FAIL said nothing about darktable.

## Adobe and other readers

The guest verified the copied Adobe Bridge 2027 app signature and opened both thumbnails. Four stars appeared on the embedded JPEG. Bridge then required online subscription verification and returned error 10000. The app was closed without connecting to Adobe, signing in or starting a trial. Keyword assignments and sidecar handling in this guest remain unverified. No Lightroom Classic import was run here. An optional Spotlight diagnostic terminated with an exception, so it supplies no keyword evidence.

## Evidence and repeatability

Follow [the setup guide](LOCAL-TESTING.md) to generate a fresh test set. The macOS results were transcribed from the guest's SQLite reports. The six-subject control in this run came from the previous writer. The reusable script creates an equivalent control from the current JPEG. Compare assignments across runs, since generated files may have different timestamps and hashes.

The Linux runs of 1 January 2027 produced the same bytes for the three generated files.

| Original synthetic input | SHA-256 |
|---|---|
| `pyimgtag-interop-embedded.jpg` | `232b0d0d643efdf1ea9f81c3420c7759a7e73e8f14a8fbf0f7b9af446e7ab099` |
| `pyimgtag-interop-sidecar.jpg` | `ad63aedd04b30615169553974bf27b06287351050ad82c04ee01ade003643e75` |
| `pyimgtag-interop-sidecar.xmp` | `f0c190924f6d5def6e733638bfe3e71052e95b84b44c65d1303331e5a62e2e5d` |
| `baseline.jpg` | `4c967092d0435384ed47b4e74e720e9258324a4b49cc987efc13d039593e7fcf` |
| `matched-iptc.jpg` | `5d25dac12bdb2c4a7b5c1b343638feecc575e11666bc4e9257b730fb16d280b4` |
| `no-iptc.jpg` | `0d054789c61afda0b3590ce894990a0db7b52f8d32bd169fcffec5fd4780db35` |

**Compatibility decision.** For readers that require standalone JPEG keywords, consider including the same safe leaf names in both XMP and IPTC when hierarchy export is enabled. Confirm the intended scope first, since this would expose additional place names to IPTC readers. The seven-name IPTC copy is diagnostic only.

## Library workflows with real models

1 January 2027, Docker Desktop on arm64, Python 3.12, CPU only. The deterministic tests for these commands are in `tests/workflows/`; this section holds what only a real model can show. Reproduce it with `scripts/workflows/model_quality.py`, whose docstring names the commands and holds the labels. The set is small, so read the numbers as a check that the commands work with the real models, not as a benchmark.

The images ship inside scikit-image 0.26.0, scikit-learn 1.10.0, matplotlib 3.11.2 and the face_recognition 1.3.0 source distribution. No other data was downloaded, and no personal photo was used.

Licences, as those packages state them:

- scikit-image: 14 of the images are public domain, CC0 or without known copyright restrictions (astronaut, brick, camera, cat, clock, coffee, coins, grass, gravel, horse, Hubble deep field, rocket, handwriting and retina). It states no licence for the checkerboard, moon, page and motorcycle images.
- scikit-learn: both photos are CC BY 2.0, `china.jpg` by the Flickr user danielbuechele and `flower.jpg` by vultilion.
- matplotlib states no licence for its two sample images.
- face_recognition is MIT licensed as a whole and states no licence for its individual test photos.

The images were used only for this local measurement, and none is stored in the repository.

### Faces with real models

dlib 20.0.1, face_recognition 1.4.4 and face_recognition_models 0.3.0. The set has 17 face photos of four people and 19 other images. Only six of the face photos are different photographs: three of one person and one of each of the others. The rest are mirrored, turned, darkened or cropped copies, which are easy to match.

| Check | Result |
|---|---:|
| Face photos with their face found | 17 of 17 |
| False detections in face photos (parts of one spacesuit, in two copies) | 2 |
| False detections in the 19 other images | 0 |
| Pairs of the same person clustered together | 28 of 28 |
| The three pairs between different photographs | 3 of 3 |
| Clusters that mix two people | 0 |
| Extra clusters made of the two false detections | 1 |
| Faces of the two referenced people named correctly | 7 of 7 |
| Faces given a wrong name | 0 |

`faces review` counts matched the database. A `match-references` preview changed no row. A second scan skipped all 36 files. How often two different people get one name is measured [with a labelled set](#face-grouping-with-a-labelled-set).

The same numbers came out with `face_recognition_models` uninstalled, which makes the product download the four model files from their pinned commit into an empty home directory. With that package uninstalled and no network, `faces scan` ended with the download message and its reason, and created no database. The download path also found a face with face_recognition 1.3.0.

### Face grouping with a labelled set

2 January 2027, on a Mac (arm64): dlib 20.0.1, face_recognition 1.4.4, scikit-learn 1.10.0, default `--eps 0.5` and `--min-samples 2`. 47 different NASA photos of 13 people, labelled from the NASA record and not from the face. Some are decades apart, in a helmet or in profile. Scott and Mark Kelly are identical twins.

| Check | `balanced` (default) | `fast` |
|---|---:|---:|
| Photos with the person's face found | 38 of 47 | 39 of 47 |
| Detections that are not a face | 4 | 5 |
| Of these, put in a group | 0 | 2 |
| Pairs of one person in one group | 41 of 41 | 39 of 44 |
| Pairs of two unrelated people in one group | 0 of 650 | 0 of 685 |
| Pairs of the two twins in one group | **12 of 12** | **12 of 12** |

- **Unrelated people stay apart**, with little room: the closest pair (Sullivan and Ride) is 0.519 apart. `--eps 0.52` joins them at `balanced`, 0.55 at both.
- **The twins become one person.** A smaller `--eps` does not help: at 0.35 they still share a group and only 23 of 41 pairs of one person stay together. At 0.3 nobody is mixed, but 6 of 41 pairs are left.
- **Missed faces** are in profile, upside down, in a helmet or in the dark.

**Names.** `match-references` got one portrait per person. With the portraits also in the library, it named 11 of 12 groups, all correctly. It left the twins without a name, because both names were about equally close. With the portraits outside the library, 16 of 25 faces got the right name, 6 got none, and the three of Scott Kelly got the name of his twin.

This is a small set of mostly well-lit photos, so the numbers do not predict an error rate for a family library. Children are not in it.

NASA photos are [generally not subject to copyright](https://www.nasa.gov/nasa-brand-center/images-and-media/) in the United States, and no record used here has a copyright note. Source: NASA. The photos are not in this repository. Each ID opens at `https://images.nasa.gov/details/<ID>`:

| Person | NASA IDs |
|---|---|
| Scott Kelly | `S96-14778`, `S99-05705`, `s118e09128`, `iss025e007363`, `NHQ201907080003` |
| Mark Kelly | `iss004e5008`, `jsc2005e20603`, `S121E05434`, `s124e005418`, `s134e005608` |
| Sally Ride | `S83-35783`, `S84-37256`, `41g-90028` |
| Mae Jemison | `s87-45893`, `S92-40463`, `STS047-37-003` |
| Charles Bolden | `S86-37233`, `S91-49083`, `200907290001HQ`, `201102090001HQ` |
| Kathryn Sullivan | `s84-37982`, `S84-44219`, `s31-11-033` |
| Ellen Ochoa | `s94-40061`, `s96e5153`, `s110e5010`, `jsc2014e037863` |
| Leland Melvin | `jsc2007e036047`, `s129e006558`, `s129e007130`, `201101060002HQ` |
| Peggy Whitson | `JSC2001-03044`, `S111E5122`, `iss005e12244`, `iss005e13706` |
| Sunita Williams | `jsc2005e02663`, `s116e05860`, `iss015e10616`, `iss015e11152` |
| Victor Glover | `jsc2018e067775_alt`, `NHQ202009150002` |
| Bill Nelson | `s85-43440`, `NHQ202105170001` |
| Kate Rubins | `jsc2010e008396`, `iss048e041862`, `jsc2024e033762`, `jsc2024e035654` |

### Search with the real CLIP model

The pinned CLIP ViT-B/32 files with onnxruntime 1.32.0 and tokenizers 1.0.1, no network. 23 images, one text query written for each of 22 of them.

| Check | Result |
|---|---:|
| Target ranked first | 22 of 22 |
| Target in the first five | 22 of 22 |
| `--similar-to` returns the other half of a stereo pair first | 2 of 2 |
| Index built in two steps equals a clean build | Yes |
| Files embedded by a run with nothing new | 0 |

For the motorcycle query either half of the stereo pair counts as the target. `--min-similarity 0.99` returned nothing. An empty index, an unknown example image and a missing model each ended with exit status 1 and a message. Text search needed the tokenizers 1.0 fix of issue #539: without it every query ended in `AttributeError`.

### Tags and event names with gemma4

Ollama 0.40.26 with `gemma4:e4b` (ID `dc35e8d9c606`) in a container on CPU. The 22 images were tagged with a strict vocabulary of the 41 labelled words, so every answer is either on the label list of its image or not.

| Check | Result |
|---|---:|
| Images answered | 22 of 22 |
| Recall: required tags given | 42 of 44 (95.5%) |
| Precision: given tags that are on the image's label list | 64 of 87 (73.6%) |
| Images with every required tag | 20 of 22 |

The `tags` step tagged the images. Its scoring then stopped on a fault in the script, so the scores and the naming check come from the `rescore` step, run on the database that `tags` had filled.

The misses were `clock` on a motion-blurred clock, which the model read as a night sky, and `document` on a printed page. Of the 23 tags that were not on a label list, 7 were `pattern` and 9 were space words (`stars`, `galaxy`, `space`). The lists were not changed after seeing the answers.

`events name` asked the model through a recording proxy in the script. Both requests held one message with only `role` and `content`, the larger of them 680 bytes, so no image was sent. The two events without a name got one from the model, the event renamed by hand kept its name through a second run and a new detection, and `--fallback-only` sent no request.

## Native macOS in a Tart guest

1 January 2027, macOS 27.2 with Photos 12.0 in a virtual Mac (`VirtualMac2,1`), Python 3.12.16. The library was new, without iCloud or an Apple account, and held only images made for the test and the face photos named [above](#library-workflows-with-real-models). Only the tagging model was a stand-in. Reproduce it with [`scripts/native/check.py`](LOCAL-TESTING.md#native-macos-checks).

19 scenarios checked 178 claims and all held. The four `edit` scenarios ran on commit `9e2c6b5`, after which only this page changed. 13 others ran on `923ddcf`, before the last changes to the delete script and the Edit page. `import-people` and `no-screen` ran on an earlier version of this change. One scenario cannot be completed in the guest and was finished on a physical Mac, see [Vision](#names-from-a-people-page). No scenario changed or removed an original file in the library package, by SHA-256. Photos itself keeps the file of a deleted photo while it is in Recently Deleted.

### Write into Photos and press Ctrl-C

`run --write-back` replaced the keywords, title and description of the photos of one day and of no other photo. Names with accents, quotes and backslashes arrived unchanged. `append` kept a keyword set by hand and added each new one once.

Ctrl-C was pressed in a real terminal while `osascript` waited for Photos to start: once and twice with one job, and once with two. Each time the photo being written was complete, no `osascript` was left, every photo that the database called done had its keywords, and the next run did the rest.

### Albums for events

`events apply --photos-albums` made one album for each event, added to an album made by hand without taking anything out, and changed nothing when repeated. A dry run made no album. Two events of one name got two albums, also when the names differ only in case. Before the fix, their photos were mixed in one.

### Delete on the Edit page

| Check | Result |
|---|---|
| A dialog is open in Photos, as a sheet | All 3 deletes refused, all photos and rows kept |
| A dialog of Photos in a window of its own | Refused, photo kept |
| The cursor is in the title field of the Info panel, with half a title typed | Refused, photo and text kept |
| Finder is brought to the front again and again, with a file selected | All 3 refused. The file, all photos and rows kept. Later all 3 deleted |
| Photos asks about another photo than the marked one | Answered with Cancel, photo kept. Checked with that part of the script alone |
| Another photo is marked after the page was loaded | 409, nothing started |
| Retry, with the Info panel open and the first-delete explanation | 3 of 3 deleted, no dialog left open |
| Second job or prune while one runs | `job_already_running` |
| Automation refused | `automation_denied`, photo and row kept |
| Accessibility refused | `accessibility_denied`, photo and row kept |
| Drift check | Told a live photo, a file unknown to Photos and a lost file apart. The prune removed the lost one only |
| A marked file in a folder, with the name of another photo in Photos | Left out as `not_in_photos_library`. The photo, the file and its row kept. The page counted it before the start |
| A marked original of another library | `photo_not_in_library`. Nothing deleted, file and row kept |
| The same, when Photos has a photo whose file name is that id | `photo_not_in_library`. That photo kept |
| A marked original in a copy of the library package | **Deleted in the open library**: a copy has the same ids. The page names the copy. The file in the copy stayed |
| A marked original of the open library, together with the first two of these | Deleted, and no other photo went |

pyimgtag presses the *Delete Photo* item in the menu of Photos through Accessibility. It finds the item by its shortcut. By hand, the same press also worked with Photos in German. Photos disables the item while another app is in front or a dialog is open, but not while a text field is in use, so pyimgtag checks that itself.

With the version before the fix, the page reported 3 of 3 as deleted in the first case and removed the rows, while Photos still had all three photos. A later version deleted them, but looked for the file name: in the case with a file in a folder it deleted the other photo of that name.

### Open in Photos

The button on `/review` selected the right one of two photos and brought Photos to the front. A file that Photos does not have gave `photo_not_in_library`.

### People from Photos

Two people were named by hand in five photos. `faces import-photos` read the names with osxphotos and matched each to the right face, also in a group photo with both. A third person and a photo without a name stayed unmatched. A repeat changed nothing. With Automation refused and without osxphotos it exited 1 and made no person. With `--library` and a missing path, a package without a library or an empty value it exited 1 too, with and without osxphotos, although Photos was open and answered. Before the fix it took the open library instead and exited 0.

Photos 12 does not show its people to AppleScript, so the import needs the `[photos-db]` extra there.

### Names from a People page

1 January 2027. Vision fails at the accurate level that pyimgtag asks for in this guest, for every program: a few lines of Swift get `nilError`. `capture-names` then exits 1 and names nobody. So the page came from the guest, and a physical Mac with macOS 27.3.1 read it.

**Real:** the People page of Photos 12.0, captured in the guest, window only, 1200 × 720 pixels without Retina. Also Vision at its accurate level, the face models and the command line. **Drawn:** the faces. They are pictures by `tests/local/people_page.py`, imported into Photos and named there by hand. This says nothing about how well photos of real people match.

| Real page | Result |
|---|---|
| Three named people, two zoom levels | All three names read. The preview changed nothing. At one zoom level, `--apply` named both groups correctly, and nobody for the third person, who is in no photo. A repeat changed nothing |
| The same with `--threshold 0.0001 --apply` | Nobody named |
| Six tiles, with `Inês Gonçalves`, `Óscar Peña` and `Юрій Шевченко` | All six read exactly, with and without `--languages` |
| The same, one person without a name, two zoom levels | That person got no name. At the larger zoom the last row was cut off and gave none either |
| One person under two names | Not applied, because the names are equally close |

**Found and fixed.** Photos 12 prints no text on a tile without a name, and *Finding People* below the last row. On this real page the version before took "Finding People - ©" for the name of the person without one. On drawn pages `--apply` wrote that text, or the name of a pet in another tile, to the whole group.

With a name painted out of a capture, in all 80 combinations of three captures, every other name was still read and no face got a wrong one.

`tests/test_people_page_layouts.py` checks computed layouts: zoom levels, window widths, named and unnamed people, pets, missed faces and a cut-off last row. `tests/local/test_capture_names.py` repeats the whole command on drawn pages, see [the setup guide](LOCAL-TESTING.md#real-services-and-models).

**Limits.**
- A wrong name is still possible. It did not happen on these captures, where the face boxes are up to 10 % of a tile off the middle and the largest tile is 170 points wide. It also did not happen in 80,000 computed pages with boxes up to 5 % off. Of 40,000 more with boxes up to 8 % off, one took "Finding People" for a name. Up to 12 % off it was 22 of 40,000, all with tiles of 290 points or more and no name in the last row. Up to 16 % off it was 60 of 40,000, from 240 points; at 420 points some faces got the name of another tile. In these pages a face box took up 0.63 to 0.76 of the width of its tile, as on the captures. With a larger box, on tiles of about 220 points or more without any name in the last row, "Finding People" can be taken for a name even when the faces are in their usual place.
- "Finding People" can also be taken for a name when a screenshot has other text right below it, for example from another window. Look at the preview before `--apply`.
- A name that is in doubt is left out. This is a name that could belong to two faces, or the only text near the last row when "Finding People" was not read and the text is not where the other names are or not close to the face.
- On drawn pages Vision sometimes lost an accent in small text, such as `Oscar Peña` or `Zoë Angström`. `--languages` made no difference on this macOS.
- The face detector can miss a face, as it did with the drawn ones at some sizes. That person then gets no name.
- No page had a group of people, and no page was captured and read by one `--live` call.

Without the Screen Recording permission, `--live` exited 1, named the permission and kept no picture.

### Trash

`dedup resolve --delete --yes` moved the smaller copy to the macOS Trash, byte for byte. Without `--yes`, and without the `[dedup]` extra, it refused and touched nothing.

### Drift and a detached volume

`cleanup-drift` asked the real Photos and told a deleted photo from a lost file. Each `--prune` option removed only its own kind. With a disk image detached, all its rows were kept. Attached again, only the row of the missing file went. With Automation refused it said that the lookup was degraded and removed nothing.

### Watch as a launchd service

The installed agent tagged a photo that was there and a new one, each once. launchd started it again after `SIGKILL`, and it took over the old lock. It also started by itself after a restart of the guest. A second install was refused without `--force`. The uninstall removed the agent and ended the process. Before the fix, a relative `--input-dir` made the service fail on every poll.

### Without the optional parts

With no extra installed and no ExifTool, `run` worked. `run --write-exif`, `faces scan`, `faces capture-names` and `review` exited with an error that names what is missing, and changed no photo.

## Dashboard with a real model

1 January 2027, on a macOS host: Python 3.12, headless Chromium, and `gemma4:e4b` (ID `dc35e8d9c606`) in an Ollama container on CPU. `tests/e2e/workflows/test_web_dashboard_real_model.py` passed both of its tests in under three minutes. A run of four synthetic pictures was paused, resumed, stopped and started again, with the expected counters and database rows. A refused action was shown after another run. It runs only when `PYIMGTAG_E2E_OLLAMA_URL` names a server.

## Conditional targets

These checks need something that the other runs do not have, see [#541](https://github.com/kurok/pyimgtag/issues/541). The state is that of 2 January 2027.

| Target | State | Prerequisite | Affected workflow | Next step |
|---|---|---|---|---|
| Adobe Bridge | Blocked | A licensed copy that runs offline in a disposable guest | Keywords, File Info and raw XMP of the embedded JPEG and of both sidecar names | With a licence, repeat the three inputs and look at the assigned checkboxes, File Info and the XMP |
| Adobe Lightroom Classic | Blocked | A licensed copy | Import of the JPEG and of a camera RAW file with its XMP: seven paths including Óbidos, caption, four stars, reread | With a licence, import both into a fresh catalog and save a screenshot without personal data for [#357](https://github.com/kurok/pyimgtag/issues/357) |
| Camera RAW files | [Passed for NEF, CR3 and ARW](#camera-raw-files) | Copies of the other types whose licence allows this use | Decoding, preview, sidecar name, source hash, round trip | Put more files in one folder and run `tests/local/test_raw_samples.py` as its docstring says |
| Windows | [Passed on a hosted runner](#windows-on-a-hosted-runner) | A hosted runner: a manual workflow run | Installation from a wheel, non-ASCII names, console output, XP keywords, `watch`, the scheduled task recipe | Look at a visible console window and at a start at logon on a real Windows machine |
| Face identification | [Measured on 47 photos](#face-grouping-with-a-labelled-set) | A larger set for an error rate | How often two people get one name | Decide whether one group for identical twins is an accepted limit |

### Camera RAW files

2 January 2027, in Linux on arm64 (`python:3.12-slim`): Python 3.12.16, ExifTool 13.25, rawpy 0.28.0 with LibRaw 0.22.2. `tests/local/test_raw_samples.py` passed for all three files.

| File | Camera | Embedded preview | rawpy |
|---|---|---|---|
| `Canon-EOS-R.CR3` | Canon EOS R | 6720 × 4480 | 6742 × 4498 |
| `Nikon-Z6III.NEF` | Nikon Z6III | 6048 × 4032 | 6064 × 4040 |
| `Sony-a7III.ARW` | Sony a7 III | 1616 × 1080 | 6024 × 4024 |

For each file, the model stand-in got a picture of at least 320 pixels. The tags and the description went to `<name>.xmp`, and the camera file kept its SHA-256. A second run called no model and left the sidecar alone. A rating added with ExifTool survived a new tagging run.

The files come from [revelraw-sample-raw-files](https://github.com/tellodaniel/revelraw-sample-raw-files), release v1, and matched the checksums published there. That project states CC0 for all of them. The archive it names as the source, raw.pixls.us, did not answer, so its licence entries were not checked. The files are not in this repository.

**Not covered:** a real model, macOS and Windows, the other 11 sidecar-only types, and compressed variants of the same three types.

The Windows checks also run in Linux, where those that need Windows are skipped. That says nothing about Windows.

### Windows on a hosted runner

1 January 2027, a GitHub `windows-latest` runner, Python 3.12.10 and 3.14.11, commit `54a949b`, with a stand-in model. All 11 checks passed in both, and none was skipped. A wheel built on the runner was installed. Files with Cyrillic, accented and Japanese names were tagged and found. Redirected output was UTF-8 under the code pages 437, 850 and 1252. Windows Explorer showed the XP keywords of a copy that had EXIF only. `watch` tagged, refused a second one, stopped from the dashboard and started again after a kill. The printed `Register-ScheduledTask` line created the task in Windows PowerShell 5.1 and in PowerShell 7, with a space in the path of Python and a space, `&` and `’` in the path of the photos. The task held the whole command, and `schtasks /Run` started it and it tagged a photo, once for each shell.

Not covered: what a visible console window shows, a start of the task at logon, and a path with `%` in a stored task.

An earlier run at commit `4730572` checked the `schtasks` recipe of that time in Windows PowerShell 5.1 only and passed. PowerShell 7 split that line at the space of a path, which the test suite showed. So the recipe changed, and the script now uses both shells.
