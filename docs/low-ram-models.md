# 16 GB RAM Model Guide (≤ 12 GB Budget): Linux, Windows, and macOS

This guide explains how to install, configure, and run local Ollama vision
models with `pyimgtag` on a **16 GB total RAM computer (Linux, Windows, or
macOS)**, keeping the **combined memory footprint of Ollama + `pyimgtag` at or
below 12 GB** so the operating system stays responsive and avoids swap/pagefile
thrashing.

---

## Why the Default Model (`gemma4:e4b`) Is Too Tight on 16 GB RAM

`pyimgtag` defaults to `gemma4:e4b`. While `e4b` stands for *4.5B effective*
parameters, its packaged Ollama download includes Per-Layer Embeddings (PLE)
and multimodal encoders (~8B total parameters, **~9.6 GB** on disk).

Once loaded with its KV cache, vision buffers, and the `pyimgtag` Python
process, `gemma4:e4b` commonly consumes **11–13+ GB**. On a 16 GB machine —
where Windows, Linux desktop environments, or macOS itself uses **3.5–4.5 GB**
(and on Apple Silicon Macs, GPU + CPU share the same 16 GB unified memory pool)
— that leaves almost no headroom and frequently causes heavy swapping or
out-of-memory errors.

Use a **2B–4B multimodal vision model** as your everyday default (**~4.5–6.0 GB**
combined), or a tuned **7B–8B / `gemma4:e2b`** model (**~8.5–10.5 GB** combined)
when you want maximum quality and close heavy apps first.

---

## Target 12 GB Memory Budget

| Component | Budget | Notes |
|---|---:|---|
| Operating system & desktop services | ~3.5–4.5 GB | Outside the 12 GB tool budget; close heavy browsers/IDEs during large runs |
| Ollama server + loaded vision model + KV cache | ≤ 10.5 GB | Target **4.5–6.0 GB** (Tier 1) or **8.5–10.5 GB** (Tier 3) with the env vars below |
| `pyimgtag` Python process (Pillow, EXIF, SQLite) | ~0.2–0.5 GB | Serial (`--jobs 1`), `--no-web`; spikes briefly while decoding large HEIC/RAW files |
| Headroom for image buffers & OS spikes | ≥ 1.0 GB | Prevents paging/swapping Ollama weights to disk |
| **Combined `pyimgtag` + Ollama** | **≤ 12.0 GB** | Verify live with `ollama ps` and your OS memory check below |

---

## Usable Vision Models for 16 GB Systems

All models below natively support **image input** and reliably emit the 9-field
structured JSON schema required by `pyimgtag run` and `pyimgtag judge`.
`pyimgtag` sends `"think": false` automatically, so reasoning-capable models
(`qwen3-vl`, `qwen3.5`, `gemma4`) skip slow thinking tokens during tagging.

### Tier 1 — Recommended Daily Drivers (~4.5–6.2 GB combined RAM)

Best balance of tagging accuracy, JSON reliability, speed, and comfortable
headroom well below 12 GB.

| Ollama Model Tag | Download Size | Est. Combined RAM (Ollama + `pyimgtag`) | Strengths |
|---|---:|---:|---|
| **`gemma3:4b`** *(recommended)* | ~3.4 GB | ~5.0–5.8 GB | Strong general photo tagging, reliable JSON, good multilingual support (`--tag-language`) |
| `gemma3:4b-it-qat` | ~4.0 GB | ~5.5–6.2 GB | Quantization-Aware Trained Gemma 3 4B; slightly sharper detail than standard `gemma3:4b` |
| `qwen3.5:4b` | ~3.4 GB | ~5.0–6.0 GB | Modern multimodal Qwen; accurate scene summaries and structured JSON |
| `qwen3-vl:4b` | ~3.3 GB | ~4.8–5.8 GB | Dedicated vision-language model; particularly strong at OCR (`has_text` / `text_summary`) |
| `qwen2.5vl:3b` | ~3.2 GB | ~4.5–5.5 GB | Proven lightweight vision model; fast on CPU with solid OCR and JSON formatting |

