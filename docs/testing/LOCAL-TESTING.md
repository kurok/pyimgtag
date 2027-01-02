# Local testing for pyimgtag

Use Docker Desktop for Linux and a separate Tart macOS guest for native applications. The scripts in `scripts/interop/` are templates. Run a **private copy outside Git** so that all test photos, app bundles, catalogs, disks and logs stay local. Keep the guest and test libraries separate from personal accounts. The scripts do not upload results or install applications on the host.

[Recorded baseline](VM-RESULTS.md) · [Testing roadmap](TEST-ROADMAP.md) · [Reader checklist](../interop-verification.md)

## Prepare a private workspace

From the root of the pyimgtag checkout, use zsh on an Apple silicon Mac with Docker Desktop, Python 3 and Git. Start Docker Desktop and wait for its engine to be ready. Tart is only needed for the guest.

```zsh
umask 077
repo=$(git rev-parse --show-toplevel)
lab=$(mktemp -d "$HOME/pyimgtag-lab.XXXXXXXX")
cp -R "$repo/scripts/interop/." "$lab/"
cd "$lab"
printf 'Test directory %s\nCheckout %s\n' "$lab" "$repo"
./Linux.command "$repo"
```

Save both paths for future shells. Run subsequent host commands in the test directory. The first run builds two images and takes a few minutes. Today it ends with exit code 1, because darktable does not show the flat Óbidos tag of the JPEG. That is a real reader difference, tracked in [#537](https://github.com/kurok/pyimgtag/issues/537), and it stays an error until it is resolved. See [exit codes](#exit-codes).

## Development loop

Edit code in the local Git worktree. For a fresh test run without opening a macOS desktop, run the following command in the local VM directory.

```zsh
./Linux.command "$repo"
```

This refreshes the snapshot, reuses the dependency images and runs every check again. Check results are never cached. Pass the checkout root explicitly unless it is the sibling directory named `pyimgtag`. The plain `Start.command` tests the existing snapshot. Run one job at a time in a test directory, because a refresh replaces the snapshot.

The scripts in the test directory must be the ones of the checkout. If `scripts/interop/` changed, copy it again with the `cp -R` command above. A run with other scripts exits with code 2.

For an untracked test file, run `git add -N FILE` in the checkout first. Or copy it into the matching path under `qa/project/` after refreshing, then run `python3 run-linux.py`. The next refresh replaces the snapshot. Review `snapshot.txt` for the captured revision and SHA-256 values. The file list uses the Git index, while the contents come from disk. A commit ID alone does not identify local edits. Previous input copies live under `history/`.

| Location | Purpose |
|---|---|
| `qa/project/` | Disposable source copy used by Docker |
| `run-linux.py` | Builds the images, runs the containers and saves the report |
| `qa/Dockerfile` and `qa/checks.sh` | Python 3.12, ExifTool, FFmpeg, focused and default tests, Ruff, mypy and Bandit |
| `qa/Photos.dockerfile` and `qa/darktable.sh` | Linux darktable CLI imports of the generated fixtures, one new catalog per setting |
| `qa/read-darktable.py` | Compares a catalog with the manifest, file by file |
| `qa/expected.json` | The expected names, paths, rating and caption, typed by hand |
| `run-controls.py` | Imports all control photos into darktable and digiKam, see [below](#import-all-controls-into-darktable-and-digikam) |
| `qa/Digikam.dockerfile`, `qa/digikam.sh` and `qa/read-digikam.py` | digiKam in Docker, and the comparison of its catalog |
| `logs/` | One directory per run |
| `share/control/` | Generated six-subject baseline and synthetic IPTC comparison files |
| `share/updated/` | Fixture from the newest run. Empty if that run produced none |
| `share/apps/` | Locally staged application archives, if requested |
| `tart/vms/` | Clean base and working macOS disks |

The image builds download the dependencies. The check containers then run with `--network none`, a read-only root file system and read-only mounts of the source, photos and manifest. They can write only to their own results directory and to a temporary file system, and they are removed afterwards. The focused tests also use pytest-socket. The default pytest suite excludes the separate browser and screenshot suites in `tests/e2e` and `tests/local`. No personal photo catalog or host home directory is mounted. Docker keeps the two images, tagged `pyimgtag-interop:suite` and `pyimgtag-interop:readers`, and the Mac retains the reports. Set `PYIMGTAG_LAB_PREFIX` to use another name for the images and containers. Tart provides shared networking to the guest. The guest launch scripts use a process sandbox to deny direct network access to the test applications. This leaves the VM's network settings unchanged.

## Read the results

The command prints every check, every file in both darktable catalogs and a verdict. The same data is in the run directory under `logs/`.

| File | Content |
|---|---|
| `report.json` | Outcome, source and fixture hashes, versions, configuration, duration of each stage and check |
| `normalized.json` | Outcomes only: checks, failed and skipped test names, [workflow evidence](#link-a-test-to-the-checklist) and the stored fields of every photo. No times or local paths |
| `source.sha256` | SHA-256 of every file that was tested |
| `suite/` | Log of each check, JUnit files, versions and the generated photos |
| `readers/` | darktable import log, text and JSON for each catalog |

### Exit codes

| Code | Meaning |
|---:|---|
| 0 | Every check passed and every graded catalog matched the manifest |
| 1 | **The harness worked, and a result differs.** A project check failed, a test was skipped, or a reader does not show what the manifest expects. All later rows are still in the report. The image has every tool, so a skipped test is not normal there |
| 2 | **The harness broke.** An image build, a container, a check or an import could not run or left no result, the scripts differ from the tested source, or something unexpected happened. Do not use the run as evidence |
| 3 | `--status` only: the newest run does not describe the checkout. There is no run, it is unfinished or damaged, the checkout changed, or the run used other scripts or another manifest |

`Linux.command` and `Start.command` also exit with 2 if they fail before the run starts.

Before you quote a result, ask whether it still describes the checkout:

```zsh
./Linux.command --status "$repo"
```

### Sample output

Shortened and without local paths. This is the known Linux result, exit code 1.

```text
suite ...
  fixture: passed (0 s)
  ...
  full: passed (45 s)
    3900 passed, 0 failed, 0 skipped
readers ...

darktable 5.0.1, default catalog, description_flag=default, 4
pyimgtag-interop-embedded.jpg: DIFFERS
    subjects: ["Alice Marques", "Bo Nilsson", "Portugal 2026", "beach", "castle", "sunset"]
    rating: 4
    caption: "pyimgtag interop fixture: sunset over the castle at Obidos"
  ! subjects: {"missing": ["Óbidos"]}
pyimgtag-interop-sidecar.jpg: MATCHES
    ...

Effect of description_flag in darktable 5.0.1
  default (default, 4): 2 of 2 exact captions
  caption (4): 2 of 2 exact captions
  flag-1 (1): 0 of 2 exact captions
  flag-2 (2): 0 of 2 exact captions
  flag-8 (8): 0 of 2 exact captions

DIFFERS  darktable 5.0.1, default catalog: pyimgtag-interop-embedded.jpg differs in subjects
DIFFERS  darktable 5.0.1, caption catalog: pyimgtag-interop-embedded.jpg differs in subjects
DIFFERS  darktable 5.0.1, flag-1 catalog: pyimgtag-interop-embedded.jpg differs in subjects
DIFFERS  darktable 5.0.1, flag-2 catalog: pyimgtag-interop-embedded.jpg differs in subjects
DIFFERS  darktable 5.0.1, flag-8 catalog: pyimgtag-interop-embedded.jpg differs in subjects
The harness worked. The results above differ from what is expected.
```

There are five catalogs: darktable's default, one with the caption import enabled (`description_flag=4`), and one each for the values 1, 2 and 8. The caption must match in the first two. In the other three it is only counted, to record what the flag does. All other fields must match in every catalog. The reader reports missing, unexpected and repeated names and files, and compares the rating and the exact caption. Tags that start with `darktable|` are its own and are listed without a grade.

The `metadata` check is a dump of the ExifTool fields in `suite/metadata.log`. The exact comparison of those fields is in `tests/test_interop_fixture.py`, which runs in `focus` and `full`.

### Check the harness itself

Two runs of one source must give the same normalized bytes:

```zsh
./Linux.command "$repo"; ./Linux.command "$repo"
runs=(logs/*(/On))
cmp $runs[1]/normalized.json $runs[2]/normalized.json && echo identical
```

A wrong value must be reported without hiding the rows after it. Use a changed copy of the manifest. The run says that it used another manifest, and `--status` exits with 3 for it.

```zsh
sed '1,/"Tags|castle"/s/"Tags|castle"/"Tags|injected"/' qa/expected.json > wrong.json
python3 run-linux.py --expected "$PWD/wrong.json"; echo "exit $?"
```

The first file then lists `Tags|injected` as missing and `Tags|castle` as unexpected, and the second file still matches. If you change the fixture on purpose, edit `qa/expected.json` by hand. `tests/test_interop_reader.py` fails until the writer and the manifest agree.

Guest logs of `Start.command` include `tart.log`, `resize.log`, `guest-version.txt` and `guest-disk.txt` when available. A missing guest-agent response may mean the guest lacks the Tart agent. Check the VM window as well.

### Import all controls into darktable and digiKam

After a `Linux.command` run in the same directory:

```zsh
python3 run-controls.py
```

It makes the control photos with `Prepare-controls.py` and imports them into two new darktable catalogs (default and caption import) and three new digiKam catalogs. The first run builds the digiKam image, which takes a few minutes. The exit codes are those [above](#exit-codes). Every tagged control must show the seven flat names in darktable, so the run ends with exit code 1 today. [The results](VM-RESULTS.md#all-seven-controls) say which differences are known.

Each run has its own directory below `reader-logs/` with `report.json`, `normalized.json`, the catalogs as text and JSON, and a screenshot of digiKam. digiKam runs under Xvfb. `qa/digikam.sh` adds the photo folder to its new database, because digiKam offers that only in a dialog. The three copies of the bare JPEG have a catalog each, because digiKam gives byte-identical photos the same tags.

## Link a test to the checklist

A test names the row of [the feature checklist](FEATURE-COVERAGE.csv) that it covers. Put it in `tests/workflows/`. These tests belong to the default suite, so they need no network and must pass on Linux, macOS and Windows. The marker also works in the browser suites `tests/e2e/` and `tests/local/`, which you run separately.

```python
@pytest.mark.workflow("CLI-04", case="success", kind="real")
def test_status_totals_match_the_rows_in_text_and_json(tmp_path): ...
```

- `case` is `success` for the acceptance check of the row, or `safety` for its failure or safety check.
- `kind` is `real`, or `simulated` if a stand-in such as `fake_ollama` or a patched function replaces something the row is about. A simulated pass covers that contract only.
- Use the marker more than once if a test covers several rows. `pytest.param(..., marks=...)` works too. A wrong ID, case or kind stops the run.
- Start the real CLI or dashboard with the helpers in `tests/e2e_support.py`. They move the home directory into `tmp_path`.

To write the outcomes per row, name a file. This works with and without xdist, and two runs of one tree give the same bytes.

```zsh
PYIMGTAG_WORKFLOW_REPORT=workflows.json python -m pytest tests/workflows -q
```

Each row has a `summary` with the worst outcome per kind and case: `passed`, `failed`, `skipped`, `xfailed` or `missing`. Skipped tests keep their reason. If `exit_status` is not 0 or `unattributed_failures` is not empty, the run is not evidence. The Docker run saves the same data in `suite/workflows.json` and `normalized.json`.

You do not need to change `HOME`. `tests/conftest.py` gives every test process a temporary home directory, so the suite does not read or write your `~/.cache/pyimgtag`. It also refuses model downloads and turns the update check off. It also blocks both ways to Apple Photos in the test process, `osascript` and the `photoscript` package, so a test does not start the Photos app, or read or change your library. That does not cover `pyimgtag` commands that a test starts as a separate process: give those a `PATH` without `osascript`, or replace the Photos call. A test that needs cached models can get them from a directory that you name in `PYIMGTAG_SEARCH_MODEL_DIR` or `PYIMGTAG_FACE_MODEL_DIR`.

**Update the checklist** by hand after a real run. `tests/test_workflow_evidence.py` checks the file. A Passed row cites both cases in `Run evidence`, separated by semicolons. Each reference is a test function whose marker has the same ID, case and kind, without a `[parameter]` suffix, or a heading in a document below `docs/`. The checker reads the source code, so write the marker values as plain strings. It does not know whether the test passed.

```text
success (real): tests/workflows/test_x.py::test_a; safety (simulated): docs/testing/VM-RESULTS.md#section
```

A Blocked row names the missing prerequisite in `Notes`. For another environment, add a row with the same ID and a different `Target environment`.

## Real services and models

These checks need more than the default suite has. They live in `tests/local` and skip without their prerequisite.

**immich.** One command starts a disposable immich 3.2.0 server with Docker Compose, from the compose file of that release, runs `tests/local/test_immich_server.py` and removes the containers and volumes. Run it from the checkout in an environment with `.[dev]`. It downloads the compose file and the images, and it listens on a loopback port only. The machine learning service is not started.

```zsh
python scripts/workflows/immich_live.py
```

**Semantic search through MCP.** `tests/local/test_mcp_search_models.py` needs the `[search]` extra and a folder with the CLIP model files, for example a copy of `~/.cache/pyimgtag/search_models`.

```zsh
PYIMGTAG_SEARCH_MODEL_DIR=/path/to/copy python -m pytest tests/local/test_mcp_search_models.py --override-ini='addopts='
```

**Names from a People page.** `tests/local/test_capture_names.py` needs a physical Mac and the `[face]` and `[ocr]` extras. Vision cannot read at its accurate level in a virtual Mac, so the tests skip there. They draw the faces and the page, never use `--live`, and refuse to start `osascript`, so they do not reach your Photos library.

```zsh
python -m pytest tests/local/test_capture_names.py --override-ini='addopts='
```

## Browser workflows

`tests/e2e/workflows/` drives the web pages in headless Chromium. Each test seeds its own small library with real image files, starts its own dashboard on a free port and refuses every request that would leave the computer. The tests need no running server and can run in parallel. The other files in `tests/e2e/` need one and share it: see `scripts/test-smoke-local.sh`.

On a Mac, the `/edit` page asks the real Apple Photos library about the photos in the database, and the smoke tests open it. `scripts/test-smoke-local.sh` therefore starts the dashboard without `osascript` on its `PATH`. Do the same if you start a server for these tests yourself, or point them at a server only on a computer without a Photos library of your own.

```zsh
pip install -e '.[review,e2e]'
python -m playwright install chromium
python -m pytest tests/e2e/workflows --override-ini='addopts=' -n 4
```

| Variable | Effect |
|---|---|
| `PYIMGTAG_E2E_SEARCH_MODEL_DIR` | A directory with the CLIP search files. Without it, and without the `[search]` extra, the test with the real model is skipped |
| `PYIMGTAG_E2E_ARTIFACTS` | Where to save screenshots and traces. The default is `tests/e2e/artifacts/` |
| `PYIMGTAG_E2E_KEEP=1` | Keep the screenshot and trace of passing tests too |

The child processes get a `PATH` without `osascript` and a home directory of their own, so a run on a Mac does not reach the Photos library.

## Packages, upgrades, limits and recovery

`scripts/workflows/reliability.py` checks the installable package in Docker. It needs Docker Desktop, [uv](https://docs.astral.sh/uv/) and a private folder outside the checkout. Start with `build`, which is the only step that uses the network. The other steps run in containers with `--network none`, as your own user, that see only the scripts, the built packages and their results. `build` deletes `pkg/dist` and `pkg/wheelhouse` in the lab only if it made them, and `limits` refuses a Docker volume of its name that exists already.

```zsh
python3 scripts/workflows/reliability.py --lab "$lab" build
python3 scripts/workflows/reliability.py --lab "$lab" packages upgrade limits watch
```

| Step | What it does | Limits |
|---|---|---|
| `build` | Builds the sdist and the wheel, collects every dependency and two old releases as wheels (dlib is compiled, which takes a few minutes), and builds the test image. `uv build` on the host and `docker build` run without limits | 6 CPUs, 12 GB for the wheels |
| `packages` | Installs the wheel plain and with each extra, and the sdist, each into a new environment. Starts the entry points, the dashboard and the MCP server, uses what each extra adds, and reads the message of every command whose extra is missing | 6 CPUs, 12 GB |
| `upgrade` | Writes databases with the released 0.29.2 and 0.30.1, upgrades a copy in place with pip and goes back. Kills a 100,000 row upgrade at fixed moments and after delays, and fills the disk during it | 4 CPUs, 4 GB |
| `limits` | Tags 200 and 2,000 generated photos three times each and records time, latency per photo, memory and disk use. Then fills the disk in the middle of a run | 2 CPUs, 1 GB, 256 MB of disk for the state |
| `watch` | Follows `watch` for 600 cycles while photos appear, change and go, with one restart | 2 CPUs, 1 GB |

Each step after `build` writes `results/<step>.json` in the lab and exits with 1 if a check failed. `--search-models DIR` names a folder with the CLIP files, for example a copy of `~/.cache/pyimgtag/search_models`: without it `packages` does not try semantic search. `--keep-wheels` lets `build` reuse the collected wheels. `--prefix` names the containers, the image and the volume. The containers and the volume are removed at the end of each step. The test image stays: remove it with `docker image rm <prefix>-img`.

Read the numbers with care. The model is a stand-in that answers at once, so the times are those of pyimgtag alone. A run with a real model takes as long as the model does. The load of the computer is written next to each measurement: compare runs only if it was low and about the same.

Not covered by these steps: macOS and Windows installs, x86 processors, the Apple extras (they install nothing on Linux), decoding a RAW photo, and face recognition on a picture with a face.

### Results of 1 January 2027

Docker Desktop 29.9.3 on an Apple silicon Mac (linux/arm64), Python 3.12.16, ExifTool 13.25, FFmpeg 7.1.6, on builds of the `test/540-packaging-reliability` branch after 0.30.1. The installation, upgrade, limit and recovery cases have no row in the checklist, so they are recorded here.

| Case | Result |
|---|---|
| Install from cached artifacts without network | Passed: plain, each of the 12 extras and the sdist. 164 checks with `--search-models`, 156 without it, which leaves out semantic search. All 47 subcommands answer `--help`, the dashboard serves its 14 pages through all three entry points, and the MCP server lists 10 tools, or 14 with writes |
| Dependencies a user gets | pip ignores the Pillow pin in `pyproject.toml`, which only uv reads. The wheel asks for `Pillow>=12.3` and got 13.0.0, which does not have the fix for CVE-2026-137940. pyimgtag does not use `ImageMath`, where that crash is |
| Upgrade from 0.29.2 (schema 12) and 0.30.1 (schema 19) | Passed. Every table keeps its row count, no photo goes to the model again, the original file is untouched and the restored database opens with the old release. There is no migration from 0.30.1: the schema is the same |
| Upgrade killed | Passed after a fix, at 5 fixed moments and after 12 delays, on 100,000 rows: the database was whole every time, old or new, and the one backup held the old data |
| Several processes opening one database | Passed after a fix, on macOS, outside Docker: 4 and 8 processes at once, 100 rounds each for a new database and for schemas 0, 12 and 17. The test suite forces the orders that lost the backup before |
| Disk full during the upgrade | Passed after a fix: with 0.5 to 1.3 times the size of the database free the upgrade stops with a message, leaves the database as it was and finishes once there is room. With 1.6 times it goes through |
| Disk full during a run | Passed with `-j 1` and `-j 4`: a message, a sound database, and the same command finishes the library. Photos whose answers were not yet stored go to the model again, 1 with `-j 1` and 7 with `-j 4` |
| `watch` | Passed: 604 cycles, 127 pictures, each sent to the model once across a restart. Resident memory stayed at 58 to 59 MiB and 4 files stayed open |

The limits runs, with 2 CPUs, 1 GB of memory and JPEGs of 1600 x 1200 pixels. The one minute load of the Mac was between 3 and 5 during these runs, after a busier quarter of an hour, so small differences mean nothing:

| Library, three runs each | Wall time | Photos per second | p95 per photo | Peak memory of pyimgtag | Database | Peak disk of the state |
|---|---:|---:|---:|---:|---:|---:|
| 200 photos | 12.7 to 12.9 s | 15.5 to 15.7 | 67 to 68 ms | 92 to 93 MiB | 0.2 MB | 4.4 MB |
| 2,000 photos | 124 to 130 s | 15.4 to 16.1 | 70 to 77 ms | 93 to 96 MiB | 0.9 MB | 5.0 MB |

Memory does not grow with the library. The container as a whole reached its 1 GB limit on the large one, which is the file cache of the 639 MB of photos; nothing was killed. A second run over an unchanged library took 0.3 s and called the model for no photo.

Open:

- A process killed while it copies the database leaves `<db>.bak-tmp-*` files behind. No later run removes them, because another process could be writing one.
- Releases up to 0.29.2 do not refuse a database of a newer schema. Restore the backup before you go back to one of them.
- macOS and Windows installs, x86 processors, RAW decoding and face recognition on a picture with a face are not covered.

## How to create or replace the macOS VM

Create a clean base and a dedicated working guest in the private test directory. Use a local Apple silicon Mac with Tart, Docker Desktop, Git and Python 3. The scripts look for Homebrew Tart at `/opt/homebrew/bin/tart` and the Docker CLI at `$HOME/.docker/bin/docker` before trying PATH. The local setup used Tart 2.41.1.

Always point Tart at the private VM directory first. These exports apply only to the current shell.

```zsh
cd "$lab"
export TART_HOME="$PWD/tart" TART_NO_AUTO_PRUNE=1
tart list
```

**For a new base only**, choose one of these options. Keep the base free of accounts and photo libraries.

- To create a clean guest from Apple installation media, use `tart create base-357 --from-ipsw latest --disk-size 100`. Start it with `tart run --no-clipboard --no-audio --no-usb-accessories base-357`, complete setup with a local test account, then shut it down. The Tart guest agent is optional for visual checks.
- To reproduce the prebuilt test base used here, the cached Cirrus Labs reference is `ghcr.io/cirruslabs/macos-golden-gate-base@sha256:4859ea9483a1f6e377301f23a5243798044266a373fc36635e9dcd045e09292f`. Use `tart clone <reference> base-357` with that full reference if starting from scratch. This may download a large image. For account-based testing, prefer a clean Apple installation or a trusted, secured guest. Avoid signing in with personal credentials on a stock image with default credentials.

**For a fresh working copy**, shut down the existing guest from the guest Apple menu. Confirm that it is stopped. If replacing it, keep the old copy with `tart rename pyimgtag-357 "pyimgtag-357-saved-$(date +%Y%m%d-%H%M%S)"`. Then run the following commands.

```zsh
tart clone base-357 pyimgtag-357
tart set pyimgtag-357 --cpu 4 --memory 16384 --display 1536x960px --no-display-refit
tart get pyimgtag-357
```

The launcher disables clipboard, audio and USB accessory sharing. The only shared folder is `share/`, mounted read-only. Copy the desired fixture directory into a new writable directory **inside the guest** before an application creates sidecars or a catalog. Use a new directory for each version to avoid stale cached metadata.

## Launch the guest and refresh fixtures

Run these host commands with the checkout path in `$repo`. Keep the window open until the guest shuts down.

```zsh
cd "$lab"
./Refresh.command "$repo"
./Start.command
```

- `Refresh.command` makes a local snapshot of tracked files from the specified checkout. It includes local edits and omits untracked files. It does not stage, commit or push anything.
- `Start.command` uses the dedicated `pyimgtag-357` guest, reuses it if running, and launches the Docker job. It requests a 100 GB virtual disk when starting a stopped guest. Check the actual capacity in the guest before installing software.
- Open the directory printed at startup under `logs/`. The Docker build and guest boot are independent. Check both even when one fails. `Start.command` exits with the code of the Linux run after the guest has shut down. An open Tart window alone does not confirm a successful test run.

If the command reports denied Docker access or unavailable virtualization in a restricted workspace, run the local launcher in your regular macOS Terminal. No Docker socket permission changes, root access on the host or changes to Gatekeeper are required.

## Prepare controls and application copies

In another host terminal, set `lab` to the saved test directory. After a successful **fixture** stage has populated `share/updated/`, run the following commands from the local VM directory. The Linux application check can fail even when the fixture stage succeeded.

```zsh
cd "$lab"
python3 Prepare-controls.py
```

The control generator accepts the synthetic six-keyword IPTC layout only. It preserves the original and produces a copy with Óbidos added to IPTC, a copy with the IPTC block removed, and a hash to prevent reuse with a different JPEG. If the fixture layout changes, update the controls before comparing it. The generator also recreates the earlier six-subject control by replacing the city entry in the XMP subject list with whitespace. This copy has the earlier semantics and a different file hash.

For a **new guest** or updated local app installation, use only trusted local bundles you may run in this environment. For darktable, run `./Prepare-apps.command` on the host. Use `./Prepare-apps.command --with-bridge` for both applications. The script archives the installed bundles from `/Applications` and preserves internal links that can fail when copied directly over the shared mount. It excludes user preferences, personal libraries and account files. This step needs roughly 5 GiB for both archives. The guest unpacks staged archives when you run `Verify.command`. After verifying the guest copies you can remove just `share/apps/darktable.tar` and `share/apps/Bridge.tar`. Future runs can reuse the existing guest copies. If the Bridge viewer files differ from the latest fixture, stage the Bridge archive again and run `Verify.command` first.

## Repeat the macOS test in the running VM

Use Finder **inside the Tart window** and open **My Shared Files → pyimgtag**. If a new file is missing, go back one directory and then forward.

1. Double-click `Verify.command`. It checks the fixture hash, copies the test files and runs darktable-cli with a new database. Look for seven rows and **Input checksums OK**. The output shows differences, so a successful script exit alone does not mean every tag matched.
2. For a separate GUI run, open `Desktop.command`. Dismiss the welcome panel, wait for all seven photos and check **metadata editor** and **tagging** in lighttable. Close darktable to print the SQLite report. The command uses a fresh `desktop.*` directory inside the most recent completed test.
3. Optionally open `Caption.command` to compare the default description setting with values 4, 1, 2 and 8 in independent catalogs. The two regular checks use `--conf plugins/lighttable/metadata/description_flag=4`, verified for darktable 5.8.0. This setting affects the test process.
4. `Bridge.command` checks that the viewer copies match the shared files, verifies the guest app signature and starts the app with direct networking denied. If Adobe returns error 10000, select **Quit Bridge**. Record the keyword test as blocked. Keep personal credentials out of this guest.

Reports stay in the guest under `~/Desktop/pyimgtag.*/`. Look for `report.txt`, `tags.txt`, `checksums.log` and `import.log`. The `paths` and `flat` columns count matching expected names. `tree` is the exact Óbidos path and `city` is the separate flat tag. A value of 1 in `caption` confirms an exact match. The untagged control should have no paths, flat tags or caption.

## Native macOS checks

`scripts/native/check.py` tests the parts that only macOS has: Apple Photos through the real `osascript`, the Trash, launchd, Vision and detached volumes. It changes the Photos library and deletes photos in it. **Run it in a disposable guest only.** It stops on a Mac that is not virtual, and when the library has a photo that it did not import. pytest never collects it.

Use a clone of the working guest, without an Apple account, and delete the clone afterwards. Copy the checkout into the guest, then install the tools and three environments there:

```zsh
brew install uv exiftool ffmpeg cmake libpng jpeg-turbo
export CMAKE_PREFIX_PATH=/opt/homebrew   # dlib does not build without it
for name in all face bare; do uv venv --python 3.12 ~/env-$name; done
uv pip install --python ~/env-all/bin/python -e '.[all,dev]'
uv pip install --python ~/env-face/bin/python -e '.[face]'
uv pip install --python ~/env-bare/bin/python -e .
export PYIMGTAG_FACE_PYTHON=~/env-face/bin/python PYIMGTAG_MINIMAL_PYTHON=~/env-bare/bin/python
~/env-all/bin/python scripts/native/check.py --list
~/env-all/bin/python scripts/native/check.py --out native.json write-back ctrl-c albums edit
```

The first run asks whether the terminal may control Photos and System Events. `drift` and the scenarios that begin with `edit` also need the Accessibility permission. Answer on the screen of the guest. Do not use the guest while the checks run: they press keys and menu items in Photos.

| Scenario | Needs |
|---|---|
| `write-back`, `ctrl-c`, `albums`, `other-library`, `open-in-photos`, `trash`, `volume`, `service` | Nothing more |
| `edit`, `edit-left-out`, `edit-ids`, `edit-busy-mac`, `drift` | Accessibility |
| `missing-parts` | The two smaller environments and `PYIMGTAG_FACES` |
| `capture-names` | `PYIMGTAG_FACES`, a folder with `native-alice-1.jpg`, `native-alice-2.jpg`, at least two photos of a second person as `native-bo-N.jpg` and one of a third as `native-stranger-1.jpg` |
| `import-people` | Those photos and a `native-group-1.jpg` with Alice on the left and Bo on the right, imported into Photos. Name the faces `Alice Marques` and `Bo Nilsson` by hand: open a photo, then **Info**, then **Add Faces**. Leave one photo of Bo without a name |
| `denied` | `PYIMGTAG_MINIMAL_PYTHON`, and Automation refused. Run `tccutil reset AppleEvents` and answer **Don't Allow** |
| `no-accessibility`, `no-screen` | A terminal without Accessibility and Screen Recording |

Exit code 0 means that every claim holds, 1 that one does not, 2 that this is not a virtual Mac, and 3 that the guest lacks something. [The results](VM-RESULTS.md#native-macos-in-a-tart-guest) say what was seen.

## Check the photo applications

Inside the guest, look in **Finder → My Shared Files → pyimgtag** or under `/Volumes/My Shared Files`. Use `updated/` from the latest successful run. The launcher does not install applications, sign in or start a trial. For local-only testing, use the guest scripts above and leave online activation pending.

| Check | Expected result |
|---|---|
| Embedded JPEG | Four stars, the fixture description, seven assigned names and seven paths |
| JPEG paired with the XMP | The JPEG itself is bare. Readers that support this pairing should obtain metadata from the sidecar |
| Bridge | Open **Window → Workspace → Keywords**. Confirm **Places → Portugal → Leiria → Óbidos** is checked. Compare **File → File Info → Basic** with **Raw Data** |
| darktable | Check the two images in a clean catalog. The Linux run reports every field of both images and compares them with the manifest |
| digiKam | In the guest, enable sidecar reading and compatible sidecar filenames under **Settings → Configure digiKam → Metadata → Sidecars**. Import a fresh copy. Selecting Óbidos should return both images |
| Lightroom Classic | Only with an available license, use a test catalog and **File → Import Photos and Video → Add**. Check the embedded JPEG. For sidecars, pair the XMP with a disposable supported proprietary RAW under the same base name |

In a separate earlier check outside the VM, Bridge 17.0.2 showed six assigned keywords for the baseline and seven for the control. Both JPEG sidecar names were ignored in that check. Treat the new writer output as a separate test. A raw XMP list alone does not establish a checked keyword tree. A Bridge result does not verify Lightroom Classic.

The expected flat names are Alice Marques, Bo Nilsson, Portugal 2026, beach, castle, sunset and Óbidos. The hierarchy contains the following paths in Lightroom notation. digiKam uses slashes between levels.

```text
Events|Portugal 2026
People|Alice Marques
People|Bo Nilsson
Places|Portugal|Leiria|Óbidos
Tags|Nature|Coast|beach
Tags|castle
Tags|sunset
```

Record the application version, fixture hash, observed assignments and rating under the local run directory. Keep any screenshots there too. When finished, shut down the guest and check `tart list` with the private `TART_HOME` still set. Keep signed-in guest disks private. No VM files or reports belong in Git.

## References

- [Tart quick start](https://tart.run/quick-start/) and [Tart guest agent](https://tart.run/blog/2025/06/01/bridging-the-gaps-with-the-tart-guest-agent/)
- [Apple macOS virtualization](https://developer.apple.com/documentation/virtualization/installing-macos-on-a-virtual-machine)
- [Docker Desktop virtual machine manager](https://docs.docker.com/desktop/features/vmm/)
- [Adobe guidance for virtualized environments](https://helpx.adobe.com/business/enterprise/get-help/general-troubleshooting/technical-support-boundaries-virtualized-server-based.html)
