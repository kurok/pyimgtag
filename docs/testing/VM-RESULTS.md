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
| 14 proprietary RAW extensions | **Text files with a RAW extension** | Sidecar, source unchanged. This proves the routing only. Real camera files are still to be tested, see [#541](https://github.com/kurok/pyimgtag/issues/541) |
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
