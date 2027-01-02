# pyimgtag · roadmap for local feature testing

**Start with the metadata readers.** Reproduce the JPEG discrepancy across Linux and macOS, rerun digiKam on the new output, and establish what each reader should display. Keep application compatibility separate from basic file validity. Then exercise the entire product on disposable data.

[Feature checklist](FEATURE-COVERAGE.csv) · [Current VM evidence](VM-RESULTS.md) · [Local setup](LOCAL-TESTING.md)

Track progress in [#535](https://github.com/kurok/pyimgtag/issues/535). The phase links below lead to implementation checklists.

## Scope and estimate

The local source exposes 21 top-level commands. Counting nested actions in place of their groups gives **42 CLI actions**, alongside **14 web pages** and **14 MCP tools**. The checklist covers those 70 entries. The media, reader, installation and resilience cases below cut across multiple entries. The checklist measures workflow evidence separately from existing unit tests. It does not enumerate every flag combination or HTTP endpoint.

The estimate assumes one engineer, prepared Docker Desktop and Tart environments, and local access to the required fixtures and dependencies. Allow **15–22 working days** to build and run the core checks. Time to repair newly discovered defects, acquire unavailable test inputs, or obtain additional environments is separate.

| Phase | Effort | Work | Evidence needed to finish |
|---|---:|---|---|
| [0 · Reliable baseline](https://github.com/kurok/pyimgtag/issues/536) | 1–2 days | Preserve the current snapshot, make Linux report every photo and field, and capture results consistently across guests | Two fresh runs produce the same normalized results. A deliberate mismatch appears in the report without hiding later cases |
| [1 · Metadata and readers](https://github.com/kurok/pyimgtag/issues/537) | 3–4 days | Compare writers, formats and catalog imports. Decide whether to offer IPTC compatibility mode | Current JPEG and sidecar verified in darktable on both systems and in digiKam. Every discrepancy has a reproducer or an explicit blocker |
| [2 · Core workflows](https://github.com/kurok/pyimgtag/issues/538) | 4–6 days | Exercise CLI operations with a deterministic local backend, then cached real models. Cover media, search, cleanup and recovery | Every relevant CLI row has a successful case and an error or no-change check. Restart, repeat and undo preserve data |
| [3 · Web and integrations](https://github.com/kurok/pyimgtag/issues/539) | 4–5 days | Run browser suites, local API flows, MCP and a disposable Immich server | All 14 web destinations and 14 tools have results. Record platform-specific work still pending in phase 4 |
| [4 · Native apps and reliability](https://github.com/kurok/pyimgtag/issues/540) | 3–5 days | Check guest-only Apple Photos and Vision, package installation, migrations, resource limits and long runs | Verify the native workflows, restore from a known snapshot and save a local report listing any untested targets |
| [Conditional checks](https://github.com/kurok/pyimgtag/issues/541) | Separate estimate | Adobe, Windows, missing real models or proprietary RAW samples | Record each exact version and workflow independently. Keep inaccessible targets marked blocked |

## Phase 0 · Make the results trustworthy

**Done on 1 January 2027** for Linux, see [the results](VM-RESULTS.md#docker-desktop). The run reports every photo and field, and its [exit codes](LOCAL-TESTING.md#exit-codes) separate a broken harness from a reader that differs. Linux darktable still misses the flat Óbidos tag in the JPEG. The list below is the original plan.

1. Update `scripts/interop/qa/read-darktable.py` to collect per-file differences, print all rows, then fail once. Retain strict checks for all names, hierarchy, stars and caption. Confirm missing inputs and unexpected assignments appear explicitly.
2. Run both default and caption-enabled catalogs on Linux. Independently verify the macOS flag on Linux 5.0.1 before assuming identical behavior. Compare each output against a fixed expected manifest maintained independently of the writer.
3. Give each run its own source hashes, fixture hashes, tool versions, configuration, durations, status and evidence paths. Track the project test suite, browser suites, application imports and real-model checks separately. Record actual elapsed time before setting a time budget.
4. Keep source, executables, model files and original inputs read-only to the test processes where practical. Write results only in disposable catalogs, VM storage and the private local run directory. Use a fresh catalog for each reader comparison.

## Phase 1 · Resolve the tag discrepancy

**Done on 1 January 2027**, except for the open points below. See [the results](VM-RESULTS.md#all-seven-controls) and [the evaluation of an IPTC option](../interop-verification.md#should-the-leaves-go-to-iptc-too). The table below is the original plan.

- Still strict and failing: darktable shows no separate Óbidos for the embedded JPEG. It is a decision for the owner whether an option should write the leaves to IPTC.
- digiKam 8.6.0 has no importer for the `export --format digikam` file. So the check of CLI-29 was changed on 2 January 2027: the file must have the same branches as `XMP-digiKam:TagsList` in the photos, which digiKam does read.
- Real NEF, CR3 and ARW files passed on 2 January 2027, see [the results](VM-RESULTS.md#camera-raw-files). Bridge and Lightroom Classic are not tested.

The current fixture has two people, an event, an accented place, two direct tags and one controlled vocabulary tag. Its expected leaf set is `Alice Marques`, `Bo Nilsson`, `Portugal 2026`, `beach`, `castle`, `sunset` and `Óbidos`. Compare actual names and paths. A count of seven alone could hide a substituted word.

| Reader or check | Current evidence | Next test and acceptance |
|---|---|---|
| ExifTool | JPEG and XMP each carry seven XMP subjects, seven Lightroom paths and seven digiKam paths. JPEG has six IPTC keywords | Verify the exact sets, pipe versus slash separators, UTF-8, original dates, caption and 4/5 stars. Bare JPEG stays untagged |
| darktable 5.8.0 in Tart | Both imports have all paths and four stars. JPEG has six flat names. Standard sidecar has seven. The matched-IPTC copy has seven | Reuse all seven controls and the two clean CLI and GUI catalogs. With `plugins/lighttable/metadata/description_flag=4` require an exact caption. Preserve the default-setting result separately |
| darktable 5.0.1 in Docker | The JPEG lacks standalone Óbidos. Its nested path, stars and caption are intact. The standard sidecar matches in every field | Run both filenames for the sidecar and the IPTC controls |
| digiKam | Previous 8.6.0 import used the earlier six-subject fixture | Rerun the current JPEG and standard sidecar with compatible sidecar names. Require seven real nested paths, four stars and both photos under Óbidos. Compare the standalone tag XML with the tags in the photos, because digiKam has no importer for it |
| Bridge 2027 | Four stars visible on JPEG. Guest activation blocked with error 10000 | If an authorized offline-capable guest becomes available, inspect assigned keyword checkboxes, File Info and raw XMP. Record JPEG sidecars as a separate reader capability |
| Lightroom Classic | Pending | Use a fresh guest catalog, embedded JPEG and genuine proprietary RAW plus matching XMP. Verify assigned hierarchy, description, stars and reread. Keep a local screenshot and catalog evidence |

**Recommended product decision.** Preserve the current defaults for IPTC and Windows XP keywords. If flat JPEG parity is required, prototype an explicit opt-in to mirror permitted hierarchy leaves into IPTC where that namespace is enabled. Preview the added names first. Test accented names, existing tags, duplicate leaves, long UTF-8 values and location or person disclosure. A passing manually adjusted control is evidence for a candidate change. Only output from the real writer can qualify the implementation. Keep the current strict failure visible until the expected behavior is decided.

### Cross-cutting cases

| Area | Cases and checks |
|---|---|
| Writers and ordering | Exercise `run`, `faces apply` and `events apply` individually, in sequence and twice. Test merge and overwrite semantics, unrelated tags, previous pipe-delimited digiKam tags, explicit person and event prefixes and dry-run previews |
| Names and ratings | Missing and repeated place levels, identical leaves on different paths, label separators, non-Latin names, no score, 1–10 boundaries, existing ratings and description-only writes. No accidental new hierarchy level or duplicate assignment |
| File formats | Exercise JPEG, PNG, TIFF, HEIC and DNG direct writes where supported. Check WebP fallback, explicit sidecar-only mode, `auto`, `xmp`, `iptc` and `exif` namespace restrictions. Preserve unrelated metadata, decoded image content and capture dates |
| Proprietary RAW | Cover routing for all 14 declared sidecar-only extensions. Start real decoding with a local NEF, CR3 or ARW if available. Verify source hash, preview extraction, sidecar naming and reread. Flag missing real samples individually |
| Video and mixed folders | MP4, MOV, M4V, a paired Live Photo, corrupt or empty inputs, disabled video, custom extensions and missing FFmpeg. Check frame selection, dates, counters and no duplicate processing |
| Round trip | Import, change one keyword or rating on a disposable copy, write metadata through the reader, then inspect again. Check data retained through edits and conflicting sidecar names. Log unsupported operations by reader |

## Phases 2–4 · Test the product as a user would

Use the [70-row checklist](FEATURE-COVERAGE.csv) for detailed acceptance cases. Exercise these connected workflows in addition to isolated commands.

- **From input to edited library.** Preflight, scan, tag, judge, index, query, review, edit, export and reopen. Check DB rows against CLI JSON, exported files, the UI and MCP. Include custom prompts, localized text, vocabulary mapping, GPS, undated media and a partially processed batch.
- **From interruption to recovery.** Compare serial and parallel output on fixed responses. Stop halfway, resume, rerun unchanged files, then change one file. Verify no duplicate rows, correct model-call counts, watch stability and locks, and safe retry after transient errors. Test database upgrades on a copy and prove rollback from the backup.
- **From prediction to usable results.** Use a deterministic local mock to test logic. Separately score cached local Ollama, face recognition and semantic search on a labeled local set. Track tag precision and recall, mistaken identity matches and search recall at five results. Establish a baseline before selecting quality thresholds. Mark unavailable models blocked.
- **From cleanup preview to restore.** Use throwaway copies only. Verify review labels, stale records, dedup keeper selection, quarantine, undo and hash restoration. Simulate denied permissions, read-only output, insufficient storage in a capped volume and failed writes. Preserve the only good copy.
- **Browser and APIs.** Run `tests/e2e` and `tests/local` explicitly with the default pytest exclusions overridden and a seeded test DB. Check navigation, keyboard use, narrow screens, empty states and failed saves. Pair screenshots with assertions on persisted state. Verify each mutating route, local-only access rules and rejected operations. Keep screenshots and traces local.
- **Integrations.** Run MCP over local stdio in read-only and write-enabled modes. Compare all ten read tools and four opt-in writes. Use a disposable local Immich instance matching the project's 3.2.0 API fixture for dry run, ambiguous matches, apply and retry. Distinguish server results from simulated responses.
- **Native workflows.** Keep Apple Photos and Vision in Tart, using a disposable, unsynced test library. Check scan, append and overwrite, face names, OCR, album membership, denied permission and deletion failure handling. Test package installation from cached artifacts with minimal and optional dependencies. Use a separate Windows guest if available for filenames, console output, XP fields and service instructions.
- **Reliability.** Run small and larger seeded libraries with fixed hardware limits. Track wall time, images per minute, p95 latency, peak memory, disk growth and database integrity. Repeat representative runs three times, then run a multi-cycle watch test. Treat unexplained data loss, catalog corruption or writes outside the test directory as stop conditions.

## Local operating rules and completion

Use Docker Desktop for Linux and a dedicated Tart guest for macOS. Keep the working copy of the test harness and all runtime data outside Git. Use synthetic data or approved local samples. Never point tests at the host Photos library, production Immich, personal accounts or cloud model services. Use cached dependencies and models, local geocoding and map fixtures, and local substitutes for external APIs. Set `PYIMGTAG_NO_UPDATE_CHECK=1` and configure `PYIMGTAG_MAP_TILES` for local tiles. The standard Tart guest has shared networking and Docker setup can fetch packages. Require cached inputs and deny external traffic during offline runs. If a dependency is unavailable, record the blocker.

**Suggested cadence.** Run focused checks after a change. Run the default suite, browser smoke and relevant imports before accepting a local build. Run full native, model and scale checks after major changes or on demand. No scheduled jobs or remote workflows are required.

**Track the evidence.** The checklist starts at Planned for the proposed workflow checks. Use Passed, Failed, Blocked or Partial with a local evidence path and version. For multiple environments, duplicate a row per environment while retaining the original ID. A mock pass covers the simulated contract only. Track real-service verification separately. Report passed, failed, blocked and unrun counts together. An untested reader remains visible even if every offline check passes.