### Tier 2 — Ultra-Fast / Multitasking (~3.0–4.5 GB combined RAM)

Best on older CPUs, when tagging thousands of photos quickly, or when keeping a
browser and other apps open alongside `pyimgtag`.

| Ollama Model Tag | Download Size | Est. Combined RAM (Ollama + `pyimgtag`) | Strengths |
|---|---:|---:|---|
| `qwen3-vl:2b` | ~1.9 GB | ~3.0–3.8 GB | Fastest CPU throughput; lowest memory footprint; simpler summaries |
| `qwen3.5:2b` | ~2.7 GB | ~3.8–4.5 GB | Better tag richness than `qwen3-vl:2b` while staying under 5 GB |

### Tier 3 — Maximum Quality Under 12 GB (~8.5–10.5 GB combined RAM)

Use for smaller batches or `pyimgtag judge` quality scoring when you want
higher visual precision and can leave the machine dedicated to tagging.
**Requires** the Ollama memory limits below plus `--jobs 1` and `--no-web`.

| Ollama Model Tag | Download Size | Est. Combined RAM (Ollama + `pyimgtag`) | Notes |
|---|---:|---:|---|
| `qwen2.5vl:7b` | ~6.0 GB | ~8.0–9.5 GB | High accuracy and OCR; noticeably slower on CPU — use `--timeout 600` |
| `qwen3-vl:8b` | ~6.2 GB | ~8.5–10.0 GB | Strong composition critique for `judge`; slower on CPU — use `--timeout 600` |
| `gemma4:e2b` | ~7.2 GB | ~9.0–10.5 GB | Gemma 4 edge model (2.3B effective / 5.1B total params); requires strict 4K context cap |

### Models to Avoid on 16 GB Systems

- **`gemma4:e4b`** (~9.6 GB disk), **`gemma3:12b`** (~8.2 GB disk),
  **`llama3.2-vision:11b`** (~7.9 GB disk) — runtime RAM with KV cache and
  `pyimgtag` reaches or exceeds 12 GB, causing severe swapping.
- **`qwen3.5:9b`** (~6.6–7.6 GB disk) — borderline on 16 GB systems; better
  suited to 24 GB+ machines.
- **`q8_0` / `fp16` quantization tags** of 4B+ models — roughly double weight
  RAM for negligible tagging gains.
- **`gemma3:1b`** — text-only (no vision encoder); Ollama rejects image inputs.
- **`moondream`** — very small, but frequently fails to produce `pyimgtag`'s
  complete 9-field JSON schema cleanly.

---

## Common Ollama Memory-Cap Settings (All Platforms)

`pyimgtag` passes `num_predict: 1024` and `think: false`, but relies on
Ollama's server-side defaults for parallelism, loaded model count, and context
length. By default, Ollama may hold up to **3 models** in RAM simultaneously or
allocate a large KV cache — either of which can push a 16 GB system past 12 GB.

Apply these six environment variables to your Ollama server on every platform:

| Variable | Value | Why it matters for ≤ 12 GB RAM |
|---|---|---|
| `OLLAMA_NUM_PARALLEL` | `1` | Allocates a single KV cache slot instead of multiplying cache RAM across concurrent requests |
| `OLLAMA_MAX_LOADED_MODELS` | `1` | Prevents Ollama from keeping multiple models resident in RAM at once (default is `3`) |
| `OLLAMA_CONTEXT_LENGTH` | `4096` | Caps the KV cache; 4,096 tokens is ample for one photo + prompt + 1,024-token JSON reply |
| `OLLAMA_FLASH_ATTENTION` | `1` | Required by Ollama to enable quantized KV cache |
| `OLLAMA_KV_CACHE_TYPE` | `q8_0` | Cuts KV cache RAM roughly in half compared to default `f16` (if a model warns about KV quantization, remove this variable — `OLLAMA_CONTEXT_LENGTH=4096` still keeps cache small) |
| `OLLAMA_KEEP_ALIVE` | `5m` | Automatically unloads the model from RAM 5 minutes after a run finishes |

