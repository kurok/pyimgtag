# Windows CPU Model Guide (16 GB RAM, ≤ 12 GB Budget)

This manual covers how to install, configure, and run local Ollama vision models
with `pyimgtag` on a **Windows 10/11 PC with 16 GB total system RAM and CPU-only
inference**, keeping the **combined memory footprint of Ollama + `pyimgtag` at
or below 12 GB** so Windows stays responsive and avoids pagefile thrashing.

---

## Why the Default Model (`gemma4:e4b`) Is Too Tight Here

`pyimgtag` defaults to `gemma4:e4b`. While `e4b` stands for *4.5B effective*
parameters, its packaged Ollama download includes Per-Layer Embeddings (PLE)
and multimodal encoders (~8B total parameters, **~9.6 GB** on disk).

Once loaded onto CPU RAM with its KV cache, vision buffers, and the `pyimgtag`
Python process, `gemma4:e4b` commonly consumes **11–13+ GB**. On a 16 GB
Windows machine — where Windows itself uses **3.5–4.5 GB** — that leaves almost
no headroom and frequently causes heavy disk swapping or out-of-memory failures.

Use a **2B–4B multimodal vision model** as your everyday default instead (using
**~4.5–6.0 GB** combined), or a tuned **7B–8B / `gemma4:e2b`** model (**~8.5–10.5 GB**
combined) when you need maximum quality and are willing to accept slower CPU
inference.

---

## Target 12 GB Memory Budget

