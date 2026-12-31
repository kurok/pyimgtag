# pyimgtag 357 · local import results

31 December 2026 · Docker Desktop on Linux arm64 and the Tart guest `pyimgtag-357` running macOS 27.2 (26B123).

**The seven paths and four-star rating survive both macOS imports.** The JPEG still lacks a separate flat Óbidos tag in darktable. Adding just that keyword to the JPEG's IPTC list fixed the discrepancy in a test copy. The standard `photo.xmp` pairing already works with the current writer.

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

This baseline used the application and Python test files committed in `c43dede`. It predates packaging the reusable test scripts. The build used Debian 13.7, Python 3.12.16 and ExifTool 13.25. Check stages ran with networking disabled. Dependency installation used Docker's build network.

- The default suite passed 3,827 tests and 22 subtests with five warnings. The focused run passed 168 tests. It overlaps the default suite. Browser and separate local suites were excluded.
- All eight primary checks passed, including Ruff lint and format, mypy and Bandit.
- ExifTool output shows seven Lightroom paths, seven slash-delimited digiKam paths, seven flat XMP subjects, the description and four stars in the JPEG and standalone XMP. The embedded IPTC list contains six names. The companion JPEG itself is bare.
- The separate Linux darktable 5.0.1 check **failed** on the missing standalone Óbidos in the JPEG. It had all seven paths and four stars. Both files were exported, but the first assertion stopped the check before it reported the sidecar or caption.

## Adobe and other readers

The guest verified the copied Adobe Bridge 2027 app signature and opened both thumbnails. Four stars appeared on the embedded JPEG. Bridge then required online subscription verification and returned error 10000. The app was closed without connecting to Adobe, signing in or starting a trial. Keyword assignments and sidecar handling in this guest remain unverified. No Lightroom Classic or updated digiKam import was run here. An optional Spotlight diagnostic terminated with an exception, so it supplies no keyword evidence.

## Evidence and repeatability

Follow [the setup guide](LOCAL-TESTING.md) to generate a fresh test set. The macOS results were transcribed from the guest's SQLite reports. The six-subject control in this run came from the previous writer. The reusable script creates an equivalent control from the current JPEG. Compare assignments across runs, since generated files may have different timestamps and hashes.

| Original synthetic input | SHA-256 for this run |
|---|---|
| `pyimgtag-interop-embedded.jpg` | `232b0d0d643efdf1ea9f81c3420c7759a7e73e8f14a8fbf0f7b9af446e7ab099` |
| `pyimgtag-interop-sidecar.jpg` | `ad63aedd04b30615169553974bf27b06287351050ad82c04ee01ade003643e75` |
| `pyimgtag-interop-sidecar.xmp` | `f0c190924f6d5def6e733638bfe3e71052e95b84b44c65d1303331e5a62e2e5d` |
| `baseline.jpg` | `4c967092d0435384ed47b4e74e720e9258324a4b49cc987efc13d039593e7fcf` |
| `matched-iptc.jpg` | `5d25dac12bdb2c4a7b5c1b343638feecc575e11666bc4e9257b730fb16d280b4` |
| `no-iptc.jpg` | `0d054789c61afda0b3590ce894990a0db7b52f8d32bd169fcffec5fd4780db35` |

**Compatibility decision.** For readers that require standalone JPEG keywords, consider including the same safe leaf names in both XMP and IPTC when hierarchy export is enabled. Confirm the intended scope first, since this would expose additional place names to IPTC readers. The seven-name IPTC copy is diagnostic only.