And use these CPU-safe `pyimgtag` flags on every platform:

- **`--model <tag>`**: Always specify your chosen model (e.g., `gemma3:4b`),
  because `pyimgtag` defaults to `gemma4:e4b`.
- **`--jobs 1`**: Keeps requests strictly serial. Avoid `-j 0` (auto sets `2`
  for Ollama) or `-j 2+` on 16 GB RAM.
- **`--max-dim 1024` (or `768`)**: Default is `1280`. Lowering reduces visual
  tokens, peak vision-encoder memory, and CPU encoding time with minimal loss
  in tagging quality.
- **`--timeout 300` (or `600` for Tier 3 7B–8B models)**: Default is `120`s.
  CPU inference plus cold model loads can exceed 120 seconds.
- **`--no-web`** (or `PYIMGTAG_NO_WEB=1`): Skips the local dashboard during big
  runs, saving ~150–300 MB of RAM. View results afterward with `pyimgtag review`.
- **`--skip-existing`**: Safely resumes interrupted or overnight runs.

---

## Step-by-Step Guide: Windows (16 GB RAM, CPU)

### Step 1 — Install Prerequisites

1. Install **Python 3.12+** from [python.org](https://www.python.org/downloads/)
   and check **"Add Python to PATH"**.
2. Install **Ollama for Windows** from [ollama.com/download](https://ollama.com/download).
3. *(Optional)* Install `exiftool` for `--write-exif` and reliable HEIC/RAW EXIF:
   ```powershell
   winget install OliverBetz.ExifTool
   ```
4. Install `pyimgtag`:
   ```powershell
   pip install "pyimgtag[heic]"
   # Add RAW support if needed:
   # pip install "pyimgtag[heic,raw]"
   ```

### Step 2 — Set Ollama Memory Limits and Restart Ollama

Run these commands in PowerShell to save persistent User environment variables:

```powershell
[Environment]::SetEnvironmentVariable("OLLAMA_NUM_PARALLEL", "1", "User")
[Environment]::SetEnvironmentVariable("OLLAMA_MAX_LOADED_MODELS", "1", "User")
[Environment]::SetEnvironmentVariable("OLLAMA_CONTEXT_LENGTH", "4096", "User")
[Environment]::SetEnvironmentVariable("OLLAMA_FLASH_ATTENTION", "1", "User")
[Environment]::SetEnvironmentVariable("OLLAMA_KV_CACHE_TYPE", "q8_0", "User")
[Environment]::SetEnvironmentVariable("OLLAMA_KEEP_ALIVE", "5m", "User")
```

*(Or set them in the UI: **Start → Edit environment variables for your account**.)*

**Restart Ollama** so it picks up the new settings:

1. Right-click the **Ollama** icon in the system tray (bottom-right) and choose
   **Quit Ollama**.
2. Open a **new** PowerShell window and relaunch the Ollama desktop app from
   Start (or run `ollama serve` in a dedicated terminal).

### Step 3 — Pull a Model and Smoke-Test

```powershell
ollama pull gemma3:4b
pyimgtag preflight --model gemma3:4b --input-dir "C:\Users\YourName\Pictures"

# Quick 5-image dry run to verify JSON parsing and speed
pyimgtag run `
  --input-dir "C:\Users\YourName\Pictures" `
  --model gemma3:4b `
  --max-dim 1024 `
  --timeout 300 `
  --jobs 1 `
  --no-web `
  --limit 5 `
  --dry-run
```

### Step 4 — Tag or Score Your Library

```powershell
# Everyday tagging (Tier 1 model, ~5–6 GB combined RAM)
pyimgtag run `
  --input-dir "C:\Users\YourName\Pictures\Photos" `
  --model gemma3:4b `
  --max-dim 1024 `
  --timeout 300 `
  --jobs 1 `
  --no-web `
  --skip-existing

# Quality scoring (judge)
pyimgtag judge `
  --input-dir "C:\Users\YourName\Pictures\Photos" `
  --model gemma3:4b `
  --max-dim 1024 `
  --timeout 300 `
  --jobs 1 `
  --no-web
```

### Step 5 — Verify Live RAM Usage (≤ 12 GB) and Unload

While `pyimgtag` is running, check memory in a second PowerShell window:

```powershell
ollama ps

Get-Process ollama*, python*, pyimgtag* -ErrorAction SilentlyContinue |
  Measure-Object WorkingSet64 -Sum |
  ForEach-Object { "{0:N2} GB" -f ($_.Sum / 1GB) }
```

Also verify in **Task Manager → Performance → Memory** that **Available** RAM
stays ≥ 2 GB. To free all model RAM immediately after finishing:

```powershell
ollama stop gemma3:4b
```

---

## Step-by-Step Guide: Linux (16 GB RAM, CPU)

### Step 1 — Install Prerequisites

1. Ensure **Python 3.12+** is installed (`python3 --version`).
2. *(Optional)* Install `exiftool`:
   ```bash
   # Ubuntu / Debian
   sudo apt-get install libimage-exiftool-perl

   # Fedora / RHEL
   sudo dnf install perl-Image-ExifTool

   # Arch
   sudo pacman -S perl-image-exiftool
   ```
3. Install **Ollama**:
   ```bash
   curl -fsSL https://ollama.com/install.sh | sh
   ```
4. Install `pyimgtag` (inside a virtual environment recommended):
   ```bash
   pip install "pyimgtag[heic]"
   # Add RAW support if needed:
   # pip install "pyimgtag[heic,raw]"
   ```

### Step 2 — Set Ollama Memory Limits and Restart Ollama

**Option A — systemd service (default after the Ollama install script):**

```bash
sudo systemctl edit ollama.service
```

Add the following block between the editor's comment markers, save, and exit:

```ini
[Service]
Environment="OLLAMA_NUM_PARALLEL=1"
Environment="OLLAMA_MAX_LOADED_MODELS=1"
Environment="OLLAMA_CONTEXT_LENGTH=4096"
Environment="OLLAMA_FLASH_ATTENTION=1"
Environment="OLLAMA_KV_CACHE_TYPE=q8_0"
Environment="OLLAMA_KEEP_ALIVE=5m"
```

Reload and restart the service:

```bash
sudo systemctl daemon-reload
sudo systemctl restart ollama.service
systemctl show ollama.service -p Environment
```

**Option B — manual terminal run (without systemd):**

```bash
OLLAMA_NUM_PARALLEL=1 \
OLLAMA_MAX_LOADED_MODELS=1 \
OLLAMA_CONTEXT_LENGTH=4096 \
OLLAMA_FLASH_ATTENTION=1 \
OLLAMA_KV_CACHE_TYPE=q8_0 \
OLLAMA_KEEP_ALIVE=5m \
ollama serve
```

### Step 3 — Pull a Model and Smoke-Test

```bash
ollama pull gemma3:4b
pyimgtag preflight --model gemma3:4b --input-dir ~/Pictures

# Quick 5-image dry run
pyimgtag run \
  --input-dir ~/Pictures \
  --model gemma3:4b \
  --max-dim 1024 \
  --timeout 300 \
  --jobs 1 \
  --no-web \
  --limit 5 \
  --dry-run
```

### Step 4 — Tag or Score Your Library

```bash
# Everyday tagging (Tier 1 model, ~5–6 GB combined RAM)
pyimgtag run \
  --input-dir ~/Pictures/Photos \
  --model gemma3:4b \
  --max-dim 1024 \
  --timeout 300 \
  --jobs 1 \
  --no-web \
  --skip-existing

# Quality scoring (judge)
pyimgtag judge \
  --input-dir ~/Pictures/Photos \
  --model gemma3:4b \
  --max-dim 1024 \
  --timeout 300 \
  --jobs 1 \
  --no-web
```

### Step 5 — Verify Live RAM Usage (≤ 12 GB) and Unload

While `pyimgtag` is running, check memory in a second terminal:

```bash
ollama ps
free -h

# Combined RSS of Ollama + pyimgtag/Python
ps -eo rss,comm | awk 'tolower($0) ~ /ollama|python|pyimgtag/ {sum+=$1} END {printf "%.2f GB\n", sum/1048576}'
```

To free all model RAM immediately after finishing:

```bash
ollama stop gemma3:4b
```

---

## Step-by-Step Guide: macOS (16 GB RAM)

> **Apple Silicon vs. Intel on 16 GB RAM:**
> On **Intel Macs**, Ollama runs on CPU only (use `--timeout 300` or `600`).
> On **Apple Silicon Macs (M1/M2/M3/M4)**, Ollama automatically uses Metal GPU
> acceleration so inference is much faster — **but** GPU and CPU share the
> exact same 16 GB unified memory pool, and macOS reserves ~3.5–4.5 GB for
> wired/OS memory. Keeping Ollama + `pyimgtag` ≤ 12 GB prevents yellow/red
> Memory Pressure and SSD swapping on both Intel and Apple Silicon Macs.

### Step 1 — Install Prerequisites

1. Install **Homebrew** (if needed) and dependencies:
   ```bash
   brew install ollama exiftool
   ```
   *(Or install the Ollama desktop app from [ollama.com/download](https://ollama.com/download).)*
2. Ensure **Python 3.12+** is installed (`python3 --version`).
3. Install `pyimgtag`:
   ```bash
   pip install "pyimgtag[all]"
   # Or minimal (without Apple Photos / face extras):
   # pip install "pyimgtag[heic]"
   ```
4. If tagging an **Apple Photos library**, grant **Full Disk Access** to your
   terminal app under **System Settings → Privacy & Security → Full Disk Access**
   and restart the terminal.

### Step 2 — Set Ollama Memory Limits and Restart Ollama

Choose the method matching how you run Ollama on macOS:

**Option A — Ollama Desktop App (menu-bar app):**

```bash
launchctl setenv OLLAMA_NUM_PARALLEL 1
launchctl setenv OLLAMA_MAX_LOADED_MODELS 1
launchctl setenv OLLAMA_CONTEXT_LENGTH 4096
launchctl setenv OLLAMA_FLASH_ATTENTION 1
launchctl setenv OLLAMA_KV_CACHE_TYPE q8_0
launchctl setenv OLLAMA_KEEP_ALIVE 5m
```

Click the **Ollama** icon in the macOS menu bar → **Quit Ollama**, then reopen
the Ollama app from Applications.
*(Note: `launchctl setenv` resets after a reboot; re-run those lines after
restarting your Mac, or use Option B below for a persistent setup.)*

**Option B — Terminal / Homebrew (`ollama serve`):**

Stop any running background service (`brew services stop ollama` or quit the
menu-bar app), then start Ollama in a dedicated terminal tab with the limits:

```bash
OLLAMA_NUM_PARALLEL=1 \
OLLAMA_MAX_LOADED_MODELS=1 \
OLLAMA_CONTEXT_LENGTH=4096 \
OLLAMA_FLASH_ATTENTION=1 \
OLLAMA_KV_CACHE_TYPE=q8_0 \
OLLAMA_KEEP_ALIVE=5m \
ollama serve
```

*(To persist for `brew services start ollama`, add an `EnvironmentVariables`
dictionary with those six keys to
`~/Library/LaunchAgents/homebrew.mxcl.ollama.plist` and run
`brew services restart ollama`.)*

### Step 3 — Pull a Model and Smoke-Test

```bash
ollama pull gemma3:4b
pyimgtag preflight --model gemma3:4b --input-dir ~/Pictures

# Quick 5-image dry run
pyimgtag run \
  --input-dir ~/Pictures \
  --model gemma3:4b \
  --max-dim 1024 \
  --timeout 300 \
  --jobs 1 \
  --no-web \
  --limit 5 \
  --dry-run
```

### Step 4 — Tag or Score Your Library

```bash
# Tag an exported folder (Tier 1 model, ~5–6 GB combined RAM)
pyimgtag run \
  --input-dir ~/Pictures/exported \
  --model gemma3:4b \
  --max-dim 1024 \
  --timeout 300 \
  --jobs 1 \
  --no-web \
  --skip-existing

# Tag an Apple Photos library directly with write-back
pyimgtag run \
  --photos-library ~/Pictures/Photos\ Library.photoslibrary \
  --write-back \
  --model gemma3:4b \
  --max-dim 1024 \
  --timeout 300 \
  --jobs 1 \
  --no-web \
  --skip-existing

# Quality scoring (judge)
pyimgtag judge \
  --input-dir ~/Pictures/exported \
  --model gemma3:4b \
  --max-dim 1024 \
  --timeout 300 \
  --jobs 1 \
  --no-web
```

### Step 5 — Verify Live RAM Usage (≤ 12 GB) and Unload

While `pyimgtag` is running, check memory in a second terminal:

```bash
ollama ps

# Combined RSS of Ollama + pyimgtag/Python
ps -eo rss,comm | awk 'tolower($0) ~ /ollama|python|pyimgtag/ {sum+=$1} END {printf "%.2f GB\n", sum/1048576}'
```

You can also open **Activity Monitor → Memory** and confirm **Memory Pressure**
stays green and **Swap Used** stays low. To free all model RAM immediately:

```bash
ollama stop gemma3:4b
```

---

## Optional Local Models in `pyimgtag` (Search & Faces)

Two optional `pyimgtag` features use small local CPU models outside of Ollama.
Both fit comfortably inside a 12 GB budget as long as you do not run them
simultaneously with a large Tier 3 Ollama model:

- **Semantic search (`pyimgtag index` / `search`, `[search]` extra)**: Uses an
  int8-quantized CLIP ONNX model (`Xenova/clip-vit-base-patch32`, ~153 MB on
  disk, ~300–500 MB RAM during indexing). Run `ollama stop <model>` first if
  you want maximum free memory while indexing a large library.
- **Face detection (`pyimgtag faces`, `[face]` extra)**: Uses dlib `.dat`
  models (~130 MB on disk; building `dlib` requires CMake and a C++ compiler on
  Linux/Windows). Unload Ollama (`ollama stop <model>`) before scanning and
  keep `-j` modest (for example `-j 2` or `-j 4`).

---

## Troubleshooting (16 GB RAM Across All Platforms)

| Symptom | Cause | Fix |
|---|---|---|
| `Ollama did not answer within 120s` | CPU inference or cold model load took longer than the default timeout | Pass `--timeout 300` (or `600` for Tier 3 7B–8B / `gemma4:e2b`), lower `--max-dim 768`, or switch to a Tier 1/2 model |
| `model requires more system memory` or heavy disk/swap thrashing | Model + KV cache exceeded free RAM | Confirm `OLLAMA_NUM_PARALLEL=1`, `OLLAMA_MAX_LOADED_MODELS=1`, `OLLAMA_CONTEXT_LENGTH=4096`; **restart Ollama**; switch from `gemma4:e4b` to `gemma3:4b` or `qwen3-vl:4b` |
| `does not support images` | Pulled a text-only model (such as `gemma3:1b`) | Pull a vision-capable model from the tables above (e.g., `ollama pull gemma3:4b`) |
| `Could not parse JSON from model response` | Model failed to follow the 9-field schema or truncated its reply | Stick to Tier 1–3 models listed above; avoid `moondream`; optionally set `PYIMGTAG_PARSE_ERROR_LOG` to inspect raw output |
| RAM stays high after `pyimgtag` finishes | Ollama keeps the model warm until `OLLAMA_KEEP_ALIVE` expires | Run `ollama stop <model>` to unload immediately, or shorten `OLLAMA_KEEP_ALIVE` (e.g., `2m`) |
| `ollama ps` still shows a large model alongside the new one | `OLLAMA_MAX_LOADED_MODELS` was not active when Ollama started | Fully quit and restart the Ollama app/service so it picks up the environment variables |
| Tagging a large library takes too long on CPU | Vision encoding + token generation on CPU is inherently slower than GPU | Use `qwen3-vl:2b` or `gemma3:4b` with `--max-dim 768 --no-web --skip-existing` and process in resumable batches (e.g., `--limit 200`) |
