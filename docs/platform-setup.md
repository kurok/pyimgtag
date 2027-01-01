# Platform Setup Guide

pyimgtag core features (AI tagging, geocoding, HEIC/RAW conversion, duplicate detection, face clustering/matching, semantic search, JSON/CSV export) work on all platforms. Apple Photos integration (library scanning, keyword write-back, Photos face import, Photos albums) and Apple Vision screen OCR (`faces capture-names`) are macOS-only.

---

## macOS

### Prerequisites

- Python 3.12+ (3.14 recommended; system Python or [pyenv](https://github.com/pyenv/pyenv))
- [Homebrew](https://brew.sh) for system dependencies:

```bash
brew install ollama exiftool
ollama pull gemma4:e4b
```

> **16 GB RAM Mac (≤ 12 GB budget)?** The default `gemma4:e4b` (~9.6 GB on disk)
> is tight on 16 GB machines (shared unified memory on Apple Silicon, or CPU
> RAM on Intel). Pull a lighter vision model such as `gemma3:4b` or
> `qwen3-vl:4b` and cap Ollama's memory — see the
> [16 GB RAM Model Guide (Linux, Windows, macOS)](low-ram-models.md).

### Installation

```bash
pip install "pyimgtag[all]"
```

Or from source:

```bash
git clone https://github.com/kurok/pyimgtag.git
cd pyimgtag
pip install -e ".[all,dev]"
```

Face features (`[face]` or `[all]`) take the dlib `.dat` model files from the
`face_recognition_models` package, which pip installs with `face_recognition`.
If that package cannot be imported, pyimgtag downloads the files on first use
to `~/.cache/pyimgtag/face_models/` (~130 MB). For air-gapped installs, set
`PYIMGTAG_FACE_MODEL_DIR` to a directory holding the `.dat` files.

### Available Features

| Feature | Available |
|---|---|
| AI tagging via Ollama/Gemma | Yes |
| EXIF GPS reverse geocoding | Yes |
| HEIC conversion (native via `sips`) | Yes |
| HEIC conversion (via pillow-heif) | Yes |
| RAW conversion (via rawpy) | Yes (`[raw]` extra) |
| Apple Photos library scanning | Yes (macOS only) |
| Apple Photos keyword write-back | Yes (macOS only) |
| Apple Photos face import | Yes (macOS only) |
| JSON/CSV/JSONL export | Yes |
| Duplicate detection | Yes |
| Photo quality scoring (`judge`) | Yes |

### Common Use Cases

**Tag Photos library with write-back:**

```bash
pyimgtag run --photos-library ~/Pictures/Photos\ Library.photoslibrary --write-back
```

**Score photos with judge:**

```bash
pyimgtag judge --input-dir ~/Pictures --min-score 7
```

**Import faces from Apple Photos:**

```bash
pyimgtag faces import-photos
```

Reads the system default Photos library automatically — names and photo UUIDs
come straight from the library database via osxphotos (`[photos-db]` extra),
which works even on Photos builds where AppleScript can't enumerate people (the
`-2741` error). Two more ways to name auto clusters:

```bash
# Match clusters to a folder of labeled reference images (cross-platform, [face]):
pyimgtag faces match-references ~/faces/refs --apply

# Screen OCR: read names off a screenshot of the Photos People grid ([ocr]+[face], macOS).
# Open Photos → People, then:
pyimgtag faces capture-names --live --apply
# ...or process a screenshot you already have, with language hints for non-Latin names:
pyimgtag faces capture-names --screenshot ~/Desktop/people.png --languages ru-RU,en-US
```

`capture-names` detects + embeds the face under each People tile, reads the
name on or under it with Apple's Vision OCR, and applies the recognized name to
the matching cluster. Install with `pip install 'pyimgtag[ocr,face]'` (macOS
only). The face model `.dat` files come with it, and are downloaded on first use
only if `face_recognition_models` cannot be imported.

**Process exported HEIC photos:**

```bash
pyimgtag run --input-dir ~/Desktop/export --output-json results.json
```

### Permissions

Apple Photos library access requires Full Disk Access:

1. Open **System Settings → Privacy & Security → Full Disk Access**
2. Enable the terminal application you use (Terminal, iTerm2, or your IDE's terminal)
3. Restart the terminal after granting access

### Troubleshooting

| Symptom | Fix |
|---|---|
| `Operation not permitted` when accessing Photos | Grant Full Disk Access (see Permissions above) |
| `exiftool not found` | `brew install exiftool` |
| HEIC files not loading | `pip install pillow-heif` |
| `Ollama not running` or connection refused | `brew services start ollama` or `ollama serve` |
| `Model not found` | `ollama pull gemma4:e4b` |

---

## Linux

### Prerequisites

- Python 3.12+ (3.14 recommended; distro packages or [pyenv](https://github.com/pyenv/pyenv))
- exiftool:

    **Ubuntu/Debian:**
    ```bash
    sudo apt-get install libimage-exiftool-perl
    ```

    **Fedora/RHEL:**
    ```bash
    sudo dnf install perl-Image-ExifTool
    ```

    **Arch:**
    ```bash
    sudo pacman -S perl-image-exiftool
    ```

- Ollama:

```bash
curl -fsSL https://ollama.com/install.sh | sh
ollama pull gemma4:e4b
```

> **16 GB RAM CPU-only Linux (≤ 12 GB budget)?** The default `gemma4:e4b`
> (~9.6 GB on disk) is too tight for 16 GB CPU inference. Pull a lighter vision
> model such as `gemma3:4b` or `qwen3-vl:4b` and configure systemd limits — see
> the [16 GB RAM Model Guide (Linux, Windows, macOS)](low-ram-models.md).

### Installation

```bash
pip install "pyimgtag[heic]"
```

Or from source:

```bash
git clone https://github.com/kurok/pyimgtag.git
cd pyimgtag
pip install -e ".[heic,dev]"
```

For RAW support, add the `[raw]` extra:

```bash
pip install "pyimgtag[heic,raw]"
```

### Available Features

| Feature | Available |
|---|---|
| AI tagging via Ollama/Gemma | Yes |
| EXIF GPS reverse geocoding | Yes |
| HEIC conversion (via pillow-heif) | Yes (`[heic]` extra) |
| RAW conversion (via rawpy) | Yes (`[raw]` extra) |
| Apple Photos library scanning | No |
| Apple Photos keyword write-back | No |
| Apple Photos face import | No |
| JSON/CSV/JSONL export | Yes |
| Duplicate detection | Yes |
| Photo quality scoring (`judge`) | Yes |

### Common Use Cases

**Tag an exported folder:**

```bash
pyimgtag run --input-dir ~/Pictures/export --output-json results.json
```

**Score photos:**

```bash
pyimgtag judge --input-dir ~/Pictures/export --min-score 8
```

**Write EXIF tags back to files:**

```bash
pyimgtag run --input-dir ~/Pictures/export --write-exif
```

**Export results to JSON:**

```bash
pyimgtag run --input-dir ~/Pictures/export --output-json results.json
```

### Troubleshooting

| Symptom | Fix |
|---|---|
| `exiftool not found` | Install via your distro package manager (see Prerequisites) |
| HEIC files not loading | `pip install pillow-heif` |
| `Ollama not running` or connection refused | `ollama serve` (or set up as a systemd service) |
| `Model not found` | `ollama pull gemma4:e4b` |
| Permission denied on photo directory | Check directory ownership: `ls -la ~/Pictures` |

---

## Windows

### Prerequisites

- Python 3.12+ (3.14 recommended) from [python.org](https://www.python.org/downloads/) — check **"Add Python to PATH"** during installation
- Ollama from [ollama.com](https://ollama.com/download)

    After installing, pull the model:
    ```powershell
    ollama pull gemma4:e4b
    ```

    > **Running on CPU with 16 GB total RAM (≤ 12 GB budget)?** The default
    > `gemma4:e4b` (~9.6 GB on disk) is too tight for CPU-only 16 GB Windows
    > machines. Pull a lighter vision model such as `gemma3:4b` or `qwen3-vl:4b`
    > and cap Ollama's memory usage — see the
    > [16 GB RAM Model Guide (Linux, Windows, macOS)](low-ram-models.md).

- exiftool — choose one method:
    - **Chocolatey:** `choco install exiftool`
    - **winget:** `winget install OliverBetz.ExifTool`
    - **Manual:** download from [exiftool.org](https://exiftool.org), extract `exiftool(-k).exe`, rename to `exiftool.exe`, and place in a directory on your `PATH`

### Installation

```powershell
pip install "pyimgtag[heic]"
```

Or from source:

```powershell
git clone https://github.com/kurok/pyimgtag.git
cd pyimgtag
pip install -e ".[heic,dev]"
```

For RAW support:

```powershell
pip install "pyimgtag[heic,raw]"
```

### Available Features

| Feature | Available |
|---|---|
| AI tagging via Ollama/Gemma | Yes |
| EXIF GPS reverse geocoding | Yes |
| HEIC conversion (via pillow-heif) | Yes (`[heic]` extra) |
| RAW conversion (via rawpy) | Yes (`[raw]` extra) |
| Apple Photos library scanning | No |
| Apple Photos keyword write-back | No |
| Apple Photos face import | No |
| JSON/CSV/JSONL export | Yes |
| Duplicate detection | Yes |
| Photo quality scoring (`judge`) | Yes |

### Common Use Cases

**Tag photos in a Windows path (use quotes for paths with spaces):**

```powershell
pyimgtag run --input-dir "C:\Users\YourName\Pictures\Vacation" --output-json results.json
```

**Score photos:**

```powershell
pyimgtag judge --input-dir "C:\Users\YourName\Pictures" --min-score 7
```

**Output JSON for import into other tools:**

```powershell
pyimgtag run --input-dir "C:\Users\YourName\Pictures" --output-json results.json
```

### Troubleshooting

| Symptom | Fix |
|---|---|
| `exiftool is not recognized` | Add exiftool directory to `PATH` in System Environment Variables, or use the full path |
| `python is not recognized` | Reinstall Python from python.org and check "Add Python to PATH" |
| Long path errors | Enable long paths: run `regedit`, navigate to `HKLM\SYSTEM\CurrentControlSet\Control\FileSystem`, set `LongPathsEnabled` to `1`; or via Group Policy: **Local Computer Policy → Computer Configuration → Administrative Templates → System → Filesystem → Enable Win32 long paths** |
| Ollama not running | Start from the system tray icon or run `ollama serve` in a terminal |
| `Model not found` | `ollama pull gemma4:e4b` |

---

## Feature Availability by Platform

| Feature | macOS | Linux | Windows |
|---|:---:|:---:|:---:|
| AI tagging (Ollama/Gemma) | Yes | Yes | Yes |
| EXIF GPS reverse geocoding | Yes | Yes | Yes |
| HEIC support (native `sips`) | Yes | No | No |
| HEIC support (pillow-heif) | Yes | Yes | Yes |
| RAW support (rawpy) | Yes | Yes | Yes |
| JSON/CSV/JSONL export | Yes | Yes | Yes |
| Duplicate detection | Yes | Yes | Yes |
| Photo quality scoring (`judge`) | Yes | Yes | Yes |
| Apple Photos library scanning | Yes | No | No |
| Apple Photos keyword write-back | Yes | No | No |
| Apple Photos face import (`faces`) | Yes | No | No |
| Face naming via screen OCR (`capture-names`) | Yes | No | No |

**Install extras reference:**

| Extra | Installs | Use for |
|---|---|---|
| `[heic]` | pillow-heif | HEIC support on Linux/Windows |
| `[photos]` | photoscript | Faster in-process Apple Photos access (macOS) |
| `[photos-db]` | osxphotos | `faces import-photos` reads names from the Photos library DB (macOS) |
| `[face]` | face-recognition, scikit-learn | Face detection / clustering (models come with `face_recognition_models`; downloaded to `~/.cache/pyimgtag/face_models/` if it cannot be imported) |
| `[ocr]` | pyobjc-framework-Vision, pyobjc-framework-Quartz | `faces capture-names` screen OCR (macOS only) |
| `[review]` | fastapi, uvicorn, pydantic, jinja2 | Local web review / dashboard UIs |
| `[dedup]` | send2trash | OS-trash support for `dedup resolve --delete --yes` |
| `[raw]` | rawpy | RAW file support (all platforms) |
| `[vocab]` | pyyaml | YAML controlled-vocabulary files (`--vocabulary`) |
| `[mcp]` | mcp | Local MCP stdio server (`pyimgtag mcp`) |
| `[search]` | onnxruntime, tokenizers, numpy | Local CLIP ONNX semantic search (`index` / `search`) |
| `[all]` | All 11 runtime extras above | All optional runtime features (macOS-only deps skipped on Linux/Windows) |
| `[dev]` | pytest, pytest-xdist, pytest-cov, httpx2, mcp | Development and testing |
| `[lint]` | mypy, ruff, types-requests | Linting and type checking |
| `[security]` | bandit, pip-audit | Security scanning |
| `[screenshot]` | playwright, Pillow | Local webapp screenshot smoke suite |
| `[e2e]` | playwright, pytest-playwright, requests | End-to-end Playwright smoke suite |

> **Offline / air-gapped face models:** when `face_recognition_models` cannot be
> imported, `pyimgtag` downloads the four dlib `.dat` model files on first use to
> `~/.cache/pyimgtag/face_models/`. To use pre-downloaded files offline, set
> `PYIMGTAG_FACE_MODEL_DIR=/path/to/models`.
