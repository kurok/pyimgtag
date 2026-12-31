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

Save both paths for future shells. Run subsequent host commands in the test directory. A nonzero Linux exit is expected if a reader fails a strict assertion. Check the individual reports before using the generated fixture. The initial Linux darktable check failed on the missing standalone city tag. This is tracked in [#536](https://github.com/kurok/pyimgtag/issues/536) and [#537](https://github.com/kurok/pyimgtag/issues/537).

## Development loop

Edit code in the local Git worktree. For a fresh test run without opening a macOS desktop, run the following command in the local VM directory.

```zsh
./Linux.command "$repo"
```

This refreshes the snapshot, reuses dependency layers and forces the check stages to run. Pass the checkout root explicitly unless it is the sibling directory named `pyimgtag`. The plain `Start.command` uses the existing snapshot and may reuse previously cached results. Run one job at a time.

For an untracked test file, copy it into the matching path under `qa/project/` after refreshing, then use `./Start.command`. The next refresh replaces the snapshot. Review `snapshot.txt` for the captured revision and SHA-256 values. The file list uses the Git index, while the contents come from disk. A commit ID alone does not identify local edits. Previous input copies live under `history/`.

| Location | Purpose |
|---|---|
| `qa/project/` | Disposable source copy used by Docker |
| `qa/Dockerfile` and `qa/checks.sh` | Python 3.12, ExifTool, FFmpeg, focused and default tests, Ruff, mypy and Bandit |
| `qa/Photos.dockerfile` | Linux darktable CLI import and SQLite checks using the generated fixtures |
| `share/control/` | Generated six-subject baseline and synthetic IPTC comparison files |
| `share/updated/` | Last successfully generated fixture, which may be older than a failed run |
| `share/apps/` | Locally staged application archives, if requested |
| `tart/vms/` | Clean base and working macOS disks |

The Linux build downloads dependencies before running its checks with `--network=none`. The focused tests also use pytest-socket. The default pytest suite excludes the separate browser and screenshot suites in `tests/e2e` and `tests/local`. No personal photo catalog or host home directory is mounted. Docker caches local layers and the Mac retains the reports. Tart provides shared networking to the guest. The guest launch scripts use a process sandbox to deny direct network access to the test applications. This leaves the VM's network settings unchanged.

## Read the results

Use the newest timestamped run directory. A successful Docker build means that the logs were exported. Individual checks can still fail.

```zsh
cd "$lab"
runs=(logs/*(/Nom))
if (( ${#runs} )); then
  run=$runs[1]
  echo "$run"
  cat "$run/linux/status.txt"
  tail -n 4 "$run/linux/focus.log" "$run/linux/full.log"
  cat "$run/import/darktable.status"
fi
```

Look for eight PASS lines covering fixture, metadata, focus, lint, format, mypy, bandit and full. Review the pytest summaries for skips or warnings. Inspect `linux/metadata.log` for the actual fields and `import/darktable.log` for catalog entries. Check `build.log` or `photos-build.log` if the status files are absent. Guest logs include `tart.log`, `resize.log`, `guest-version.txt` and `guest-disk.txt` when available. A missing guest-agent response may mean the guest lacks the Tart agent. Check the VM window as well.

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

Run these host commands with the checkout path in `$repo`. This step may reuse cached Docker layers. Use `Linux.command` for a fresh Linux check. Keep the window open until the guest shuts down.

```zsh
cd "$lab"
./Refresh.command "$repo"
./Start.command
```

- `Refresh.command` makes a local snapshot of tracked files from the specified checkout. It includes local edits and omits untracked files. It does not stage, commit or push anything.
- `Start.command` uses the dedicated `pyimgtag-357` guest, reuses it if running, and launches the Docker job. It requests a 100 GB virtual disk when starting a stopped guest. Check the actual capacity in the guest before installing software.
- Open the directory printed at startup under `logs/`. The Docker build and guest boot are independent. Check both even when one fails. An open Tart window alone does not confirm a successful test run.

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

## Check the photo applications

Inside the guest, look in **Finder → My Shared Files → pyimgtag** or under `/Volumes/My Shared Files`. Use `updated/` from the latest successful run. The launcher does not install applications, sign in or start a trial. For local-only testing, use the guest scripts above and leave online activation pending.

| Check | Expected result |
|---|---|
| Embedded JPEG | Four stars, the fixture description, seven assigned names and seven paths |
| JPEG paired with the XMP | The JPEG itself is bare. Readers that support this pairing should obtain metadata from the sidecar |
| Bridge | Open **Window → Workspace → Keywords**. Confirm **Places → Portugal → Leiria → Óbidos** is checked. Compare **File → File Info → Basic** with **Raw Data** |
| darktable | Check the two images in a clean catalog. The Linux job stops at the first failed assertion. Read its log before counting a second image as verified |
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
