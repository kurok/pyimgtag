# pyimgtag

[![CI](https://github.com/kurok/pyimgtag/actions/workflows/python-package.yml/badge.svg)](https://github.com/kurok/pyimgtag/actions/workflows/python-package.yml)
[![CodeQL](https://github.com/kurok/pyimgtag/actions/workflows/codeql.yml/badge.svg)](https://github.com/kurok/pyimgtag/actions/workflows/codeql.yml)
[![PyPI version](https://img.shields.io/pypi/v/pyimgtag)](https://pypi.org/project/pyimgtag/)
[![Python versions](https://img.shields.io/pypi/pyversions/pyimgtag)](https://pypi.org/project/pyimgtag/)
[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](https://opensource.org/licenses/MIT)
[![codecov](https://codecov.io/gh/kurok/pyimgtag/graph/badge.svg)](https://codecov.io/gh/kurok/pyimgtag)

**Tag your whole photo library with a local AI model — your images never leave your machine.** `pyimgtag` runs a vision model (Gemma via [Ollama](https://ollama.ai)) over a folder or your Apple Photos library and writes 1–5 searchable tags, a scene category, location (from EXIF GPS, never guessed), and cleanup hints for every photo — on-device by default.

Then `query`, filter, score, and prune your library straight from the CLI. Optional cloud backends (Claude, OpenAI, Gemini) when you want them. Runs on **macOS, Linux, and Windows**.

## Demo

![Tagging a folder of photos with pyimgtag and a local model, then querying the results as a table, filtering by tag, and listing cleanup candidates](https://raw.githubusercontent.com/kurok/pyimgtag/main/docs/assets/demo.gif)

<sub>Recorded against the bundled mock backend with [asciinema](https://asciinema.org) + [agg](https://github.com/asciinema/agg) — regenerate with `docs/record-demo.sh`.</sub>

## Install

```bash
pip install pyimgtag
```

## Minimal example

```bash
pip install pyimgtag
ollama pull gemma4:e4b              # one-time: pull the local vision model
pyimgtag run --input-dir ~/Photos   # tag a folder, fully on-device
```

Add `--dry-run` to preview without writing, `--limit N` to sample, or `--output-json results.json` to export — see [Quick Start](#quick-start) below.

> **See also:** [Awesome-Ollama](https://github.com/EndoTheDev/Awesome-Ollama) — a curated list of apps and tools built on local Ollama models, where pyimgtag fits in.

## Overview

pyimgtag uses a vision model to analyse images and generate 1-5 descriptive
tags per photo. By default it calls a locally-running Gemma model via
[Ollama](https://ollama.ai), so image analysis and tagging stay on-device.
You can also point pyimgtag at a **remote Ollama server** or one of three
hosted vision APIs — [Anthropic Claude](https://docs.anthropic.com/en/api/messages),
[OpenAI](https://platform.openai.com/docs/api-reference/chat),
or [Google Gemini](https://ai.google.dev/api/generate-content) — by passing
`--backend`. When a cloud backend is selected, the JPEG bytes leave the
machine; otherwise they don't.

If EXIF GPS is present, only the latitude/longitude is sent to [OpenStreetMap
Nominatim](https://nominatim.openstreetmap.org/) for reverse geocoding to a
city/place; results are cached locally so repeat lookups stay offline.

Works on **macOS, Linux, and Windows**. Apple Photos integration (write-back) is macOS-only.

**Key features:**

- One model call per image, compact prompt, low token usage
- **Pluggable vision backends**: local Ollama (default), remote Ollama via `--ollama-url`, Anthropic Claude, OpenAI, or Google Gemini via `--backend`
- Rich AI metadata: scene category, emotional tone, cleanup classification, text detection, event hints
- EXIF GPS as source of truth for location (never guessed from image content)
- Open reverse geocoding via Nominatim (sends GPS coords to OpenStreetMap; cached locally)
- Supports exported folders and Apple Photos library originals (macOS only)
- Apple Photos write-back: push AI tags and descriptions back as keywords/captions (macOS only)
- Subcommands: `run`, `watch`, `judge`, `status`, `reprocess`, `cleanup`, `cleanup-drift`, `preflight`, `query`, `tags`, `dedup`, `faces`, `index`, `search`, `events`, `export`, `immich-sync`, `review`, `insights`, `mcp`, `prompt`
- Continuous tagging: `watch` polls the source and tags new/changed photos as they land, with a one-command launchd/systemd service install
- Controlled vocabulary, custom prompt templates, and output language: constrain tags to *your* taxonomy with synonyms and a hierarchy, deterministic across backends (`--vocabulary`, `--prompt-template`, `--tag-language`)
- Library insights report: one command summarises the whole tagged library as a terminal table, a self-contained HTML page, or JSON (`insights` subcommand)
- Duplicate and burst resolution: group the library by perceptual hash, pick the copy worth keeping, and quarantine or trash the rest — report-only by default and reversible (`dedup` subcommand, `/dedup` page)
- Photo quality scoring: a single 1–10 score plus a model-written reason (`judge` subcommand)
- Dry-run mode, date/limit filters, JSON/CSV export
- SQLite progress DB with schema versioning for incremental re-runs

## Requirements

- Python 3.12+
- [Ollama](https://ollama.ai) installed and running
- Gemma 4 model pulled: `ollama pull gemma4:e4b`

**macOS-specific:**
- Apple Silicon or Intel Mac
- Optional: `exiftool` for reliable HEIC EXIF (falls back to Pillow)
- Optional: `pillow-heif` for HEIC image loading

**All platforms:**
- Works on macOS, Linux, and Windows
- EXIF writing via `exiftool` (if installed) works across platforms
- Apple Photos write-back requires macOS

## Quick Start

```bash
pip install -e ".[dev]"

# Pull the model
ollama pull gemma4:e4b

# Dry-run on an exported folder, first 20 images
pyimgtag run --input-dir ~/Pictures/exported --limit 20 --dry-run

# Single date
pyimgtag run --input-dir ~/Pictures/exported --date 2026-04-01 --dry-run

# Date range with JSON output
pyimgtag run --input-dir ~/Pictures/exported \
  --date-from 2026-03-01 --date-to 2026-03-31 \
  --output-json results.json

# Photos library
pyimgtag run --photos-library ~/Pictures/Photos\ Library.photoslibrary \
  --limit 50 --dry-run

# Check processing progress
pyimgtag status

# Re-tag all photos (e.g. after prompt improvements)
pyimgtag reprocess --yes

# List photos flagged for deletion
pyimgtag cleanup

# Score photos by quality (judge)
pyimgtag judge --input-dir ~/Pictures/exported --limit 20 --verbose

# Filter to only strong photos, save ranking to JSON
pyimgtag judge --input-dir ~/Pictures/exported \
  --min-score 7 --output-json ranking.json
```

## Installation

```bash
# From source
git clone https://github.com/kurok/pyimgtag.git
cd pyimgtag
pip install -e ".[dev]"

# Optional HEIC support
pip install pillow-heif

# Optional exiftool (better EXIF for HEIC)
brew install exiftool
```

## Platform Support

| Feature | macOS | Linux | Windows |
|---------|-------|-------|---------|
| Image tagging via Ollama | ✅ | ✅ | ✅ |
| EXIF reading (GPS, dates) | ✅ | ✅ | ✅ |
| Reverse geocoding (Nominatim) | ✅ | ✅ | ✅ |
| EXIF writing via `exiftool` | ✅ | ✅ | ✅ |
| HEIC conversion (sips / pillow-heif) | ✅ sips + pillow-heif | ✅ pillow-heif | ✅ pillow-heif |
| RAW image support (rawpy) | ✅ | ✅ | ✅ |
| Apple Photos library scanning | ✅ | ❌ | ❌ |
| Apple Photos write-back | ✅ | ❌ | ❌ |
| Face management (Apple Photos) | ✅ | ❌ | ❌ |
| Face naming via screen OCR (`capture-names`) | ✅ Vision OCR | ❌ | ❌ |
| Semantic search (`index` / `search`) | ✅ | ✅ | ✅ |
| Events & trips (`events detect` / `apply --export-dir`) | ✅ | ✅ | ✅ |
| Events → Apple Photos albums (`apply --photos-albums`) | ✅ | ❌ | ❌ |
| Video tagging (`run --include-video`, needs ffmpeg) | ✅ | ✅ | ✅ |

**Note:** Most features work cross-platform, including face detection, clustering, review, apply, and reference-image matching (`pyimgtag faces`). Apple Photos library integration (scanning, `--write-back`, `faces import-photos`, `events apply --photos-albums`) and Apple Vision screen OCR (`faces capture-names`, the `[ocr]` extra) are macOS-only.

### macOS Setup

```bash
# Prerequisites
brew install ollama exiftool
ollama pull gemma4:e4b
# On a 16 GB RAM Mac (<= 12 GB budget), use gemma3:4b instead — see docs/low-ram-models.md

# Install
pip install "pyimgtag[all]"   # pillow-heif, photoscript, osxphotos, rawpy, face-recognition, fastapi, uvicorn, Vision OCR, MCP server
# face naming add-ons: [photos-db] (osxphotos), [ocr] (Vision screen OCR, macOS)
# [all] and [face] build dlib from source. If that fails, install its parts first:
# brew install cmake libpng jpeg-turbo && export CMAKE_PREFIX_PATH="$(brew --prefix)"
# or from source
git clone https://github.com/kurok/pyimgtag.git
cd pyimgtag
pip install -e ".[all,dev]"
```

Features available: everything including Apple Photos integration, HEIC, face management, and photo review workflows.

Typical macOS workflow:
```bash
# Tag your Photos library directly
pyimgtag run --photos-library ~/Pictures/Photos\ Library.photoslibrary --write-back --limit 50

# Score photo quality
pyimgtag judge --photos-library ~/Pictures/Photos\ Library.photoslibrary --min-score 8

# Import named faces from Apple Photos
pyimgtag faces import-photos  # reads system default Photos library (or --library PATH)
```

**Note:** Apple Photos library access requires Full Disk Access permission for your terminal app — grant it in System Settings > Privacy & Security > Full Disk Access.

#### Face features: where the model files come from

`pip install 'pyimgtag[face]'` is sufficient. The `face_recognition`
library depends on the `face_recognition_models` package (dlib `.dat`
files), which pip installs with it. If that package cannot be imported,
pyimgtag downloads the files on first use to
`~/.cache/pyimgtag/face_models/` (~130 MB, one-time) from one pinned commit
of the package's repository and checks each against a pinned SHA-256.

```bash
pip install 'pyimgtag[face]'      # the model files come with it
```

To use pre-downloaded files (air-gapped installs, shared CI caches) when
`face_recognition_models` cannot be imported:

```bash
export PYIMGTAG_FACE_MODEL_DIR=/path/to/models
pyimgtag faces scan ...
```

The four required files are the standard dlib model files from
`ageitgey/face_recognition_models`. If the automatic download fails,
download them manually and point `PYIMGTAG_FACE_MODEL_DIR` at the
directory containing the `.dat` files. That directory may be read-only:
face_recognition 1.4 and later reads the files from a package folder, which
pyimgtag then makes in `~/.cache/pyimgtag/face_package/`, or in a temporary
directory.

### Linux Setup

```bash
# Ubuntu/Debian
sudo apt-get install libimage-exiftool-perl python3.12 python3-pip
# or install exiftool from https://exiftool.org

# Fedora/RHEL
sudo dnf install perl-Image-ExifTool python3.12

# Arch
sudo pacman -S perl-image-exiftool python

# Install Ollama
curl -fsSL https://ollama.com/install.sh | sh
ollama pull gemma4:e4b
# On a 16 GB RAM CPU-only Linux PC (<= 12 GB budget), use gemma3:4b instead — see docs/low-ram-models.md

# Install pyimgtag
pip install "pyimgtag[heic]"   # includes pillow-heif for HEIC
# [all] works here too: the macOS-only parts (photoscript, osxphotos, Vision
# OCR) are skipped, but face-recognition builds dlib from source and needs
# CMake and a C++ compiler first: sudo apt-get install build-essential cmake
# or from source
git clone https://github.com/kurok/pyimgtag.git
cd pyimgtag
pip install -e ".[heic,dev]"
```

Features available: image tagging, EXIF reading/writing, geocoding, judge, dedup, JSON/CSV export. No Apple Photos integration.

Typical Linux workflow:
```bash
# Tag an exported photo directory
pyimgtag run --input-dir ~/Pictures/exported --output-json results.json

# With EXIF write-back (requires exiftool)
pyimgtag run --input-dir ~/Pictures/exported --write-exif

# Score photo quality
pyimgtag judge --input-dir ~/Pictures/exported --min-score 7 --output-json ranking.json
```

**Note:** `--write-back` (Apple Photos) is skipped on Linux with a warning. Use `--write-exif` instead.

### Windows Setup

```powershell
# Install Python 3.12+ from https://python.org
# Install Ollama from https://ollama.com

# Install exiftool — download from https://exiftool.org/
# Or via Chocolatey:
choco install exiftool

# Or via winget:
winget install OliverBetz.ExifTool

ollama pull gemma4:e4b
# On a 16 GB RAM CPU-only Windows PC (<= 12 GB budget for Ollama + pyimgtag),
# use a smaller vision model such as gemma3:4b instead — see docs/low-ram-models.md

# Install pyimgtag
pip install "pyimgtag[heic]"
# [all] works here too (the macOS-only parts are skipped), but face-recognition
# builds dlib from source: install CMake and Visual Studio Build Tools (C++) first
# or from source
git clone https://github.com/kurok/pyimgtag.git
cd pyimgtag
pip install -e ".[heic,dev]"
```

Features available: same as Linux — tagging, EXIF, geocoding, judge, dedup, export. No Apple Photos integration.

Typical Windows workflow (PowerShell):
```powershell
# Tag photos in a folder
pyimgtag run --input-dir C:\Users\Me\Pictures\exported --output-json results.json

# Score photo quality
pyimgtag judge --input-dir C:\Users\Me\Pictures\exported --min-score 7

# Check what was processed
pyimgtag status
```

**Note:** On Windows, use `\` path separators or quote paths with spaces: `"C:\My Photos"`. For **16 GB total RAM** systems on **Linux, Windows, or macOS** (keeping Ollama + pyimgtag ≤ 12 GB), see [docs/low-ram-models.md](docs/low-ram-models.md) for recommended vision models, Ollama memory-cap environment variables, and CPU-safe flags.

#### Checking what `--write-exif` wrote (Windows, non-ASCII paths)

Each progress line ends with `| exif` (or `| sidecar`) when the write
succeeded, and the summary counts `Metadata written` / `Write failures`, so the
run itself tells you whether a file was written. The database records what was
tagged (the written description is the scene summary, then the place and the
month), but it records it whether or not the write succeeded:

```powershell
pyimgtag query --tag beach --format json |
  ConvertFrom-Json |
  Select-Object file_path, tags_list, scene_summary, nearest_city, nearest_country, image_date
```

To read the file itself, note that a plain `exiftool … "C:\Фото\закат.jpg"`
fails on Windows with `Wildcards don't work in the directory specification` /
`No matching files`: Windows converts the command line to the ANSI code page
before exiftool sees it, so a Cyrillic, CJK or other non-ASCII name arrives
mangled. pyimgtag avoids this by passing its arguments in a UTF-8 argument
file, and you can do the same (paste this into the console; a saved `.ps1`
must be UTF-8 *with* BOM on PowerShell 5.1):

```powershell
[Console]::OutputEncoding = [Text.UTF8Encoding]::new()   # show UTF-8 values correctly
$lines = @("-s", "-G1",
           "-ImageDescription", "-XPKeywords",              # EXIF
           "-XMP-dc:Description", "-XMP-dc:Subject",        # XMP
           "-IPTC:Caption-Abstract", "-IPTC:Keywords",      # IPTC
           "-XMP-lr:HierarchicalSubject",                   # with --hierarchical-keywords
           "C:\Фото Архив\закат.jpg")                       # for "| sidecar": the .xmp file
[IO.File]::WriteAllLines("$PWD\args.txt", $lines)        # UTF-8, no BOM
exiftool -charset UTF8 -charset filename=utf8 -@ args.txt
Remove-Item args.txt
```

`-charset filename=utf8` makes exiftool open the path through the Unicode file
API; `-charset UTF8` keeps tag values in UTF-8. The same applies on any system
whose console code page is not UTF-8.

### Platform Troubleshooting

**macOS:**
- "Operation not permitted" on Photos library → grant Full Disk Access to Terminal in System Settings > Privacy & Security > Full Disk Access
- `exiftool` not found → `brew install exiftool`
- HEIC files not loading → `pip install pillow-heif`
- Ollama not running → `brew services start ollama` or run `ollama serve`

**Linux:**
- `exiftool` not found → install via package manager (see setup above)
- HEIC files not loading → `pip install pillow-heif`
- Ollama not running → `ollama serve` in a separate terminal
- Permission denied on image folder → check directory permissions with `ls -la`

**Windows:**
- `exiftool` not found → add exiftool directory to PATH, or install via Chocolatey/winget
- Python not found → ensure Python 3.12+ is installed and added to PATH during install
- HEIC files not loading → `pip install pillow-heif`
- Ollama not running → start Ollama from system tray or run `ollama serve`
- Long paths issue → enable long path support: `Set-ItemProperty -Path "HKLM:\SYSTEM\CurrentControlSet\Control\FileSystem" -Name "LongPathsEnabled" -Value 1`

## Usage

### Subcommands

pyimgtag uses subcommands. Run `pyimgtag --help` for the full list.

#### `pyimgtag run` — tag images

```bash
# Exported image folder
pyimgtag run --input-dir /path/to/photos

# Apple Photos library
pyimgtag run --photos-library ~/Pictures/Photos\ Library.photoslibrary

# With filters
pyimgtag run --input-dir /path/to/photos \
  --limit 100 --date-from 2026-03-01 --date-to 2026-03-31

# Write tags back to Apple Photos as keywords
pyimgtag run --photos-library ~/Pictures/Photos\ Library.photoslibrary \
  --write-back --limit 10

# Deduplicate by perceptual hash
pyimgtag run --input-dir /path/to/photos --dedup

# Export to JSON
pyimgtag run --input-dir /path/to/photos --output-json results.json
```

##### Choosing a vision backend

By default pyimgtag calls a local Ollama server. Use `--backend` to pick a
different provider; the same prompt and result schema apply across backends.

```bash
# Default: local Ollama
pyimgtag run --input-dir /path/to/photos

# Remote Ollama server (e.g. on another machine in your LAN)
pyimgtag run --input-dir /path/to/photos --ollama-url http://gpu-host:11434

# Anthropic Claude
ANTHROPIC_API_KEY=sk-ant-... pyimgtag run --input-dir /path/to/photos \
  --backend anthropic

# OpenAI (override the default model if needed)
OPENAI_API_KEY=sk-... pyimgtag run --input-dir /path/to/photos \
  --backend openai --model gpt-4o

# Google Gemini
GOOGLE_API_KEY=... pyimgtag run --input-dir /path/to/photos \
  --backend gemini
```

Per-backend defaults:

| Backend     | Default model         | Auth env var                          |
|-------------|-----------------------|---------------------------------------|
| `ollama`    | `gemma4:e4b`          | none (uses `--ollama-url`)            |
| `anthropic` | `claude-sonnet-4-6`   | `ANTHROPIC_API_KEY`                   |
| `openai`    | `gpt-4o-mini`         | `OPENAI_API_KEY`                      |
| `gemini`    | `gemini-1.5-flash`    | `GOOGLE_API_KEY` (or `GEMINI_API_KEY`)|

Cloud backends send the JPEG bytes for each image to the provider. Use
`--api-base` to override the base URL (for self-hosted gateways or
proxies) and `--api-key` if you want to pass the secret on the command
line instead of via an environment variable. The `--backend` flag works
identically for `pyimgtag judge`.

**Run flags:**

| Flag | Description |
|---|---|
| `--input-dir PATH` | Exported image folder |
| `--photos-library PATH` | Apple Photos library package *(macOS only)* |
| `--limit N` | Max images to process |
| `--date YYYY-MM-DD` | Single date filter |
| `--date-from` / `--date-to` | Date range filter |
| `--extensions jpg,png` | File types (default: jpg,jpeg,heic,png,tif,tiff,webp). Media files of other types are counted as `Skipped (ext)` and the first one is named |
| `--skip-no-gps` | Skip images without GPS data |
| `--vocabulary FILE` | Controlled tag vocabulary (`.json`, or `.yaml` with `[vocab]`): embedded in the prompt and used to canonicalize tags via synonyms; `strict: true` drops off-vocabulary tags. Env `PYIMGTAG_VOCABULARY`. |
| `--prompt-template FILE` | Custom tagging prompt (start from `pyimgtag prompt show`); the JSON-schema block is validated or injected. Env `PYIMGTAG_PROMPT_TEMPLATE`. |
| `--tag-language LANG` | Ask the model for tags/summaries in another language (with `--vocabulary`, only summaries are localized). Model-dependent. |
| `--dry-run` | Verbose output, no DB writes |
| `--verbose` / `-v` | Detailed per-file output |
| `--output-json FILE` | Write results to JSON |
| `--output-csv FILE` | Write results to CSV |
| `--jsonl-stdout` | JSONL output to stdout |
| `--no-recursive` | Only scan the top-level directory (no subdirectories) |
| `--newest-first` | Process newest files first (by modification time) |
| `--write-back` | Write tags/description back to Apple Photos *(macOS only; uses osascript by default — set `PYIMGTAG_USE_PHOTOSCRIPT=1` to opt into the faster in-process photoscript path on stable hosts)*. Each progress line ends with `\| photos` when the write succeeds; the summary adds `Written back` and `Photos failures` |
| `--write-back-mode overwrite\|append` | Write-back strategy: replace all keywords (`overwrite`, default) or merge with existing (`append`) |
| `--skip-if-tagged` | Skip the model for photos that already have keywords in Apple Photos *(`--photos-library` only)* |
| `--write-exif` | Write description and keywords to image EXIF via exiftool. Each progress line ends with `\| exif` (or `\| sidecar` for formats exiftool cannot write in place), and the summary adds `Metadata written`, `Sidecars written` and `Write failures`. To check the result on Windows with a non-ASCII path, see [Checking what `--write-exif` wrote](#checking-what---write-exif-wrote-windows-non-ascii-paths) |
| `--sidecar-only` | Write metadata to an XMP sidecar (`.xmp`) instead of modifying the original. Each progress line ends with `\| sidecar`; the summary adds `Sidecars written` and `Write failures` |
| `--hierarchical-keywords` | Also write hierarchical keyword trees (`XMP-lr:HierarchicalSubject`, `XMP-digiKam:TagsList`) alongside flat keywords |
| `--write-rating` | With `--write-exif` or `--sidecar-only`: map any stored 1–10 judge score to XMP 1–5 star rating |
| `--include-video` | Also tag video clips by sampling keyframes with `ffmpeg`/`ffprobe` |
| `--video-frames N` | Keyframes to sample per video clip with `--include-video` (default: 3) |
| `--video-extensions EXTS` | Comma-separated video extensions (default: `mp4,mov,m4v`) |
| `--metadata-format auto\|xmp\|iptc\|exif` | Which metadata fields to write with `--write-exif` (default: `auto`, all fields) |
| `--dedup` | Skip duplicates via perceptual hash |
| `--dedup-threshold N` | Hamming distance threshold (default: 5) |
| `--backend ollama\|anthropic\|openai\|gemini` | Vision-model backend (default: `ollama`) |
| `--model NAME` | Model name (backend-specific default; ollama: `gemma4:e4b`) |
| `--ollama-url URL` | Ollama API URL (used when `--backend=ollama`; supports remote Ollama) |
| `--api-base URL` / `--api-key KEY` | Cloud-API base URL / key (anthropic / openai / gemini) |
| `--max-dim N` | Max image dimension (default: 1280) |
| `--timeout N` | Model request timeout in seconds |
| `--db PATH` | Progress database path (default: `$PYIMGTAG_DB`, else `~/.cache/pyimgtag/progress.db`) |
| `--no-cache` | Skip progress DB, reprocess all |
| `--skip-existing` | Fully skip unchanged photos already complete in the DB (fastest resume; takes precedence over `--resume-from-db`) |
| `--resume-from-db` | Reuse cached model results for unchanged files; only re-run local enrichment (EXIF, geocoding) |
| `--resume-threaded` | With `--resume-from-db`: enrich cached items in a background thread |
| `--jobs N` / `-j N` | Concurrent model requests (default `1` = serial; `0` = auto). See [Parallel tagging](#parallel-tagging--j) |
| `--max-rps RPS` | Cap model requests per second across all workers (default: unlimited) |
| `--cache-dir PATH` | Geocoding cache directory (default: `~/.cache/pyimgtag`) |
| `--no-web` / `--web` | Disable or force-enable the live dashboard (see [Local webapp](#local-webapp)) |

#### `pyimgtag status` — check progress

```bash
# Show processing stats
pyimgtag status

# Output:
# Progress: 140 / 200 (70%)
#   ok:      140
#   error:   2
#   pending: 58

# Machine-readable
pyimgtag status --format json
# {"total": 200, "ok": 140, "error": 2, "pending": 58}
```

#### `pyimgtag reprocess` — reset for re-tagging

```bash
# Reset everything (e.g. after prompt improvements) — requires --yes
pyimgtag reprocess --yes

# Reset only failed entries
pyimgtag reprocess --status error
```

A full reset (no `--status`) wipes all tagging progress, so it refuses to run
and exits 1 unless you confirm with `--yes`.

#### `pyimgtag cleanup` — find photos to delete

```bash
# List photos the AI flagged as "delete"
pyimgtag cleanup

# Also include "review" (uncertain) candidates
pyimgtag cleanup --include-review

# Output:
# Cleanup candidates (delete): 12
#
#   [delete]  /path/to/blurry_photo.jpg  | 2026-03-15  | tags: blurry, dark
#   [delete]  /path/to/screenshot.png    | 2026-04-01  | tags: screenshot, text

# Machine-readable: {"candidates": [{"file_path", "cleanup_class", "tags",
# "image_date", "nearest_city", "nearest_country"}, ...],
# "duplicate_groups": n, "reclaimable_bytes": n}
pyimgtag cleanup --format json
```

#### `pyimgtag cleanup-drift` — prune dead DB rows

Finds progress-DB rows whose backing file is gone (and, on macOS, photos that
Apple Photos no longer indexes). Lists the dead rows by default; pass `--prune`
to delete them from the database.

```bash
# Dry run: list the dead rows (default behaviour)
pyimgtag cleanup-drift

# Actually delete the dead rows from the DB
pyimgtag cleanup-drift --prune
```

A row is dead only when its file is gone from a folder that still holds
something. When the folder is missing, empty or cannot be read, the drive may
just not be connected: those rows are kept and their folders are listed. If you
really deleted such a folder, pass `--prune-unreachable`.

Photos that are only in iCloud are kept too. "Optimise Mac Storage" takes
originals out of a Photos library, and older macOS versions leave a
`.<name>.icloud` file in iCloud Drive. So a file missing from a Photos library
counts as gone only when all of this is true:

- Photos on this Mac answers, and does not know the photo.
- Photos knows at least one original of that library, and every original of it
  that is in the database and on the disk. Otherwise another library is open, or
  the answer has gaps.
- The file is named by its Photos id, and no second library in the database fits.

In every other case the row is kept and the library is listed. That is normal
after you delete photos: those in *Recently Deleted* stay on the disk for up to
30 days, and until then no missing photo of that library is called gone. Try
again later. If it stays like that, Photos may never list some of the photos.
Then pyimgtag cannot confirm this library, and only `--prune-unreachable`
deletes the rows.

Two cases are left where this is wrong, and photos that are only in iCloud look
deleted:

- An older copy of the library is open in Photos, and all originals that are
  still on the disk are in that copy too.
- The answer of Photos leaves photos out, and none of those is on the disk.
  Nothing shows that the answer has gaps.

So check which library is open before you prune, and compare the numbers of the
dry run with what you expect.

`--prune-unreachable` deletes the kept rows of both lists, missing folders and
Photos libraries, so look at the dry run first. It keeps a photo that the open
library still has, unless the library is not at the stored path any more.

#### `pyimgtag query` — search tagged images

```bash
# Search by tag
pyimgtag query --tag sunset

# Search by city / country. Places are stored under their native name
# ("Italia", "München"); the filter ignores case and accents and also takes
# the English name or a two-letter country code. A code is compared with the
# ISO code stored next to the name, so any country works; photos tagged
# before that code was stored match through a built-in table of common
# countries. A miss lists the names the library has.
pyimgtag query --city "San Francisco"
pyimgtag query --city Munich          # finds München
pyimgtag query --country Italy        # finds Italia
pyimgtag query --country CH           # finds Schweiz
pyimgtag query --country KE           # finds Kenya

# Filter by scene / cleanup / status
pyimgtag query --scene-category outdoor_travel --status ok
pyimgtag query --cleanup delete

# Filter by text-detection state
pyimgtag query --has-text
pyimgtag query --no-text

# Filter by a geographic box — the same slice the /map page shows
pyimgtag query --bbox 39.30,-9.30,39.42,-9.10

# A box crossing the antimeridian: pass lon1 > lon2. A negative first value
# works with a space or with "=".
pyimgtag query --bbox -20,170,-10,-170

# Filter by capture year or month (mutually exclusive)
pyimgtag query --year 2024
pyimgtag query --month 2024-03

# Every filter composes
pyimgtag query --month 2024-03 --bbox 39.30,-9.30,39.42,-9.10 --tag beach

# Output as JSON or just paths (e.g. for shell pipelines)
pyimgtag query --tag beach --format json
pyimgtag query --tag beach --format paths --limit 50
pyimgtag query --tag beach --format paths --limit 50 --offset 50  # the next 50
```

Without `--offset` the results start at the first match. They are ordered by
path. `GET /query/api/images` takes the same `offset` with `limit`. Pages read
one after another neither repeat nor skip a result only while the library does
not change between the calls.

| Filter | Value | Notes |
|---|---|---|
| `--bbox` | `lat1,lon1,lat2,lon2` | Inclusive box over the stored EXIF coordinates. Latitudes may be given in either order; **longitude order is meaningful** — `lon1 > lon2` means the box crosses the antimeridian. Photos with no coordinates never match. |
| `--year` | `YYYY` | Prefix match on the EXIF capture date. |
| `--month` | `YYYY-MM` | Prefix match on the EXIF capture date. |

`--bbox` only sees photos whose coordinates are in the database. If your
library was tagged before migration v14, backfill it first — see
[Populating GPS for an existing library](#populating-gps-for-an-existing-library).

#### `pyimgtag index` / `pyimgtag search` — semantic search and query by example

Tags are lossy: if the model wrote `sunset` and you search for `golden hour`,
the photo is unfindable. A local CLIP index makes every photo findable by
description instead — *"the foggy morning on the red bridge"*, *"kids jumping
into a pool"*.

```bash
pip install 'pyimgtag[search]'

# Build the index (incremental — a re-run embeds only new or changed files)
pyimgtag index --input-dir ~/Pictures/exported
pyimgtag index --photos-library ~/Pictures/Photos.photoslibrary
pyimgtag index --input-dir ~/Pictures --rebuild       # re-embed everything
```

A run with `--input-dir` also drops the files that were deleted from that folder
since the last run. It keeps the files of a folder that is missing, empty or
unreadable, because a drive that is not connected looks like that. It also
keeps the originals of a Photos library and files with an `.icloud` placeholder:
macOS may have moved them to iCloud to save space.

The files of a folder that you removed as a whole stay in the index. Only
`--rebuild` removes them, and it discards the whole index: afterwards you have to
index every folder again, each with its drive connected.

```bash
# Search it
pyimgtag search "foggy morning on a red bridge"
pyimgtag search "kids jumping into a pool" --top 25 --format paths
pyimgtag search "beach sunset" --person Alice --year 2024 --min-score 7
```

**Query by example.** The same index answers *"more like this one"* — which
perceptual hashing cannot: `dedup` finds near-identical copies, embeddings find
*other photos of the same waterfall*.

```bash
pyimgtag search --similar-to ~/Pictures/exported/IMG_4211.jpg --top 20
pyimgtag search --similar-to IMG_4211.jpg --person Alice --format paths

# Tighten it to the same scene rather than broad resemblance
pyimgtag search --similar-to IMG_4211.jpg --min-similarity 0.95
```

A photo that is already indexed is answered **from its stored vector — no model
is loaded at all**, so this costs one row read. Any other image file is embedded
on the fly, which does need the `[search]` extra. The example photo is excluded
from its own results, where it would otherwise always rank first at 1.0.

In the webapp, **More like this** is in the `/search` and `/review` lightboxes
and on every `/query` row; all three navigate to `/search?similar_to=<path>`.

A text query and `--similar-to` are alternatives, not a pair: v1 does no vector
arithmetic, so *"like this but at night"* has no defined meaning and is refused
rather than half-honoured.

Structured filters **select the candidates; similarity orders them** — for both
modes, through one code path. Anything `query` can filter on, `search` can rank
inside: `--tag`, `--scene-category`, `--cleanup`, `--city`, `--country`,
`--person`, `--min-score`, `--year`, `--month`.

| Flag | Applies to | Notes |
|---|---|---|
| `--similar-to IMAGE` | `search` | Rank by resemblance to this photo instead of to a description. Indexed photos skip the model entirely. |
| `--top N` | `search` | Number of results (default 20). |
| `--min-similarity` | `search` | Drop results below this cosine score (0–1). Useful with `--similar-to` to separate "same scene" from broad resemblance. |
| `--format` | `search` | `table` (default), `json`, `paths`. |
| `--rebuild` | `index` | Discard the index and re-embed everything. Needed after a model change. |
| `--limit N` | `index` | Embed at most N new images — useful for a first look at a huge library. |
| `--model-dir` | both | Where the ONNX files live (env: `PYIMGTAG_SEARCH_MODEL_DIR`). |

**Privacy.** The index is local and so is the query: text is embedded on your
machine by a model on your disk, and no part of a search leaves the host. The
only network access this feature ever makes is the one-time model download.

**Model.** CLIP ViT-B/32, int8-quantized ONNX, pinned to one immutable
revision of
[`Xenova/clip-vit-base-patch32`](https://huggingface.co/Xenova/clip-vit-base-patch32).
The two towers total **153 MB** (89 MB vision + 64 MB text) and download once
to `~/.cache/pyimgtag/search_models/`, checksum-verified on arrival. For an
air-gapped install, put the files there yourself — a failed download prints the
exact `curl` command. No `torch`.

**Cost.** Embeddings are 512 float32 per photo — 2 KB each, so a 50,000-photo
library adds **198 MB** to the SQLite file. Retrieval is a brute-force numpy
scan, measured at **90 ms median** over 50,000 photos on CPU (best 79 ms, worst
114 ms), which is why there is no vector-database dependency.

Embeddings are stored with the model that produced them. Vectors from different
models are not comparable, so changing the model invalidates the index rather
than silently mixing two spaces — `search` warns and tells you to `--rebuild`.

#### Video (`run --include-video`)

A modern photo library is 20–40% video, and until now every clip was invisible
to `query`, `judge`, `cleanup`, `events` and search. `--include-video` brings
them in:

```bash
pyimgtag run --input-dir ~/Pictures/exported --include-video
pyimgtag run --photos-library ... --include-video --video-frames 5
pyimgtag query --type video --format paths
```

**Requires ffmpeg and ffprobe on PATH** — an external tool, exactly like
exiftool, never a Python dependency. `pyimgtag preflight` reports whether they
are present. A run without them **skips clips with a counted warning and still
tags every still image beside them**; it never crashes.

**How a clip is tagged.** Three frames are sampled by default (at 10%, 50% and
90% of the duration — never the very first or last frame, which on a phone
video are usually a blur), each goes through the normal vision path, and the
per-frame answers are folded into one row:

| Field | Rule |
|---|---|
| Tags | Union, ordered by how many frames agreed, capped at 5. A tag repeated *within* one frame does not outvote one present in *every* frame. |
| Scene, tone, event hint | Majority across frames; ties break alphabetically so two runs agree. |
| `cleanup_class` | **Most conservative wins**, not the majority. A clip is only `delete` when every frame said so — one good frame is reason enough to keep somebody's memory. |
| `has_text` | True if any frame had text; a title card is text in the clip. |
| Summary | From the middle frame, the one most likely to show what the clip is about. |

`--video-frames N` tunes the sample count; `--video-extensions` overrides the
default `mp4,mov,m4v`.

**Live Photos.** Apple writes `IMG_1234.HEIC` and `IMG_1234.MOV` for one
capture. The `.MOV` is skipped when its still is in the same scan, so one
moment does not land in the library twice — as a photo and as a three-second
clip of it — and the model calls are not doubled for nothing.

**Capture date and GPS** come from the QuickTime/MP4 metadata, so a clip sits
correctly in `--year`/`--month` filters, the timeline and events.

Videos are first-class everywhere downstream: `events` groups them with the
photos around them, `query --type` separates them when you want that, and
`dedup`/`insights` count them like any other row.

**In the webapp**, a clip carries its length as a badge in the grids and plays
in the lightbox. The player is served by `/review/video`, which follows the
same rule as the thumbnail and original endpoints: the request path is only a
**database lookup key**, and the bytes come from the path pyimgtag itself
stored — a path not in the DB is a 404, so it cannot read an arbitrary file.
Range requests are answered, which is both what lets a long clip start playing
before it has downloaded and what Safari requires of a `<video>` source at all.

**Judging** takes the middle frame as the clip's representative:

```bash
pyimgtag judge --input-dir ~/Pictures/exported --include-video
```

That is a documented v1 heuristic. A photo judge scores composition and
exposure, which one representative frame carries better than an average over
three would — averaging three compositions describes none of them.

#### Interoperability with Lightroom Classic, digiKam and Adobe Bridge

Use `--hierarchical-keywords` to group photos by person, location, subject
and event. Each command writes its part of the tree.

```bash
pyimgtag run --input-dir ~/Pictures --write-exif --hierarchical-keywords
pyimgtag faces apply --write-exif --hierarchical-keywords
pyimgtag events apply --write-keywords --hierarchical-keywords
```

One ExifTool write stores the flat keywords in `XMP-dc:Subject` and the
hierarchy in both applications' formats. The same rules apply to
`--sidecar-only` and automatic RAW sidecars. Keep this order: `run` replaces the
keyword lists of a file, while the other two add to them. After you tag a photo
again, repeat `faces apply` and `events apply`. Both exit 1 when a keyword write
failed, also when others worked, and the last line says how many failed. A file
that is missing from a Photos library, or that has an `.icloud` file in its
place, may be only in iCloud: it is skipped and counted as skipped, not as
failed. When the keywords go to an `.xmp` sidecar that is there, it is written
without the photo. Any other missing file is a failure. Both commands say that
it is missing from disk, and how many photos are; `--dry-run` says so too, counts
them as failed and exits 0. For `faces apply` every photo of a library that is not there, as when its
drive is not connected, is such a failure; `events apply --write-keywords` always
skips the originals of a Photos library.

| Branch | Lightroom `XMP-lr:HierarchicalSubject` | digiKam `XMP-digiKam:TagsList` |
|---|---|---|
| People | `People\|Alice` | `People/Alice` |
| Places | `Places\|Portugal\|Leiria\|Óbidos` | `Places/Portugal/Leiria/Óbidos` |
| Tags | `Tags\|sunset` | `Tags/sunset` |
| Vocabulary | `Tags\|Nature\|Coast\|beach` | `Tags/Nature/Coast/beach` |
| Events | `Events\|Italy 2025` | `Events/Italy 2025` |

Adobe Bridge uses the flat keywords to mark the assigned leaves in its
Keywords panel. With `--hierarchical-keywords`, pyimgtag adds each missing
leaf to `XMP-dc:Subject` once. For example, a place path ending in Óbidos
adds `Óbidos`. Existing prefixes such as `person:Alice` and `Event/Italy 2025`
are retained alongside `Alice` and `Italy 2025`. IPTC and Windows XP keywords
keep their original values.

Places skip missing levels and combine adjacent repeats such as Zürich
city and canton. In digiKam alone, a slash inside a name becomes a full-width
slash (`AC／DC`) to keep the label on one level. Merging a keyword again
replaces its old pipe-delimited digiKam entry and preserves unrelated tags.

**Star ratings.** Add `--write-rating` to `run` to write the stored judge
score as `XMP:Rating`. Divide by two and round up. With no score, pyimgtag
leaves the rating untouched.

| Judge | 1–2 | 3–4 | 5–6 | 7–8 | 9–10 |
|---|---|---|---|---|---|
| Stars | ★ | ★★ | ★★★ | ★★★★ | ★★★★★ |

**Importing the files**

- **digiKam** — In **Settings → Configure digiKam → Metadata → Sidecars**,
  enable sidecar reading and compatible filenames for `photo.xmp`. Add the
  directory to **Collections**, then open **Tags**. For existing items, use
  **Item → Reread Metadata from File**. If you edit photos that have a sidecar,
  also let digiKam write to sidecars. Otherwise
  [the sidecar wins on the next read](docs/interop-verification.md#edit-in-digikam-and-read-again).
- **Adobe Bridge** — Use embedded XMP for JPEGs. Open **Window → Workspace →
  Keywords** and check the assigned leaves. Bridge 17.0.2 ignored both
  `photo.xmp` and `photo.jpg.xmp` in the JPEG test.
- **Lightroom Classic** — Choose **File → Import Photos and Video → Add**,
  then expand **Keyword List** in Library. Use embedded XMP for JPEGs and
  matching `.xmp` sidecars for proprietary camera RAW files.

[The import checklist and screenshot](docs/interop-verification.md) show
the embedded and sidecar results in digiKam 8.6.0. Lightroom Classic import
is still pending on [#357](https://github.com/kurok/pyimgtag/issues/357).

#### `pyimgtag export` — take the library somewhere else

Everything the database knows, in a format another tool reads. Metadata
portability is the point of a local-first tagger: enrichment locked in one
SQLite file is enrichment you cannot take with you.

```bash
pyimgtag export --format csv  --output library.csv
pyimgtag export --format json --output library.json
pyimgtag export --format digikam --output tags.xml
```

**`csv` / `json`** dump every stored field — including the ones `query` does
not surface (`has_text`, `text_summary`, `phash`, pixel dimensions) — plus the
judge score and the event each photo belongs to, joined in from their own
tables. Rows come out ordered by path, so two exports of the same library
diff cleanly. Tags are `;`-joined in CSV and stay a list in JSON.

**`digikam`** emits the tag tree of the library as a `<digikam-tags>` XML:

```
Places|Portugal|Lisboa|Óbidos
Tags|sunset
Events|Italy 2025
People|Alice
```

Places nest country → region → city, which is the only order in which the
branches merge usefully — a hundred photos from one country share one node
rather than becoming a hundred siblings. A photo geocoded to a country but no
city is a leaf, not a parent of a blank node. Output is byte-identical between
runs, so a diff means something changed.

> **digiKam cannot import this file.** digiKam 8.6.0 has
> [no importer for it](docs/interop-verification.md#the-standalone-tag-xml). To get
> the tree into digiKam, write it into the photos or sidecars with
> `--hierarchical-keywords` and let digiKam read them.

#### `pyimgtag immich-sync` — push tags to immich *(experimental)*

[immich](https://immich.app) is a self-hosted photo server. This pushes what
pyimgtag worked out — tags, and optionally a favourite flag — onto the matching
assets there, so a library you tagged locally arrives searchable in immich.

```bash
export IMMICH_API_KEY=...                                    # not --api-key
pyimgtag immich-sync --url https://immich.example.com        # dry run
pyimgtag immich-sync --url https://immich.example.com --apply
pyimgtag immich-sync --url ... --apply --favorite-min-score 8 --tag-prefix pyimgtag/
```

**Dry run by default.** Nothing is written until you pass `--apply`; `--dry-run`
says so explicitly, and passing both is an error rather than a silent write.
The dry run prints what would be pushed and names every photo it could not
match, with the reason.

**One-way.** pyimgtag writes to immich and never reads edits back. Two-way sync
needs a conflict model, and a tagger that silently overwrites your own edits is
worse than one that does nothing.

**Matching is conservative.** A photo is matched only when its filename *and*
its capture date (within one minute) resolve to exactly one immich asset. A
filename alone is not evidence — every phone in the world produces
`IMG_0001.JPG` — so a photo with no capture date is never matched, and a
filename matching several assets is reported as ambiguous rather than resolved
by picking one. Unmatched photos are listed, never guessed at.

Prefer `IMMICH_API_KEY` in the environment over `--api-key`: an argument is
visible in `ps aux` to every other user on the machine, and an immich key is a
credential for the whole photo library. The key needs only `asset.read`,
`asset.update`, `tag.read`, `tag.create` and `tag.asset`.

`--tag-prefix pyimgtag/` nests everything under one immich parent tag, which
makes the whole import reviewable — and removable — as a unit.

> **Experimental.** Every request this command builds is validated in the test
> suite against a pinned slice of immich's own published OpenAPI specification
> for **3.2.0** (`tests/fixtures/immich_openapi_subset.json`), and
> `python scripts/workflows/immich_live.py` checks preview, apply, retry and
> matching against a disposable immich 3.2.0 server in Docker. It has not been
> tried on a large library or on other immich versions. Use `--apply` on a
> library you can afford to re-tag first.
>
> Two consequences of targeting 3.2.0 specifically: the command uses the nested
> `filter` search object rather than the flat `originalFileName` / `takenAfter`
> fields, which 3.2.0 deprecates — so **servers older than 3.2.0 will not
> understand the search request**. And tags are resolved through `PUT /tags`
> (upsert) rather than `POST /tags`, because the create endpoint's `name` is
> constrained to `^[^/]*$` and so cannot express a nested tag at all.

#### `pyimgtag events` — events, trips, and albums

The DB already knows *when* and *where* every photo was taken. `events` composes
that into the unit people actually think in — an afternoon, a dinner, a week
away — so albums stop being something you build by hand, photo by photo.

```bash
pyimgtag events detect                          # cluster everything in the DB
pyimgtag events detect --gap-hours 8 --distance-km 50
pyimgtag events list                            # id, name, dates, trip, count
pyimgtag events show 12
```

**No model call and no new dependency.** Clustering is arithmetic over rows the
tagger already wrote: photos are sorted by capture time and split wherever the
clock or the map says the occasion ended — a gap longer than `--gap-hours`
(default 6), or a jump further than `--distance-km` (default 50). Consecutive
same-place events spanning more than one day are linked into a **trip**, so a
week in Lisbon is one trip of seven days rather than seven unrelated events.

| Case | Behaviour |
|---|---|
| No GPS | Clusters on time alone. Half of any archive predates GPS-tagged phones; refusing to group it would make the feature useless on exactly the photos people most want organised. |
| One photo missing GPS | Not treated as travel. A single missing reading must not split an afternoon in half. |
| No capture date | Left unassigned rather than guessed at — `pyimgtag events list --unassigned`. |

**Fixing dates stored by older versions.** Until #475 stopped the fallback to
the file's own creation or modification time, a photo with no recorded capture
date was stored with the day it was copied — two June screenshots could become a
"15 November 2026" event and turn up under `query --year 2026`. The stored row
cannot tell that date from a real one, so re-read them from the files:

```bash
pyimgtag events detect --refresh-dates          # re-read every capture date, then cluster
pyimgtag events list --unassigned               # the photos that turned out to be undated
```

`--refresh-dates` reads each file's EXIF/XMP date the way `run` does now (a
clip's QuickTime/MP4 header date when EXIF has none) and rewrites only
`image_date`, so `query --year/--month`, the timeline and the events all follow.
It calls no model and no geocoder, and it leaves the size/mtime columns alone,
so the next `run` still skips the files. A file that is gone, or a clip that
cannot be read without ffprobe, keeps its stored date. It prints how many dates
changed and how many photos are now undated.

**Names.** Every event gets a deterministic name immediately (`Lisbon — June
2024`), so naming is optional rather than a prerequisite:

```bash
pyimgtag events name                            # better names from a local text model
pyimgtag events name --fallback-only            # keep the generated ones
pyimgtag events rename 12 "Anniversary dinner"
```

The prompt carries **metadata only** — dates, places, common tags, event hints,
named people — never image bytes. That is what makes naming cheap enough to run
over a whole library, and it means no photo reaches a backend that never saw
one. A name you set by hand is never overwritten by a later `events name`.

> **Backend support:** naming currently runs against `--backend ollama` only.
> The cloud clients are vision clients — their payloads are built around an
> image part — so a text-only call needs work that is not done yet. A cloud
> backend says so and leaves the generated names in place.

**Albums.**

```bash
pyimgtag events apply --export-dir ~/Albums     # a folder per event (symlinks)
pyimgtag events apply --export-dir ~/Albums --copy
pyimgtag events apply --photos-albums           # Apple Photos albums (macOS)
pyimgtag events apply --write-keywords          # Event/<name> into the file's metadata
```

`--export-dir` symlinks by default: an album of 4,000 photos should not double
the library's size to exist. Two events that share a generated name — the
consecutive days of one trip do — get distinct folders rather than silently
merging. You can repeat the command: it skips the links and copies it made
before. With `--copy` it knows a copy only while the photo is unchanged. After
you edit or tag the photo, the next run adds a second copy. The command exits 1
when a link or a copy failed, also when others worked. `--copy` skips photos that
may be only in iCloud; a link to one is made and works when the photo is back.
Any other photo that is missing from disk gets no new link or copy. It is named
and counted as failed. That includes the photos of a library that is not there, as
when its drive is not connected. It is so on a repeat too: the link or copy that
an earlier run made stays, but the command exits 1.

`--photos-albums` adds **album membership only**. Nothing is moved, renamed or
deleted in your Photos library, so it is safe to run against a curated one.
The first of several events that share a name keeps the plain album name; each
later one gets its date or its id added. The command exits 1 when an album
failed, also when others worked.

Events compose with the rest of the query surface:

```bash
pyimgtag query --event 12 --format paths
```

Re-running `detect` is safe and incremental: an event still holding most of its
photos keeps its id, so a rename — or an album built from it — survives new
photos arriving.

#### `pyimgtag watch` — continuous tagging

`run` is a batch; `watch` is the loop around it. Every `--interval` seconds
(default 300) it re-scans the source and pushes files that are **new or
changed** through the exact same incremental pipeline as
`run --skip-existing` — same Nominatim rate limit, same write-back gating,
same dedup, same dashboard. Nothing is re-implemented.

```bash
pyimgtag watch --input-dir ~/Pictures/exported                 # foreground, every 5 min
pyimgtag watch --input-dir ~/Pictures --interval 60 --no-web   # terminal-only, every minute
pyimgtag watch --photos-library ~/Pictures/Photos\ Library.photoslibrary --interval 900
pyimgtag watch --input-dir ~/Pictures --write-exif --backend openai   # any run flag works
```

- **Stability gate** — a file is processed only after its size and mtime are
  unchanged across two consecutive polls, so half-copied imports are never
  tagged. Changed files (new size/mtime) are re-processed; unchanged ones
  never hit the model again. A file that errored is not retried until it changes.
- **One watch per DB** — a lock file next to the progress DB
  (`progress.db.watch.lock`). A second `watch` on the same DB exits non-zero
  naming the holder's PID. The system frees the lock when the process ends, so
  a file left by a crash or a restart never blocks the next start.
- **Graceful stop** — Ctrl-C, SIGTERM, or the dashboard **Stop** button let
  the in-flight image finish, commit the DB, and release the lock. The
  dashboard shows a `watching` state with per-cycle counters.
- Each cycle logs one line: `[watch] cycle 12: checked 4,213 · pending 2 · new 12 · tagged 12 · errors 0`
  (`pending` = files seen once but not yet stable).
- `--max-cycles N` exits after N polls (handy for cron or smoke tests).
  `--dry-run` / `--no-cache` are rejected — watch needs the progress DB.

##### Run it as a service

```bash
# macOS — writes ~/Library/LaunchAgents/com.pyimgtag.watch.plist and `launchctl load`s it
pyimgtag watch --input-dir ~/Pictures/exported --interval 600 --install-service

# Linux — writes ~/.config/systemd/user/pyimgtag-watch.service and `systemctl --user enable --now`s it
pyimgtag watch --input-dir ~/Pictures/exported --interval 600 --install-service

# Windows — prints a Register-ScheduledTask line for an elevated PowerShell; no automation
pyimgtag watch --input-dir C:\Photos --install-service

# Remove exactly what install created (unit file + unload/disable), nothing else
pyimgtag watch --uninstall-service
```

The unit embeds the flags you passed, with absolute paths (minus `--install-service`),
runs `<current python> -m pyimgtag watch …` so it does not depend on PATH,
sets `PYIMGTAG_NO_WEB=1`, and restarts on failure. Logs go to
`~/Library/Logs/pyimgtag-watch.log` (macOS) or `journalctl --user -u pyimgtag-watch`
(Linux). An existing unit is never overwritten without `--force`.
If `systemctl`/`launchctl` reports a failure, install and uninstall print
its error and exit 1; a failed uninstall keeps the unit file so it can be
retried, while a job that was never loaded is simply removed.

#### Controlled vocabulary & custom prompts

Tag quality is otherwise at the mercy of whatever word the model picks that
day (`beach` / `seaside` / `shore`). A vocabulary file pins tags to *your*
taxonomy, with two enforcement layers that make the result deterministic
across all backends:

1. **Prompt** — the flattened tag list is embedded as the allowed set.
2. **Post-mapping** — model output is canonicalized: synonym table first,
   then case/whitespace/plural normalization, then (strict mode only)
   drop-with-count.

```yaml
# my-tags.yaml  (YAML needs `pip install 'pyimgtag[vocab]'`; JSON works without it)
tags:
  - beach:
      synonyms: [seaside, shore, coast]
  - hiking
  - family
  - food:
      children: [restaurant, home-cooking, baking]
strict: false        # false: unknown tags kept (and counted); true: dropped (and counted)
```

```bash
pyimgtag run --input-dir ~/Pictures --vocabulary my-tags.yaml
#   ... --- Vocabulary ---  Exact matches / Mapped / Kept off-vocab, with raw -> canonical counts

# With --output-json the raw -> canonical counts are also written next to it:
pyimgtag run --input-dir ~/Pictures --vocabulary my-tags.yaml --output-json out.json
#   -> out.json (results) + out.vocabulary.json (vocabulary + mapping counts)

# Hierarchy roll-up: match "food" and every child (restaurant, home-cooking, baking)
pyimgtag query --tag food --include-children --vocabulary my-tags.yaml

# Custom prompt template — copy the default, edit the domain wording, pass it back.
# Placeholders: {context} {vocabulary} {language} {max_tags} {fields}; the JSON-schema
# block ({fields}) is validated or injected so a custom domain can never break parsing.
pyimgtag prompt show > birding-prompt.txt
pyimgtag run --input-dir ~/Pictures/birds --prompt-template birding-prompt.txt

# Output language (model-dependent). With --vocabulary only the summary is localized.
pyimgtag run --input-dir ~/Pictures --tag-language ru
```

Vocabulary spec: a top-level `tags` list where each entry is a tag name or a
one-key mapping `{name: {synonyms: [...], children: [...]}}` (children nest
recursively), plus an optional `strict` boolean. Names, synonyms and model
tags are all compared lower-cased with collapsed whitespace. Validation errors
name the file and line (parse errors) or the entry path (structural errors).
`PYIMGTAG_VOCABULARY` / `PYIMGTAG_PROMPT_TEMPLATE` provide defaults for
daemon-style use; flags win over env. A worked birding example lives in
[`examples/vocabularies/`](examples/vocabularies/) with
[`examples/12_controlled_vocabulary.sh`](examples/12_controlled_vocabulary.sh).

#### `pyimgtag insights` — library report

Answers "so… what's in my library?" after a run. Pure SQL aggregation over
the progress DB — no model calls, runs in well under a second even on a
100k-photo database.

```bash
# Compact terminal summary (fits in 100 columns)
pyimgtag insights

# Self-contained HTML report: inline CSS, base64 thumbnails of the top
# judged photos, zero external requests — one file you can archive or share
pyimgtag insights --output report.html

# Machine-readable (schema_version is bumped on incompatible changes)
pyimgtag insights --format json

# Longer top-N lists, no thumbnails (no image files are read at all)
pyimgtag insights --top 25 --output report.html --no-thumbnails
```

Sections appear only when the DB has data for them:

| Section | What it shows |
|---|---|
| Overview | totals by status, size on disk, oldest/newest capture date |
| Time | photos per year / month, busiest month and day |
| Places | top countries / regions / cities, location coverage % |
| Content | top tags, scene categories, emotional tones, event hints, has-text share |
| People | named people by photo count with a per-year breakdown (needs named faces) |
| Quality | judge score histogram, average, coverage %, top photos (needs `judge` scores) |
| Housekeeping | delete/review candidates with reclaimable bytes, duplicate groups and their reclaimable bytes, untagged remainder, errors |

The same report lives in the webapp at `/insights`, with an **Export HTML**
button that downloads the identical standalone file.

#### `pyimgtag dedup` — finding and resolving duplicates

Answers "which of these 60k photos are the same shot, and which copy should I
keep?". It reuses data pyimgtag already has: the perceptual hash (visual
identity), judge scores (which copy is best), and resolution/size/format
(tie-breakers). Requires nothing new except `send2trash` for the optional
delete path (`pip install 'pyimgtag[dedup]'`).

```bash
# 1. Hash every DB row that still needs it and build the group plan
pyimgtag dedup scan                    # threshold 5 = near-identical copies
pyimgtag dedup scan --threshold 8      # 6-10 also groups bursts
pyimgtag dedup scan --rehash           # recompute hashes that already exist

# 2. Look at the plan
pyimgtag dedup list                    # id, kind, count, best pick, reclaimable
pyimgtag dedup list --format json

# 3. Act, in increasing order of commitment
pyimgtag dedup resolve                             # print the plan, change nothing
pyimgtag dedup resolve --move-to ~/pyimgtag-duplicates   # reversible quarantine
pyimgtag dedup resolve --delete --yes              # OS trash, needs both flags
pyimgtag dedup undo                                # move quarantined copies back
```

**Safety model — graduated, and never destructive by default:**

1. **Report-only is the default.** `dedup resolve` with no action flag prints
   the full plan and touches neither disk nor the plan itself. `--dry-run`
   forces the same behaviour when an action flag is present.
2. **Move is the recommended action.** `--move-to DIR` relocates each losing
   copy to `DIR` + its original path (`/a/b/c.jpg` → `DIR/a/b/c.jpg`), records
   where it went, and marks the group resolved. `pyimgtag dedup undo` puts
   every file back and un-resolves the group. If the quarantine is not
   reachable (an unplugged drive) undo keeps the record and asks you to
   reconnect. Only if you are sure you deleted that folder (not just unmounted
   it or mounted it under another name),
   `pyimgtag dedup undo --group ID --forget-missing` forgets those copies so the
   group can be planned again; it never forgets while the library folder itself
   is unreachable too. Undo never overwrites: if another photo has taken the
   name, the copy stays in the quarantine until you rename one of them, and
   the record stays even when the quarantine is not reachable.
   Undo brings back the file only. If `cleanup-drift --prune` ran in between,
   the tags, score and faces of that photo are gone from the database; `run`
   tags it again.
3. **Trash is opt-in twice.** `--delete` needs `--yes` and uses `send2trash`
   (the OS trash) — pyimgtag never calls `os.remove` on your photos. Undo can
   clear the DB record but cannot un-trash files; restore those from the trash.
   Right before each move or trash both pictures are read again and compared,
   by the command and by the `/dedup` page. A copy stays where it is, and the
   command exits 1, when the copy to keep is gone, when either picture changed
   since the scan, or when the two are not alike any more. A group with a copy
   whose size in pixels is not known is skipped. Scan again to get a new plan.
4. **Apple Photos originals are never touched on disk.** Any path inside a
   `.photoslibrary` bundle is recorded with the `tag` action instead; with
   `--write-back` on macOS the keyword `pyimgtag:duplicate` is added to the
   photo so you can collect them in a smart album and delete them from Photos.
   An original that is only in iCloud cannot be compared, so it is not marked
   and its group stays open. Download it in Photos, then run `resolve` again.
   If you deleted that original for good, `cleanup-drift --prune` removes it
   from the database while that library is open in Photos, and once no photo of
   it is in *Recently Deleted* any more. Photos that are only in iCloud stay.

**Best-pick ranking** is deterministic and documented, applied in this order:

| # | Criterion | Rule |
|---|---|---|
| 1 | `score` | judge score, highest first (a missing score ranks as -1) |
| 2 | `resolution` | width × height, largest first |
| 3 | `size` | file size in bytes, largest first |
| 4 | `format` | RAW (`cr2 nef arw dng raf orf rw2`) > HEIC/HEIF > JPEG > TIFF > PNG |
| 5 | `mtime` | oldest modification time first |
| 6 | path | final tie-break, so the choice never depends on row order |

`--prefer` reorders it: `--prefer resolution,score` puts resolution first and
keeps the remaining criteria in their default relative order. An unknown name
is a parser error. **Run `pyimgtag judge` before `dedup`** — without scores the
ranking falls back to pixels and bytes, which is a materially worse signal.

Groups are stored in the DB, so rescans are incremental: a group you already
resolved is frozen (never rewritten, and its photos never reappear in a new
plan), while unresolved groups are rebuilt on every scan and keep their id, so
a newly imported photo joins the group it matches. Groups whose members are all
within distance 5 are labelled `duplicate`; looser ones are `burst`.

The same workflow lives in the webapp at `/dedup`.

#### Optional Rust acceleration for duplicate grouping

From a source checkout with a Rust toolchain, install the local extension
in the same Python environment as pyimgtag. Enable it for a scan with

```bash
python -m pip install ./native
PYIMGTAG_RUST_DEDUP=1 pyimgtag dedup scan --threshold 8
```

The same setting works with `run --dedup`. Leave it unset to use Python.
The accelerator only groups cached or freshly computed hashes. Image decoding,
keeper selection, database writes and file safety checks stay in Python.
Small batches, mixed hash widths, unsupported plans and missing extensions
automatically use the Python implementation. See [the native build notes](native/README.md)
for limits and parity tests.

#### `pyimgtag faces` — face detection, clustering, naming

The face workflow chains a handful of sub-actions. Detection, clustering,
review, apply, and the UI work cross-platform on `--input-dir` folders; the
Apple Photos sources (`--photos-library`, `import-photos`, and
`capture-names --live`) require macOS.

```bash
# 1. Detect faces and compute embeddings (also accepts --input-dir on any platform)
pyimgtag faces scan --photos-library ~/Pictures/Photos\ Library.photoslibrary

#    Faster on multi-core machines — fan detection+embedding across processes:
pyimgtag faces scan --photos-library ~/Pictures/Photos\ Library.photoslibrary \
  --quality accurate -j 8        # -j 0 = one worker per CPU core

# 2. Cluster embeddings into person groups (DBSCAN)
pyimgtag faces cluster --eps 0.5 --min-samples 2

# 3. Inspect the clusters from the CLI (--format json: [{"person_id", "label", "confirmed", "face_count"}, ...])
pyimgtag faces review
pyimgtag faces review --limit 50 --offset 50  # persons 51-100, for a long list

# 4. Name the auto clusters — pick whichever fits your library (see table below):
pyimgtag faces import-photos                  # read names from the Photos DB (osxphotos)
pyimgtag faces match-references ~/faces/refs  # match clusters to labeled images
pyimgtag faces capture-names --live --apply   # OCR names off the People-view screenshot

# 5. Write person keywords to image metadata (EXIF or XMP sidecar)
pyimgtag faces apply --write-exif
pyimgtag faces apply --sidecar-only --dry-run

# 6. Manage clusters via the web UI (rename, merge, delete)
pyimgtag faces ui  # serves the unified webapp on http://127.0.0.1:8766
```

The `faces ui` person grid can **sort by face count** (most / fewest faces)
or name, and supports **multi-select** to confirm or delete several people
at once. Selecting unassigned faces lets you create a new person or assign
them to an existing one.

**Scan quality & speed.** `scan` takes a `--quality {fast,balanced,accurate}`
preset (default `balanced`) plus granular overrides `--detection-model {hog,cnn}`,
`--max-dim`, `--upsample`, `--num-jitters`, `--min-face-size`, `--extensions`,
and `--limit`. `accurate` re-samples each face 10× when encoding — the slow
part — so on a large library combine it with **`--jobs`/`-j N`** to run detection
+ embedding across CPU cores (workers do the CPU work; the main process does all
DB writes). `-j 0` auto-picks the core count; the default `-j 1` is serial and
unchanged. Already-scanned images are skipped, so re-runs resume. Same dashboard
flags as `run` / `judge` (`--web` / `--no-web` / `--web-host` / `--web-port` /
`--no-browser`).

**Naming the clusters.** Three ways to turn "Person 7" into real names; all are
conservative (they leave trusted/named people untouched) and reuse the same
embedding matcher:

| Command | Gets names from | Needs | Best when |
|---|---|---|---|
| `import-photos` | the Apple Photos library DB via osxphotos (AppleScript/photoscript fallback) | `[photos-db]`, macOS | Photos already has your people named |
| `match-references <dir>` | a folder of labeled images (`Alice.jpg` or `Alice/01.jpg`) | `[face]` | you have a few clean reference shots per person |
| `capture-names` | OCR of a People-grid screenshot (`--screenshot FILE`, or `--live` to grab it now) | `[ocr]` + `[face]`, macOS | AppleScript enumeration fails (the `-2741` error) and you'd rather screenshot than curate files |

`match-references` and `capture-names` are **dry-run by default** — add `--apply`
to write the names, `--threshold` to tune match strictness. `capture-names` also
accepts `--languages ru-RU,en-US` to steer Vision OCR for non-Latin names, and
`--save-screenshot PATH` to keep a `--live` capture.

> **`--live` needs Screen Recording permission.** Programmatic window capture
> requires it — grant it to your terminal under *System Settings → Privacy &
> Security → Screen Recording*, then retry. (`--live` captures the Photos window
> by its window id, so it works even on secondary displays.) If you'd rather not
> grant it, take the screenshot yourself (Cmd-Shift-4, then Space, click the
> Photos window) and pass `--screenshot PATH` — that path needs no permission.

The `[face]` extra is required for all detection/embedding, and brings the
model files with it (see
[Face features: where the model files come from](#face-features-where-the-model-files-come-from)). `import-photos` additionally needs `[photos-db]` (`pip install
'pyimgtag[photos-db]'`). With `--library PATH` it reads that library or fails:
it never takes the names from the one that is open in Photos instead.
`capture-names` additionally needs `[ocr]` (`pip install
'pyimgtag[ocr]'`, macOS only).

#### `pyimgtag review` — launch the local review UI

```bash
# Browse the progress DB, edit tags, change cleanup class
pyimgtag review                      # serves on http://127.0.0.1:8765
pyimgtag review --port 9000 --no-browser
```

This serves the **same** unified webapp as `run --web`, just bound to a
different default port. See [Local webapp](#local-webapp) below for the
full page list. Requires the `[review]` extra (`pip install
'pyimgtag[review]'`).

#### `pyimgtag mcp` — serve the library to AI assistants

```bash
# Read-only stdio MCP server over the default DB
pyimgtag mcp

# A specific database, with the gated write tools and an export folder
pyimgtag mcp --db ~/photos.db --enable-writes --export-root ~/photo-exports
```

Requires the `[mcp]` extra (`pip install 'pyimgtag[mcp]'`). See
[MCP server](#mcp-server) below for client config and the tool reference.

#### `pyimgtag tags` — manage tags

```bash
# List all tags with image counts
pyimgtag tags list
pyimgtag tags list --format json   # [{"tag": "beach", "count": 12}, ...]; [] when empty

# Rename a tag across all images
pyimgtag tags rename old-name new-name

# Delete a tag from all images
pyimgtag tags delete unwanted-tag --dry-run

# Merge one tag into another
pyimgtag tags merge source-tag target-tag
```

#### `pyimgtag preflight` — check prerequisites

```bash
# Verify Ollama, model, and source path
pyimgtag preflight --input-dir ~/Pictures/exported
```

Ollama, the model and the source path are required: if one fails the line
reads `[FAIL]` and the exit code is 1. exiftool and ffmpeg are optional
(`[WARN]`, exit code unaffected): tagging works without them, but exiftool
is needed for `--write-exif` (and RAW files without rawpy) and ffmpeg for
`--include-video`. A check that could not run because an earlier one failed
reads `[SKIP]`.

#### `pyimgtag judge` — score photo quality

Score each image with a single overall quality score — an **integer on a 1–10 scale** — plus a short natural-language `reason` written by the model. The prompt asks the model to weigh impact/creativity/storytelling, technical quality, and composition, but only the one score and the reason are returned. Outputs a ranked list. Uses the same pluggable vision backends as `run` — local Ollama by default, or `--backend anthropic` / `openai` / `gemini`.

```bash
# Score all images in a folder
pyimgtag judge --input-dir ~/Pictures/exported

# Only show photos scoring 7 or above
pyimgtag judge --input-dir ~/Pictures/exported --min-score 7

# Verbose output (score plus the model's reason)
pyimgtag judge --input-dir ~/Pictures/exported --limit 20 --verbose

# Sort by filename instead of score
pyimgtag judge --input-dir ~/Pictures/exported --sort-by name

# Score Photos library
pyimgtag judge --photos-library ~/Pictures/Photos\ Library.photoslibrary \
  --limit 50 --min-score 8

# Save full ranking to JSON
pyimgtag judge --input-dir ~/Pictures/exported \
  --output-json ranking.json
```

Every run that starts scoring ends with a summary on stderr: the counters
(scanned, judged, skipped as already judged, below the minimum score, model
failures) and one verdict line. A run where every model call failed says so
and exits 3.

```
--- Summary ---
  Scanned:          6
  Judged:           6
  Skipped (judged): 0
  Below min score:  6
  Model failures:   0
Judged 6 photo(s): 0 at or above 7.
```

**Sample output (brief mode):**
```
[1/5] golden_hour.jpg → 9/10 outstanding
[2/5] portrait.jpg → 7/10 solid
```

**Sample output (--verbose):**
```
[1/5] golden_hour.jpg
  Score:   9/10
  Reason:  Golden light over the cityscape; strong composition but slight haloing on edges.
```

**Judge flags:**

| Flag | Default | Description |
|---|---|---|
| `--input-dir PATH` | — | Exported image folder |
| `--photos-library PATH` | — | Apple Photos library *(macOS only)* |
| `--limit N` | unlimited | Max images to score |
| `--extensions EXT,...` | `jpg,jpeg,heic,png,tif,tiff,webp` | File types |
| `--min-score SCORE` | — | Only show images scoring ≥ SCORE |
| `--sort-by score\|name` | `score` | Final sort order |
| `--output-json FILE` | — | Write ranked results to JSON |
| `--verbose` / `-v` | false | Show the model's reason for each score |
| `--no-recursive` | false | Do not scan subdirectories |
| `--backend ollama\|anthropic\|openai\|gemini` | `ollama` | Vision-model backend (same as `pyimgtag run`) |
| `--model NAME` | backend-specific | Model name; defaults `gemma4:e4b` / `claude-sonnet-4-6` / `gpt-4o-mini` / `gemini-1.5-flash` |
| `--ollama-url URL` | `http://localhost:11434` | Ollama API URL (used when `--backend=ollama`) |
| `--api-base URL` | provider default | Override the cloud-API base URL (anthropic / openai / gemini) |
| `--api-key KEY` | env var | Cloud-API key; defaults to the provider's conventional env var |
| `--max-dim N` | `1280` | Max image dimension before resize |
| `--timeout N` | `120` | Request timeout (seconds) |
| `--db PATH` | `$PYIMGTAG_DB`, else `~/.cache/pyimgtag/progress.db` | Progress DB path; judge scores share the same DB as `run` |
| `--skip-judged` | false | Skip images that already have a row in `judge_scores` |
| `--jobs N` / `-j N` | `1` | Concurrent model requests; `0` = auto. See [Parallel tagging](#parallel-tagging--j) |
| `--max-rps RPS` | unlimited | Cap model requests per second across all workers |
| `--include-video` | false | Also score video clips (uses the middle frame via `ffmpeg`/`ffprobe`) |
| `--video-extensions EXTS` | `mp4,mov,m4v` | Comma-separated video extensions when `--include-video` is set |
| `--write-back` | false | Write the score keyword back to Apple Photos *(macOS + `--photos-library` only)* |
| `--write-back-mode overwrite\|append` | `overwrite` | Whether write-back replaces or merges keywords |
| `--web` / `--no-web` / `--web-host` / `--web-port` / `--no-browser` | — | Same dashboard flags as `pyimgtag run` (default port `8770`) |

### Exit codes

`pyimgtag run` and `pyimgtag judge` report how a run went through their exit
code, so cron jobs, `watch` wrappers and CI can tell a dead run from a quiet one:

| Code | Meaning |
|---|---|
| 0 | at least one item succeeded (and, for `run`, at least one requested write succeeded), or nothing needed processing |
| 1 | interrupted, or a setup error detected by the command (for example Ollama not reachable, or the model not pulled) |
| 2 | argparse usage error (an unknown flag, a missing required argument) |
| 3 | at least one item was attempted and **every** attempt failed at the model |
| 4 | `run` only: tagging worked, but **every** metadata write that was asked for (`--write-exif`, `--sidecar-only`, `--write-back`) failed — e.g. exiftool missing or a read-only folder. Repair the cause, then run again with `--resume-from-db`: it writes the stored tags without a model call |

A partial failure (some images tagged, some not) is still `0`; for `run` the
summary's `Model failures` line counts them. Likewise a run where some writes
succeeded is `0`, with the rest counted under `Write failures` / `Photos
failures`; `--dry-run` writes nothing and never returns `4`. The write targets
count together: with `--write-exif --write-back`, one successful write of either
kind keeps the run at `0`. When `judge` cannot score an image
it says why, e.g. `judge failed (request failed: HTTP 500), skipping`, and the
photo keeps the score it had. A reply without a score from 1 to 10 counts as a
failure too. A video
clip that cannot be decoded (no ffmpeg) counts as a failed attempt too, so a run
over only undecodable clips also exits `3`. `pyimgtag watch` keeps looping
through cycles where every call or every write failed (its cycle line shows
`write failures`); codes `3` and `4` are for a one-shot `run` from cron or a
script.

### Sample verbose output

```
[1/50] sunset_beach.jpg
  Path:     /Users/me/Pictures/exported/sunset_beach.jpg
  Date:     2026-04-01 14:30:00
  Tags:     sunset, beach, ocean, waves, sand
  Summary:  golden hour sunset over the Pacific
  Scene:    outdoor_leisure
  Tone:     positive
  Cleanup:  keep
  Event:    outing
  Signif.:  high
  GPS:      37.7749, -122.4194
  Location: San Francisco, California, United States
  Status:   ok

--- Summary ---
  Scanned:           200
  Processed:         50
  Skipped (date):    0
  Skipped (no GPS):  0
  Skipped (no file): 0
  Model failures:    2
  Geocode failures:  0
```

### Output schema

Each result (JSON/CSV) includes:

| Field | Description |
|---|---|
| `file_path` | Full path to image |
| `file_name` | Filename |
| `source_type` | `directory` or `photos_library` |
| `is_local` | Whether the original file is available locally |
| `media_type` | `image` or `video` |
| `duration_sec` | Clip duration in seconds (`null` for still images) |
| `image_date` | EXIF capture date; empty when the file records none (the file's own creation or modification time is never used). Rows tagged by an older version may hold a file-copy date — `pyimgtag events detect --refresh-dates` re-reads them without the model |
| `tags` | 1-5 vision model tags |
| `scene_summary` | Short scene description |
| `scene_category` | `indoor_home`, `indoor_work`, `outdoor_leisure`, `outdoor_travel`, `transport`, `other` |
| `emotional_tone` | `positive`, `neutral`, `negative`, `mixed` |
| `cleanup_class` | `keep`, `review`, `delete` |
| `has_text` | Whether image contains readable text |
| `text_summary` | Extracted text summary (if `has_text`) |
| `event_hint` | `outing`, `gathering`, `work`, `travel`, `daily`, `other` |
| `significance` | `high`, `medium`, `low` |
| `gps_lat` / `gps_lon` | EXIF GPS coordinates |
| `nearest_place` | Village/town/suburb |
| `nearest_city` | City |
| `nearest_region` | State/region |
| `nearest_country` | Country |
| `nearest_country_code` | ISO 3166-1 alpha-2 code, lowercase (`ch`) |
| `processing_status` | `ok` or `error` |
| `error_message` | Error details if any |
| `phash` | Perceptual hash (when `--dedup` used) |

### Judge output schema

Results from `pyimgtag judge --output-json` use a different structure:

| Field | Description |
|---|---|
| `file_path` | Full path to image |
| `file_name` | Filename |
| `score` | Overall score (integer 1–10) |
| `weighted_score` | Same integer 1–10 score (compatibility alias for `score`) |
| `reason` | The model's natural-language justification for the score (2–4 sentences) |
| `verdict` | Legacy field — **empty string** for new runs; populated only for rows produced by the old 13-criterion prompt |
| `core_score` / `visible_score` | Legacy compatibility values — for new runs both equal `score` |

## Architecture

```
src/pyimgtag/
  main.py              CLI entry point and subcommand dispatch (thin)
  models.py            Data classes (ExifData, TagResult, GeoResult, ImageResult)
  scanner.py           Directory and Photos library scanning
  exif_reader.py       EXIF GPS + date extraction (exiftool + Pillow)
  ollama_client.py     Ollama vision API client (rich structured response)
  cloud_clients.py     Anthropic / OpenAI / Gemini vision-API adapters
  geocoder.py          Nominatim reverse geocoder with disk cache
  filters.py           Date filter logic
  output_writer.py     JSON/CSV/JSONL output
  progress_db.py       SQLite progress DB with versioned migrations
  db_location.py       --db / PYIMGTAG_DB resolution
  mcp_server.py        MCP tool surface over the DB (read-only by default, gated writes)
  applescript_writer.py  Apple Photos keyword/description write-back
  _face_dep_check.py   Preflight for face_recognition; auto-downloads model files via _face_model_cache
  face/                Face detection, embedding, clustering, OCR (`ocr.py`), thumbnails, Photos import
  search/              CLIP ONNX semantic search (`embedder.py`, `model_cache.py`, `indexer.py`)
  db/                  SQLite persistence package (image/face/judge/insights/dedup/map/search/events DBs)
  dedup.py             Perceptual hash duplicate detection
  heic_converter.py    HEIC to JPEG conversion (macOS sips)
  cache.py             Simple JSON disk cache
  judge_scorer.py      Compatibility score helper (passes through the single 1–10 score)
  preflight.py         Shared preflight helpers
  commands/
    run.py             `pyimgtag run` handler
    judge.py           `pyimgtag judge` handler
    db.py              `pyimgtag status/reprocess/cleanup` handlers
    query.py           `pyimgtag query` handler
    tags.py            `pyimgtag tags` handler
    faces.py           `pyimgtag faces` (scan [--jobs] / cluster / review / apply / import-photos / match-references / capture-names / ui)
    preflight_cmd.py   `pyimgtag preflight` handler
    review_cmd.py      `pyimgtag review` handler
    mcp_cmd.py         `pyimgtag mcp` handler (stdio MCP server)
  webapp/
    __main__.py        `python -m pyimgtag.webapp` standalone uvicorn launcher
    unified_app.py     FastAPI app composition + `/health` endpoint
    local_security.py  Loopback Host + same-origin checks shared by both apps
    nav.py             Shared nav shell + design system
    routes_review.py   `/review` router (browse / edit / lightbox)
    routes_faces.py    `/faces` router (cluster management UI)
    routes_tags.py     `/tags` router
    routes_query.py    `/query` router
    routes_judge.py    `/judge` router (rating grid + filter/sort)
    routes_edit.py     `/edit` router (bulk-delete from Photos)
    routes_about.py    `/about` router (version / update check / wiki)
    dashboard_server.py / server_thread.py / bootstrap.py
                       In-process dashboard for `run` / `judge` / `faces scan`
```

## Development

```bash
pip install -e ".[dev,lint,security]"

pytest tests/ -v
ruff format src/ tests/ && ruff check src/ tests/ --fix
python -m mypy src/pyimgtag/
python -m bandit -r src/pyimgtag/ -c pyproject.toml
pre-commit install && pre-commit run --all-files
```

### Pre-PR smoke (`tests/e2e/`)

The `pr-tests` GitHub Actions workflow runs unit tests **and** a
Playwright Chromium smoke that boots the dashboard on every PR. To run
the same checks locally before pushing:

```bash
# Installs deps + Chromium, starts the app on :8000, waits for /health,
# runs unit tests, runs the Playwright smoke, then stops the app cleanly.
scripts/test-smoke-local.sh

# Custom port / visible browser:
PORT=8765 scripts/test-smoke-local.sh
PYIMGTAG_E2E_HEADLESS=0 scripts/test-smoke-local.sh
```

The smoke test auto-discovers every link in the top nav, clicks each
one, and fails the run on **any** of: HTTP 5xx, an uncaught JS error,
a `console.error`, a blank page, or a heading-less page.

**Inspecting failures.** When a smoke test fails — locally or in CI —
artefacts land under `tests/e2e/artifacts/<test-id>/`:

| File | What it shows |
| --- | --- |
| `screenshot.png` | full-page PNG of the page when the assertion fired |
| `trace.zip` | Playwright trace — open with `playwright show-trace trace.zip` for DOM, network log, and per-step screenshots |
| `app.log` (parent dir) | uvicorn access log + tracebacks from the dashboard process |

CI uploads the same `tests/e2e/artifacts/` directory as a workflow
artifact named `pr-tests-artifacts`. Download it from the failed
run's "Artifacts" panel on GitHub.

**Required checks.** A PR can merge once the `Unit + E2E smoke` job in
the `pr-tests` workflow passes (alongside the existing `Python
package` matrix and CodeQL).

## Database upgrades

The progress database carries a schema version. When a newer pyimgtag opens an
older database, it first copies the file to `<db>.bak-v<old version>` (for
example `progress.db.bak-v15`), then applies the pending migrations. The
upgrade is stored in one step: if it is stopped, the database keeps its old
schema and data, and the next start does it again. Only the most recent backup
is kept. A new, empty or already-current database gets none, and an older backup
stays where it is.
Set `PYIMGTAG_NO_MIGRATION_BACKUP=1` to skip the copy.

Copy and upgrade happen while one process holds the database. Another pyimgtag
that opens it meanwhile waits for up to 60 seconds and finds the work done; if it
cannot get in, it says that the database is locked and changes nothing. Ctrl-C
ends the wait. Stop an
older pyimgtag that is still running (`watch`, `review`) before you upgrade: it
does not follow these rules.

An older pyimgtag refuses a database written by a newer one rather than
running against a schema it does not know:

```text
Error: database ~/.cache/pyimgtag/progress.db has schema v20, but this pyimgtag supports up to v19. Upgrade pyimgtag, or point --db at another file.
```

To go back to an older release, stop every pyimgtag process (CLI, dashboard,
`watch`), remove the write-ahead log files next to the database so SQLite
cannot replay newer changes onto the restored copy, then restore the backup:

```bash
cd ~/.cache/pyimgtag
rm -f progress.db-wal progress.db-shm
cp progress.db.bak-v15 progress.db
```

If the backup cannot be written (a full disk, a read-only folder), the
database is left unmigrated and the command exits with an error that names
`PYIMGTAG_NO_MIGRATION_BACKUP`.

## Resume and Enrichment

Rerunning `pyimgtag run` on an already-processed library normally skips unchanged files.
With `--resume-from-db`, those files are re-hydrated from the database instead of being
silently skipped, so their results still appear in output files and the `--write-back` path
runs again.

Only **local enrichment** is repeated (EXIF, reverse geocoding). The AI model is not called again.

```bash
# Normal run — first pass, all files sent to Ollama
pyimgtag run --photos-library ~/Pictures/Photos\ Library.photoslibrary \
             --db ~/my-progress.db --write-back

# Resume after interruption — unchanged files load from DB, only new files hit Ollama
pyimgtag run --photos-library ~/Pictures/Photos\ Library.photoslibrary \
             --db ~/my-progress.db --write-back --resume-from-db

# Threaded resume — cached-item enrichment runs in a background thread
# while the main thread continues sending new files to Ollama
pyimgtag run --photos-library ~/Pictures/Photos\ Library.photoslibrary \
             --db ~/my-progress.db --write-back --resume-from-db --resume-threaded
```

A file is eligible for DB resume if:
- Its size and modification time have not changed since the last run.
- The cached entry has at least one tag.

For the fastest possible resume over a large, mostly-tagged library, use
`--skip-existing` instead. It fully skips any unchanged photo that already has
a usable result in the DB (status `ok` + non-empty tags) — no EXIF re-read,
geocoding, write-back, or DB rewrite. Skipped photos are **not** re-written
even with `--write-back` / `--write-exif`. `--skip-existing` takes precedence
over `--resume-from-db` and is ignored when `--no-cache` is set.

```bash
# Fastest resume — fully skip photos already complete in the DB
pyimgtag run --photos-library ~/Pictures/Photos\ Library.photoslibrary \
             --db ~/my-progress.db --skip-existing
```

Use `pyimgtag reprocess --db ~/my-progress.db --yes` to force a full re-run for all files,
or `pyimgtag reprocess --db ~/my-progress.db --status error` to retry only failed files.

## Parallel tagging (`-j`)

`run` and `judge` send one model request at a time by default. `-j/--jobs N`
raises that to `N` in-flight requests — the single biggest wall-clock win on a
large library, because the model call dominates every other cost.

```bash
# 4 concurrent model calls against a local Ollama
pyimgtag run --input-dir ~/Pictures/exported -j 4

# Cloud backends parallelise further; --max-rps is the safety valve
pyimgtag run --photos-library ~/Pictures/Photos\ Library.photoslibrary \
             --backend anthropic -j 8 --max-rps 4

# Same flag on judge (and on watch, which inherits every run flag)
pyimgtag judge --input-dir ~/Pictures/exported -j 4
```

### Guidance

| Setup | Suggested `-j` | Also set | Notes |
|---|---|---|---|
| Local Ollama (laptop / Mac mini) | `2`–`4` | `OLLAMA_NUM_PARALLEL=<-j>` | One model instance shares the GPU; beyond `OLLAMA_NUM_PARALLEL` extra requests just queue on the server. Watch VRAM — Ollama may unload/reload the model if it cannot fit the parallel KV cache. |
| Remote Ollama on a GPU host | `4`–`8` | `OLLAMA_NUM_PARALLEL=<-j>`, `OLLAMA_MAX_LOADED_MODELS=1` | Network latency overlaps well; raise until images/sec stops improving. Add `--max-rps` if the host is shared. |
| Cloud API (Anthropic / OpenAI / Gemini) | `4`–`8` (`-j 0` = `min(8, CPUs)`) | `--max-rps` at ~80% of your account's limit | 429/503 responses are retried automatically with `Retry-After` or capped exponential backoff (5 attempts, then the image is failed with a clear error — never a hang). |
| Anything, unsure | `-j 0` | — | Auto: `2` for Ollama, `min(8, CPUs)` for cloud backends. |

`--max-rps` is a process-wide token bucket shared by every worker, so it holds
regardless of `-j`. It applies to both cloud and Ollama requests.

### Guarantees at any `-j`

- **Single writer.** Worker threads only compute (EXIF, HEIC/resize, geocode,
  model call). Every SQLite write, output row, progress line, and write-back
  happens on the main thread.
- **Scan order.** JSON, CSV, `--jsonl-stdout`, and EXIF write-back stay in scan
  order via a reorder buffer, so runs are deterministic and diffable.
- **Ctrl-C is safe.** Queued work is cancelled, in-flight requests are drained
  and committed, then the run exits. Resume with `--skip-existing` (or
  `--resume-from-db`) picks up exactly the remainder.
- **Nominatim stays at 1 req/s.** Reverse geocoding is serialised process-wide
  by a shared gate no matter how many workers ask for a lookup; the disk cache
  absorbs repeats and cache hits never wait.
- **Pause still works.** Pausing from the dashboard stops new submissions;
  in-flight calls finish.

Two caveats: `--limit` is honoured to within the in-flight batch (already
submitted images still complete), and `--resume-threaded` has no extra effect
at `-j > 1` — cached rows are hydrated inline, in order, by the main thread.

## Local webapp

`pyimgtag run`, `pyimgtag judge`, and `pyimgtag faces scan` auto-start a
local webapp at http://127.0.0.1:8770 by default. The same unified app
hosts a single top-nav with these pages:

- `/` — Dashboard (live progress, status, quick links).
- `/review` — browse DB entries, edit tags, change cleanup class.
- `/faces` — manage person clusters, rename, merge, delete.
- `/tags` — list, rename, merge, delete tags across the DB.
- `/query` — full-text/tag/scene/judge filters (plus `bbox` / `year` /
  `month` / `day`) with hover thumbnails. *Limit* sets the page size, and
  **Previous** and **Next** page through the rest. The address holds the filters
  and the offset, so reload, Back, Forward and a shared link show the same page
  of the library as it is then. When results have left or joined the list,
  **Next** goes on with what follows the last result on screen in the sort
  order, and says that the results changed. When nothing follows it, **Next**
  loads the current page again.
- `/search` — semantic natural-language photo search over the CLIP index.
- `/events` — browse, rename, and inspect detected events and trips.
- `/judge` — judge-score grid with rating filter / sort / pager.
- `/insights` — library report (totals, time, places, content, people,
  quality, housekeeping) with an Export HTML button for the standalone file.
- `/map` — pan/zoom map of photos with EXIF coordinates, server-side
  clustering, a "N photos not on map" badge, thumbnail popovers into a
  lightbox at leaf zoom, and a "Show as grid" hand-off to `/query?bbox=…`.
  See [Map tiles and privacy](#map-tiles-and-privacy).
- `/timeline` — month histogram of capture dates; click a month for its day
  strip, a day for that day's grid. Bars can be coloured by average judge
  score or cleanup-class share.
- `/dedup` — duplicate/burst groups with side-by-side thumbnails, the best
  pick highlighted with reason badges, per-photo keep toggles, and a gated
  "apply plan" that moves the losers into a quarantine folder (never deletes).
- `/edit` — bulk-delete photos marked `cleanup_class='delete'` from
  Apple Photos (macOS only; gated behind an explicit confirm). It deletes only
  originals of the Photos library that is open in Photos, and finds them by
  their Photos id. Any other marked file, such as an exported photo, is left
  out and stays in the database: Photos can have a different photo of the same
  name. The page says how many are left out. Delete those files yourself. A copy
  of the open library has the same ids, so a photo marked in the copy is deleted
  in the open library. The page shows the library of each photo. It deletes the
  photos that it showed: when other photos are marked by then, it loads the list
  again and asks again. **Do not use the Mac while the job runs.** pyimgtag
  brings Photos to the front, selects each photo and presses its *Delete Photo*
  menu item. When you work in another app or in Photos meanwhile, a photo may
  not be deleted. It is then reported as failed.
- `/about` — installed version, latest PyPI release, update check, wiki links.
- `/health` — plain JSON liveness probe (`{ok, version, db}`); used by
  the pre-PR + CI smoke runners.

The standalone commands continue to work and serve the **same** unified app:

- `pyimgtag review` on http://127.0.0.1:8765 (review at `/review`).
- `pyimgtag faces ui` on http://127.0.0.1:8766 (faces at `/faces`).
- `python -m pyimgtag.webapp` for a bare uvicorn launch — reads `HOST`
  / `PORT` / `PYIMGTAG_DB` / `PYIMGTAG_LOG_LEVEL` from the environment.
  This is the same launch surface used by `scripts/test-smoke-local.sh`
  and the `pr-tests` GitHub Actions workflow.

Flags (apply to `run`, `watch`, `judge`, `faces scan`):

- `--no-web` — terminal-only mode, no server started.
- `--web` — force-enable (overrides `PYIMGTAG_NO_WEB=1`).
- `--web-host HOST` — bind host (default `127.0.0.1`).
- `--web-port PORT` — bind port (default `8770`).
- `--no-browser` — do not auto-open the browser.

Pause semantics are cooperative: the gate is checked before each file so
in-flight Ollama / face-detection requests are never interrupted mid-call.

### Map tiles and privacy

Leaflet is **vendored into the package** (`pyimgtag/webapp/static/leaflet/`,
BSD-2-Clause, served from `/static/leaflet/…`) — the webapp never loads
anything from a CDN, and clustering is a SQL aggregate over your local
database.

The one external request the `/map` page makes is for raster map tiles.
**Tile fetches reveal the regions you look at to the tile host** (by default
`tile.openstreetmap.org`, which sees your IP and the tile coordinates — not
your photos). Two environment variables control this:

| Variable | Default | Purpose |
|---|---|---|
| `PYIMGTAG_MAP_TILES` | `https://tile.openstreetmap.org/{z}/{x}/{y}.png` | Tile URL template. Point it at a LAN or offline tile server to make `/map` fully local. |
| `PYIMGTAG_MAP_TILES_ATTRIBUTION` | `© OpenStreetMap contributors` | Credit line drawn on the map. Most tile providers require one. |

Without internet (or with an unreachable tile server) the page still renders:
you get the clusters, the counts, the popovers, and the lightbox over a blank
background. Only the basemap imagery is missing.

### Populating GPS for an existing library

Coordinates are stored on the image row (migration **v14**). Libraries tagged
before that upgrade have place names but no `gps_lat` / `gps_lon`, so they
show up in the "not on map" badge. Backfill them with:

```bash
pyimgtag run --photos-library ~/Pictures/Photos.photoslibrary --resume-from-db
```

That path re-reads EXIF and fills in only the columns that are still NULL —
**no model calls, no re-tagging**, so it is cheap even on a large library.
Photos genuinely without EXIF GPS stay off the map; that is what the badge
counts.

**Migration note:** the `pyimgtag review` and `pyimgtag faces ui` commands
now serve the unified app, so the URL paths have shifted. Bookmarks that
used `http://localhost:8765/api/stats` should be updated to
`http://localhost:8765/review/api/stats`.

**Security note:** The review server has no authentication. It is designed for single-user, localhost use only. The default `--host 127.0.0.1` / `--web-host 127.0.0.1` binding is safe. Do **not** change the host to `0.0.0.0` on a shared or networked machine — anyone who can reach the port can delete your photos. There is no CSRF protection. The `/edit` page performs irreversible operations on your Photos library.

## MCP server

`pyimgtag mcp` speaks the [Model Context Protocol](https://modelcontextprotocol.io)
over stdio, so Claude Desktop, Claude Code, and any other MCP client can query
the tagged library in natural language. Everything runs locally: the assistant
sees metadata and small thumbnails, never your full-resolution originals.

```bash
pip install 'pyimgtag[mcp]'
pyimgtag mcp                      # read-only, default DB
pyimgtag mcp --db ~/photos.db     # a specific library
```

### Client configuration

Claude Desktop (`claude_desktop_config.json`):

```json
{
  "mcpServers": {
    "pyimgtag": {
      "command": "pyimgtag",
      "args": ["mcp"]
    }
  }
}
```

Claude Code (`.mcp.json` in the project, or `claude mcp add`):

```json
{
  "mcpServers": {
    "pyimgtag": {
      "command": "pyimgtag",
      "args": ["mcp", "--db", "/Users/me/.cache/pyimgtag/progress.db"]
    }
  }
}
```

### Example prompts

- *"Which photos from Portugal are tagged `sunset`? Show me thumbnails of the best three."*
- *"Summarise my library: how many photos, which places, which tags dominate?"*
- *"List every photo the judge scored 9 or 10 and copy them into an `album` folder."*
  (the last step needs write mode — see below)

### Read tools (always available)

| Tool | Returns |
|---|---|
| `query_photos` | Metadata search with `pyimgtag query` semantics: `tag`, `tags_any`, `city`, `country`, `scene_category`, `cleanup_class`, `status`, `has_text`, `min_score`, `max_score`, `judged`, `event_id` (from `list_events`; filtered before paging), `sort`, `limit` (max 500), `offset` |
| `get_photo` | Full metadata row for one path |
| `get_thumbnail` | MCP image content — a JPEG thumbnail, `size` capped at 512 px |
| `list_tags` | Tag vocabulary with per-tag photo counts |
| `list_people` | Named face clusters with face counts |
| `list_events` | Events from `pyimgtag events detect`, newest first (id, name, date range, place, trip, photo count), as `events list --format json`; `limit` (0 = all), plus `total` |
| `get_event` | One event with its member photo paths, as `pyimgtag events show <id> --format json`; events over 500 photos are paged (`limit`, `offset`, `member_count`, `truncated`) |
| `judge_ranking` | Best-of ranking over judged photos (`min_score`, `max_score`, `sort`, `limit`, `offset`) |
| `library_stats` | The `pyimgtag insights` aggregates as JSON |
| `search_photos` | Semantic search over the CLIP index from `pyimgtag index`: `query`, `limit`; returns `{file_path, score}` best first, as `pyimgtag search --format json`. Default `limit` 20, as `--top`. Needs the `[search]` extra and models already downloaded (run `pyimgtag search` once; pass `pyimgtag mcp --model-dir` if `index` used one); otherwise an actionable error |

### Write tools (opt-in)

Write tools are **not registered** unless you start the server with
`--enable-writes` or set `PYIMGTAG_MCP_ENABLE_WRITES=1`. An assistant talking to
a default server cannot see them at all. No tool deletes anything.

| Tool | Effect |
|---|---|
| `set_tags` | Replace one photo's tag list (normalised: lowercase, de-duplicated) |
| `set_cleanup_class` | Set `keep` / `review` / `delete`, or `null` to clear |
| `rename_person` | Rename (and confirm) a face cluster |
| `export_photos` | **Copy** database-known photos into `--export-root` |

```json
{
  "mcpServers": {
    "pyimgtag": {
      "command": "pyimgtag",
      "args": ["mcp", "--enable-writes", "--export-root", "/Users/me/photo-exports"],
      "env": {"PYIMGTAG_MCP_ENABLE_WRITES": "1"}
    }
  }
}
```

### Path safety

- A client-supplied path is only ever a **lookup key**. `get_thumbnail` reads
  the path the database stored for it, so a path the library does not know is
  rejected without ever touching the filesystem.
- `export_photos` refuses to run at all without `--export-root`, resolves the
  destination, and copies only when it stays inside that root — `../` escapes
  and absolute destinations are rejected.
- Originals are never moved, modified, or deleted; exports are copies.

## Environment variables

| Variable | Used by | Effect |
|---|---|---|
| `PYIMGTAG_BACKEND` | `pyimgtag run` / `watch` / `judge` / `events name` | Default backend (`ollama` / `anthropic` / `openai` / `gemini`). Overridden by `--backend`. |
| `PYIMGTAG_VOCABULARY` | `pyimgtag run` / `pyimgtag query --include-children` | Default controlled-vocabulary file. Overridden by `--vocabulary`. |
| `PYIMGTAG_PROMPT_TEMPLATE` | `pyimgtag run` | Default custom prompt template file. Overridden by `--prompt-template`. |
| `OLLAMA_URL` | `pyimgtag run` / `watch` / `judge` / `preflight` / `events name` | Default Ollama base URL (default `http://localhost:11434`). Overridden by `--ollama-url`. |
| `ANTHROPIC_API_KEY` | `--backend anthropic` | Auth for Claude. Overridden by `--api-key`. |
| `OPENAI_API_KEY` | `--backend openai` | Auth for OpenAI. Overridden by `--api-key`. |
| `GOOGLE_API_KEY` / `GEMINI_API_KEY` | `--backend gemini` | Auth for Gemini (either name accepted). Overridden by `--api-key`. |
| `IMMICH_API_KEY` | `pyimgtag immich-sync` | Auth for the immich server. Overridden by `--api-key`. |
| `PYIMGTAG_MCP_ENABLE_WRITES` | `pyimgtag mcp` | `1` / `true` / `yes` / `on` registers the write tools (same as `--enable-writes`). Unset = read-only. |
| `PYIMGTAG_NO_WEB` | All commands that start the dashboard | `1` / `true` / `yes` disables the dashboard by default (same as `--no-web`). |
| `PYIMGTAG_MAP_TILES` | `/map` page | Raster tile URL template (default `https://tile.openstreetmap.org/{z}/{x}/{y}.png`). Point at a LAN/offline tile server to keep browsing private — see [Map tiles and privacy](#map-tiles-and-privacy). |
| `PYIMGTAG_MAP_TILES_ATTRIBUTION` | `/map` page | Attribution line drawn on the map (default `© OpenStreetMap contributors`). |
| `PYIMGTAG_FACE_MODEL_DIR` | `pyimgtag faces` | Directory holding pre-downloaded dlib `.dat` files for offline/air-gapped installs, used when `face_recognition_models` cannot be imported (default `~/.cache/pyimgtag/face_models/`). May be read-only. |
| `PYIMGTAG_SEARCH_MODEL_DIR` | `pyimgtag index` / `search` / `/search` / `mcp` (`search_photos`) | Directory holding the CLIP ONNX files. Point it at pre-downloaded models for an air-gapped install (default `~/.cache/pyimgtag/search_models/`). Overridden by `--model-dir`. |
| `PYIMGTAG_NO_UPDATE_CHECK` | All `pyimgtag` invocations | Skip the PyPI update check on startup. |
| `PYIMGTAG_NO_MIGRATION_BACKUP` | Anything that opens the progress DB | `1` skips the `<db>.bak-v<N>` copy written before an existing database is migrated to a newer schema (see [Database upgrades](#database-upgrades)). |
| `PYIMGTAG_USE_PHOTOSCRIPT` | `--write-back` / faces import | `1` / `true` / `yes` opts into the in-process [photoscript](https://pypi.org/project/photoscript/) path instead of the default `osascript` subprocess. |
| `PYIMGTAG_PARSE_ERROR_LOG` | `pyimgtag run` / `judge` | Path to write JSON-parse error log (opt-in; disabled by default). May contain photo descriptions — do not store in a synced or shared directory. |
| `PYIMGTAG_DB` | Every command with `--db`, and `python -m pyimgtag.webapp` | Progress-DB path to use when `--db` is not given (`--db` wins; an empty value is ignored). Like `--db`, a path from the variable counts as chosen, so read-only commands (`status`, `query`, `tags list`, …) refuse a missing file instead of creating it. `watch --install-service` writes the path into the service as `--db`. |
| `PYIMGTAG_LOG_LEVEL` | `python -m pyimgtag.webapp` | uvicorn log level (default `info`). |
| `HOST` / `PORT` | `python -m pyimgtag.webapp` | Bind host / port for the standalone launcher (default `127.0.0.1:8000`). |
| `PYIMGTAG_SCREENSHOT_DB` | `tests/local/test_webapp_screenshots.py` | Walk the screenshot suite against an existing DB instead of a sandboxed one. |
| `BASE_URL` / `PYIMGTAG_E2E_HEADLESS` | `tests/e2e/` Playwright suite | Override smoke-test target URL / run with a visible browser. |

> **API key security:** Prefer env vars over `--api-key`. The `--api-key` argument is
> visible to other users in `ps aux` process listings on shared machines.

## Contributing

See [CONTRIBUTING.md](CONTRIBUTING.md).

## Security

Found a vulnerability? Please follow the disclosure flow in [SECURITY.md](SECURITY.md) -- do not file a public issue.

## License

MIT -- see [LICENSE](LICENSE).