| Component | Budget | Notes |
|---|---:|---|
| Windows OS & background services | ~3.5–4.5 GB | Outside the 12 GB tool budget; close heavy browsers/IDEs during large runs |
| Ollama server + loaded vision model + KV cache | ≤ 10.5 GB | Target **4.5–6.0 GB** (Tier 1) or **8.5–10.5 GB** (Tier 3) with the env vars below |
| `pyimgtag` Python process (Pillow, EXIF, SQLite) | ~0.2–0.5 GB | Serial (`--jobs 1`), `--no-web`; spikes briefly while decoding large HEIC/RAW files |
| Headroom for image buffers & OS spikes | ≥ 1.0 GB | Prevents Windows from paging Ollama weights to disk |
| **Combined `pyimgtag` + Ollama** | **≤ 12.0 GB** | Verified live via `ollama ps` and PowerShell (see [Verify RAM Usage](#5-verify-ram-usage-stays-under-12-gb)) |

---

## Usable Vision Models for 16 GB Windows (CPU)

All models below natively support **image input** and reliably emit the 9-field
structured JSON schema required by `pyimgtag run` and `pyimgtag judge`.
`pyimgtag` sends `"think": false` automatically, so reasoning-capable models
(`qwen3-vl`, `qwen3.5`, `gemma4`) skip slow thinking tokens during tagging.

### Tier 1 — Recommended Daily Drivers (~4.5–6.0 GB combined RAM)

Best balance of tagging accuracy, JSON reliability, CPU speed, and comfortable
headroom well below 12 GB.

| Ollama Model Tag | Download Size | Est. Combined RAM (Ollama + `pyimgtag`) | Strengths |
|---|---:|---:|---|
| **`gemma3:4b`** *(recommended)* | ~3.4 GB | ~5.0–5.8 GB | Strong general photo tagging, reliable JSON, good multilingual support (`--tag-language`) |
| `gemma3:4b-it-qat` | ~4.0 GB | ~5.5–6.2 GB | Quantization-Aware Trained Gemma 3 4B; slightly sharper detail than standard `gemma3:4b` |
| `qwen3.5:4b` | ~3.4 GB | ~5.0–6.0 GB | Modern multimodal Qwen; accurate scene summaries and structured JSON |
| `qwen3-vl:4b` | ~3.3 GB | ~4.8–5.8 GB | Dedicated vision-language model; particularly strong at OCR (`has_text` / `text_summary`) |
| `qwen2.5vl:3b` | ~3.2 GB | ~4.5–5.5 GB | Proven lightweight vision model; fast on CPU with solid OCR and JSON formatting |

### Tier 2 — Ultra-Fast / Multitasking (~3.0–4.5 GB combined RAM)

Use these on older CPUs, when tagging thousands of photos quickly, or when you
want to keep browsers and other apps open alongside `pyimgtag`.

| Ollama Model Tag | Download Size | Est. Combined RAM (Ollama + `pyimgtag`) | Strengths |
|---|---:|---:|---|
| `qwen3-vl:2b` | ~1.9 GB | ~3.0–3.8 GB | Fastest CPU throughput; lowest memory footprint; simpler summaries |
| `qwen3.5:2b` | ~2.7 GB | ~3.8–4.5 GB | Better tag richness than `qwen3-vl:2b` while staying under 5 GB |

### Tier 3 — Maximum Quality Under 12 GB (~8.5–10.5 GB combined RAM)

Use these for smaller batches or `pyimgtag judge` quality scoring when you want
higher visual precision and can leave the PC dedicated to tagging. **Requires**
the Ollama memory limits in [Step 2](#2-cap-ollama-memory-usage-on-windows) and
`--jobs 1` + `--no-web`.

| Ollama Model Tag | Download Size | Est. Combined RAM (Ollama + `pyimgtag`) | Notes |
|---|---:|---:|---|
| `qwen2.5vl:7b` | ~6.0 GB | ~8.0–9.5 GB | High accuracy and OCR; noticeably slower on CPU — use `--timeout 600` |
| `qwen3-vl:8b` | ~6.2 GB | ~8.5–10.0 GB | Strong composition critique for `judge`; slower on CPU — use `--timeout 600` |
| `gemma4:e2b` | ~7.2 GB | ~9.0–10.5 GB | Gemma 4 edge model (2.3B effective / 5.1B total params); requires strict 4K context cap |

### Models to Avoid on 16 GB CPU

- **`gemma4:e4b`** (~9.6 GB disk), **`gemma3:12b`** (~8.2 GB disk),
  **`llama3.2-vision:11b`** (~7.9 GB disk) — runtime RAM with KV cache and
  `pyimgtag` reaches or exceeds 12 GB, causing severe Windows paging.
- **`qwen3.5:9b`** (~6.6–7.6 GB disk) — borderline on 16 GB Windows; leave it
  for 24 GB+ systems unless you close all other applications.
- **`q8_0` / `fp16` quantization tags** of 4B+ models — roughly double weight
  RAM for negligible tagging gains.
- **`gemma3:1b`** — text-only (no vision encoder); Ollama rejects image inputs.
- **`moondream`** — very small, but frequently fails to produce `pyimgtag`'s
  complete 9-field JSON schema cleanly.

---

## Step-by-Step Setup on Windows

### 1. Install Prerequisites

1. **Python 3.12+** from [python.org](https://www.python.org/downloads/) — check
   **"Add Python to PATH"**.
2. **Ollama for Windows** from [ollama.com/download](https://ollama.com/download).
3. **`exiftool`** (optional, needed for `--write-exif` and reliable HEIC/RAW EXIF):
   ```powershell
   winget install OliverBetz.ExifTool
   ```
4. **`pyimgtag`**:
   ```powershell
   pip install "pyimgtag[heic]"
   ```
   Add `raw` (`pip install "pyimgtag[heic,raw]"`) if you tag RAW camera files.

---

### 2. Cap Ollama Memory Usage on Windows

`pyimgtag` passes `num_predict: 1024` and `think: false`, but relies on
Ollama's server-side defaults for parallelism, loaded model count, and context
length. By default, Ollama may keep up to **3 models** in RAM simultaneously or
allocate a large KV cache — either of which can push a 16 GB system past 12 GB.

Set these persistent **User** environment variables in PowerShell:

```powershell
[Environment]::SetEnvironmentVariable("OLLAMA_NUM_PARALLEL", "1", "User")
[Environment]::SetEnvironmentVariable("OLLAMA_MAX_LOADED_MODELS", "1", "User")
[Environment]::SetEnvironmentVariable("OLLAMA_CONTEXT_LENGTH", "4096", "User")
[Environment]::SetEnvironmentVariable("OLLAMA_FLASH_ATTENTION", "1", "User")
[Environment]::SetEnvironmentVariable("OLLAMA_KV_CACHE_TYPE", "q8_0", "User")
[Environment]::SetEnvironmentVariable("OLLAMA_KEEP_ALIVE", "5m", "User")
```

What each variable enforces:

| Variable | Value | Why it matters for ≤ 12 GB CPU |
|---|---|---|
| `OLLAMA_NUM_PARALLEL` | `1` | Allocates a single KV cache slot instead of multiplying cache RAM across concurrent requests |
| `OLLAMA_MAX_LOADED_MODELS` | `1` | Prevents Ollama from keeping multiple models resident in RAM at once (default is `3`) |
| `OLLAMA_CONTEXT_LENGTH` | `4096` | Caps the KV cache; 4,096 tokens is ample for one image + prompt + 1,024-token JSON reply, whereas 32K–128K would waste gigabytes of RAM |
| `OLLAMA_FLASH_ATTENTION` | `1` | Required by Ollama to enable quantized KV cache |
| `OLLAMA_KV_CACHE_TYPE` | `q8_0` | Cuts KV cache RAM roughly in half compared to default `f16` (if a model warns about KV quantization, remove this variable — `OLLAMA_CONTEXT_LENGTH=4096` still keeps cache small) |
| `OLLAMA_KEEP_ALIVE` | `5m` | Automatically unloads the model from RAM 5 minutes after a run finishes |

*(You can also set the same variables via the Windows UI: **Start → Edit
environment variables for your account → New…**.)*

**Restart Ollama so the new settings take effect:**

1. Right-click the **Ollama** icon in the Windows system tray (bottom-right)
   and choose **Quit Ollama**.
2. Open a **new** PowerShell window (so it inherits the updated environment)
   and either relaunch the Ollama desktop app from Start or run `ollama serve`
   in a dedicated terminal window.

---

### 3. Pull a Model and Run Preflight

Pull one model from the tables above (for example, the recommended `gemma3:4b`):

```powershell
ollama pull gemma3:4b
```

Verify that Ollama, the model, and your photo folder are ready:

```powershell
pyimgtag preflight --model gemma3:4b --input-dir "C:\Users\YourName\Pictures"
```

Run a quick 5-image dry run to verify JSON output and measure per-image CPU
speed before tagging a large library:

```powershell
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

---

### 4. Recommended `pyimgtag` Flags for CPU-Only 16 GB Systems

Because `pyimgtag` defaults to `gemma4:e4b`, always pass `--model <tag>` on
every `run`, `judge`, `watch`, `preflight`, or `events name` command.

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
```

```powershell
# Photo quality scoring (Tier 1 or Tier 3 model)
pyimgtag judge `
  --input-dir "C:\Users\YourName\Pictures\Photos" `
  --model gemma3:4b `
  --max-dim 1024 `
  --timeout 300 `
  --jobs 1 `
  --no-web
```

```powershell
# Faster batch mode for large libraries (lower resolution + 2B model)
pyimgtag run `
  --input-dir "C:\Users\YourName\Pictures\Photos" `
  --model qwen3-vl:2b `
  --max-dim 768 `
  --timeout 240 `
  --jobs 1 `
  --no-web `
  --skip-existing
```

Why these flags matter on 16 GB CPU:

- **`--jobs 1`**: Keeps requests strictly serial. Do **not** use `-j 0` (auto
  sets `2` workers for Ollama) or `-j 2+` on CPU — parallel requests fight for
  CPU cores and increase memory overhead without improving throughput.
- **`--max-dim 1024` (or `768`)**: Default is `1280`. Reducing the longest edge
  cuts visual token count, speeds up CPU image encoding substantially, and keeps
  peak vision-encoder RAM lower with minimal effect on photo tagging quality.
- **`--timeout 300` (or `600` for Tier 3 7B–8B models)**: Default is `120`
  seconds. Cold model loads plus CPU generation of 700–900 JSON tokens can
  exceed 120 seconds on slower CPUs.
- **`--no-web`** (or set `PYIMGTAG_NO_WEB=1`): Skips launching the local
  FastAPI/uvicorn dashboard and browser tab during long runs, saving ~150–300 MB
  of RAM. You can inspect results afterward with `pyimgtag review` once Ollama
  unloads.
- **`--skip-existing`**: Safely resumes interrupted or overnight runs without
  re-running the model on already-tagged photos.

---

### 5. Verify RAM Usage Stays Under 12 GB

While `pyimgtag run` is actively tagging images, open a second PowerShell window
and check both Ollama's reported model footprint and the combined process
working set:

```powershell
# 1. Check loaded model size and confirm 100% CPU
ollama ps

# 2. Measure combined working-set RAM of Ollama + pyimgtag/Python
Get-Process ollama*, python*, pyimgtag* -ErrorAction SilentlyContinue |
  Measure-Object WorkingSet64 -Sum |
  ForEach-Object { "{0:N2} GB" -f ($_.Sum / 1GB) }
```

Expected readings:

- **Tier 1 (`gemma3:4b`, `qwen3.5:4b`, `qwen3-vl:4b`, `qwen2.5vl:3b`)**:
  `ollama ps` shows ~4–5.5 GB; combined total stays around **4.5–6.2 GB**.
- **Tier 2 (`qwen3-vl:2b`, `qwen3.5:2b`)**: combined total stays around
  **3.0–4.5 GB**.
- **Tier 3 (`qwen2.5vl:7b`, `qwen3-vl:8b`, `gemma4:e2b`)**: combined total
  stays around **8.5–10.5 GB** (still safely below 12 GB).

You can also open **Task Manager → Performance → Memory** and confirm that
**Available** RAM stays ≥ 2 GB and **Committed** does not climb far above
16 GB.

To immediately free all model RAM after a run instead of waiting for
`OLLAMA_KEEP_ALIVE`:

```powershell
ollama stop gemma3:4b
```

---

## Optional Local Models in `pyimgtag` (Search & Faces)

Two optional `pyimgtag` features download small local CPU models outside of
Ollama. Both fit comfortably inside a 12 GB budget as long as you do not run
them simultaneously with a large Tier 3 Ollama model:

- **Semantic search (`pyimgtag index` / `search`, `[search]` extra)**: Uses an
  int8-quantized CLIP ONNX model (`Xenova/clip-vit-base-patch32`, ~153 MB on
  disk, ~300–500 MB RAM during indexing). Run `ollama stop <model>` first if
  you want maximum free memory while indexing a large library.
- **Face detection (`pyimgtag faces`, `[face]` extra)**: Uses dlib `.dat`
  models (~130 MB on disk; requires CMake and Visual Studio C++ Build Tools on
  Windows). Unload Ollama (`ollama stop <model>`) before scanning and keep
  `-j` modest (for example `-j 2` or `-j 4`).

---

## Troubleshooting (Windows 16 GB CPU)

| Symptom | Cause | Fix |
|---|---|---|
| `Ollama did not answer within 120s` | CPU inference or cold model load took longer than the default timeout | Pass `--timeout 300` (or `600` for 7B–8B / `gemma4:e2b`), lower `--max-dim 768`, or switch to a Tier 1/2 model |
| `model requires more system memory` or PC freezes / disk hits 100% | Model + KV cache exceeded free RAM and triggered heavy Windows paging | Confirm `OLLAMA_NUM_PARALLEL=1`, `OLLAMA_MAX_LOADED_MODELS=1`, `OLLAMA_CONTEXT_LENGTH=4096`; **Quit and restart Ollama** from the tray; switch from `gemma4:e4b` to `gemma3:4b` or `qwen3-vl:4b` |
| `does not support images` | Pulled a text-only model (such as `gemma3:1b`) | Pull a vision-capable model from the tables above (e.g., `ollama pull gemma3:4b`) |
| `Could not parse JSON from model response` | Model failed to follow the 9-field schema or truncated its reply | Stick to Tier 1–3 models listed above; avoid `moondream`; optionally set `$env:PYIMGTAG_PARSE_ERROR_LOG = "$env:TEMP\pyimgtag-parse.log"` to inspect raw output |
| RAM stays high after `pyimgtag` finishes | Ollama keeps the model warm in memory until `OLLAMA_KEEP_ALIVE` expires | Run `ollama stop <model>` to unload immediately, or shorten `OLLAMA_KEEP_ALIVE` (e.g., `2m`) |
| `ollama ps` still shows a large model alongside the new one | `OLLAMA_MAX_LOADED_MODELS` was not applied before Ollama started | Quit Ollama from the system tray and relaunch it so it picks up the User environment variables |
| Tagging a large library takes too long on CPU | Vision encoding + token generation on CPU is inherently slower than GPU | Use `qwen3-vl:2b` or `gemma3:4b` with `--max-dim 768 --no-web --skip-existing` and process in resumable batches (e.g., `--limit 200`) |
