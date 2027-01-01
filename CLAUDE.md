# pyimgtag

macOS image tagger using local Ollama Gemma vision model with EXIF GPS reverse geocoding.

## Tech Stack

- Python 3.12+ (`requires-python = ">=3.12"`), requests, Pillow
- Ollama HTTP API (gemma4:e4b default model)
- Nominatim reverse geocoding with disk cache
- Optional: pillow-heif (HEIC), exiftool (reliable HEIC EXIF)
- `pyproject.toml` with src layout
- Optional extras: [heic], [photos], [photos-db], [face], [ocr], [review], [raw], [vocab], [dedup], [mcp], [search], [all], [dev], [lint], [security], [screenshot], [e2e]

## Commands

```bash
# Install (editable + all dev)
pip install -e ".[dev,lint,security]"

# Test
pytest tests/ -v
pytest tests/test_main.py -v                    # specific file
pytest tests/test_main.py::TestBuildParser -v    # specific class
pytest -n 0 -v                                   # sequential (debugging)

# Lint & format
ruff format src/ tests/
ruff check src/ tests/ --fix

# Type check (flags live in pyproject.toml — this is what CI runs)
python3 -m mypy src/pyimgtag/

# Security
python3 -m bandit -r src/pyimgtag/ -c pyproject.toml
python3 -m pip_audit

# Pre-commit
pre-commit run --all-files
```

## Architecture

```
src/pyimgtag/
  main.py              CLI entry point, subcommand dispatch (run/watch/status/reprocess/preflight/
                       cleanup/cleanup-drift/review/faces/query/index/search/events/export/
                       immich-sync/judge/tags/dedup/insights/mcp/prompt)
  models.py            Data classes (ExifData, TagResult, GeoResult, ImageResult)
  scanner.py           Directory and Photos library scanning
  exif_reader.py       EXIF GPS + date (exiftool primary, Pillow fallback)
  exif_writer.py       EXIF tag/description write-back
  exiftool.py          The one way to invoke exiftool: arguments go over in a UTF-8 argfile
                       (`-charset UTF8 -@`), never on argv, because on Windows the code-page
                       conversion turns any non-ASCII value or path into '?'. Values holding a
                       newline spill to `-TAG<=FILE`; `text=False` returns bytes for `-b`
  ollama_client.py     Ollama vision API client (1 call/image, rich structured response)
  cloud_clients.py     Anthropic / OpenAI / Gemini vision-API adapters
  vocabulary.py        Controlled tag vocabulary (JSON/YAML load + validate, synonym/plural
                       canonicalization, hierarchy roll-up, mapping stats)
  prompt_template.py   PromptBuilder: tagging prompt from template + vocabulary + language;
                       validates placeholders and guarantees the JSON-schema block
  concurrent_pipeline.py  Bounded order-preserving thread pool behind `-j/--jobs` for run and
                       judge (workers compute, main thread is the single writer, reorder
                       buffer keyed by sequence number), plus the process-wide `--max-rps`
                       token bucket and `-j 0` auto resolution
  geocoder.py          Nominatim reverse geocoder with JSON disk cache; network lookups are
                       serialized process-wide at 1 req/s so any `-j` stays policy-compliant
  filters.py           Date range filters plus the --bbox / --year / --month / day
                       parsers shared by the CLI and the query/map web APIs
  output_writer.py     JSON/CSV/JSONL output
  progress_db.py       Compatibility re-export of ProgressDB (real code lives in db/)
  db_location.py       resolve_db_path(): --db, then PYIMGTAG_DB, then the default
  db/                  SQLite persistence package: progress_db (ProgressDB facade, schema +
                       versioned migrations via PRAGMA user_version — latest is v19, which
                       adds nearest_country_code (ISO alpha-2 from Nominatim); v18
                       rewrites stored place names to one name; v17 adds media_type/
                       duration_sec for video),
                       image_db (ImageDB — incl. the bbox / ISO date-prefix query filters),
                       face_db (FaceDB), judge_db (JudgeDB), insights_db (InsightsDB —
                       SQL-side library aggregation for `insights`), dedup_db (DedupDB —
                       dedup_groups/dedup_members plus the phash columns), map_db (MapDB —
                       zoom-binned GPS clustering + month/day timeline aggregates),
                       search_db (SearchDB — CLIP embedding blobs + brute-force cosine
                       retrieval with a filter-then-rank path), events_db (EventsDB —
                       events/event_members plus the overlap reconciliation that keeps
                       event ids stable across re-detection)
  insights_report.py   Terminal + self-contained HTML renderers for the insights document
  mcp_server.py        MCP (stdio) tool surface over the DB for AI assistants: read tools always
                       registered, write tools only with --enable-writes /
                       PYIMGTAG_MCP_ENABLE_WRITES=1; thumbnails and export_photos resolve every
                       client path through the DB and export only under --export-root
  applescript_writer.py  Apple Photos keyword/description write-back via osascript
  dedup.py             Perceptual hash duplicate detection (per-run skip during `run --dedup`)
  dedup_groups.py      Library-wide dedup: banding index + union-find grouping, burst
                       classification, deterministic best-pick ranking (`--prefer`),
                       quarantine path mapping — pure functions, no DB/filesystem
  commands/dedup.py    `dedup scan|list|resolve|undo`: graduated safety model —
                       report-only default, --move-to (reversible), --delete --yes
                       (send2trash, [dedup] extra), Photos originals only tagged
  heic_converter.py    HEIC to JPEG conversion (macOS sips)
  raw_converter.py     RAW image thumbnail extraction (exiftool)
  cache.py             Simple JSON file cache
  judge_scorer.py      Compatibility score helper (passes through single 1–10 score)
  preflight.py         Shared preflight helpers
  run_session.py / run_registry.py  Run lifecycle/session tracking
  cleanup_drift.py     Drift detection for DB rows whose backing file is gone
  service_units.py     launchd plist / systemd user unit generation + install for `watch`
  commands/watch.py    `watch` polling daemon: stability gate, PID lock, graceful stop,
                       reuses commands/run._run_tagging for the actual tagging
  _face_dep_check.py   Friendly preflight for face_recognition_models
  hierarchy.py         The keyword taxonomy (People/Places/Tags/Events) shared by the
                       hierarchical XMP tags and the digiKam export, so the two cannot
                       drift; plus the 1-10 judge score to 1-5 star mapping
  interop_fixture.py   The Lightroom/digiKam verification fixture: a synthetic image plus a
                       sidecar pair carrying one sample that covers every taxonomy branch,
                       generated by `python -m pyimgtag.interop_fixture`. See
                       docs/interop-verification.md for the manual checklist it feeds
  commands/export.py   `export --format csv|json|digikam`: the whole DB out for another
                       photo manager; build_tag_tree/tag_tree_to_xml are pure functions
  video.py             Video support: ffmpeg/ffprobe keyframe extraction (external tool,
                       like exiftool — never a Python dep) plus aggregate_frames, the pure
                       fold from per-frame TagResults to one row for the clip
  events.py            Spatiotemporal clustering into events and trips — pure functions
                       over PhotoPoint records, no DB and no model call, so the boundary
                       rules are testable against fabricated timelines
  commands/events.py   `events detect|list|show|name|rename|apply`: naming sends metadata
                       only (never image bytes); apply materializes albums as folders,
                       Apple Photos albums (membership only) or Event/<name> keywords
  search/              Semantic search subpackage: embedder (Embedder protocol +
                       ClipOnnxEmbedder, so tests can substitute fixed vectors and never
                       download a model), model_cache (checksum-verified download of the
                       pinned CLIP ONNX files), indexer (incremental build_index)
  commands/search.py   `index` (embed a library) and `search` (free-text retrieval, or
                       query-by-example via --similar-to, which reuses an indexed photo's
                       stored vector and loads no model); structured filters select
                       candidates, cosine similarity orders them
  face/                Face pipeline subpackage: detection, embedding, clustering, naming,
                       ocr, thumb (detect, embed, cluster, name, OCR, thumbs) and
                       photos_importer (Apple Photos face/people import)
  review_server.py     `serve()` for `pyimgtag review`: a thin wrapper over webapp.serve
  commands/            Per-subcommand handlers (run, judge, db, query, tags, faces, ...)
  webapp/serve.py      serve_unified(): the one foreground launcher (uvicorn, browser-open
                       delay, "port in use" -> exit 1) behind `review`, `faces ui` and
                       `python -m pyimgtag.webapp`
  webapp/              FastAPI dashboard + review/faces/tags/query/search/events/judge/insights/
                       map/timeline/dedup/edit/about UIs; page HTML/CSS/JS lives in
                       webapp/templates/*.html, rendered via
                       Jinja2 (webapp/templating.py). webapp/static/ holds vendored front-end
                       assets (Leaflet, BSD-2) served by routes_static.py at /static — no CDN
                       anywhere; the only external request is map tiles (PYIMGTAG_MAP_TILES)
tests/                 Unit tests (no network, no Ollama required)
tests/workflows/       Tests that name a row of docs/testing/FEATURE-COVERAGE.csv with
                       @pytest.mark.workflow (see docs/testing/LOCAL-TESTING.md)
```

## Code Style

- ruff for linting & formatting (line length: 100, target py312)
- Type hints on all public functions/methods
- Google-style docstrings on public API; not required on private helpers where the name is self-explanatory
- Import sorting via ruff (isort rules)
- `from __future__ import annotations` for modern type syntax
- Use `X | None` instead of `Optional[X]`

## Branch Naming (Enforced by GitHub Ruleset)

- `feature/` — new features (**NOT** `feat/`)
- `fix/` — bug fixes
- `refactor/` — code refactoring
- `chore/` — maintenance
- `docs/` — documentation
- `test/` — test additions
- `ci/` — CI/CD changes
- `release/` — release prep
- `hotfix/` — urgent production fixes

## Commit Messages (Conventional Commits)

Format: `type(optional-scope): description`

| Type | Semver | Use for |
|---|---|---|
| `feat:` | MINOR | New feature |
| `fix:` | PATCH | Bug fix |
| `perf:` | PATCH | Performance improvement |
| `refactor:` | PATCH | Code change, no new feature/fix |
| `docs:` | — | Documentation only |
| `test:` | — | Tests only |
| `chore:` | — | Maintenance, tooling |
| `ci:` | — | CI/CD changes |
| `style:` | — | Formatting, whitespace |

Rules:
- First line under **72 characters**
- Imperative mood: "add", not "added" or "adds"
- Start description with **lowercase**
- **No period** at end of first line
- Breaking changes: append `!` after type (`feat!:`) or add `BREAKING CHANGE:` footer

## Pull Request Requirements

Enforced by GitHub ruleset:
- 1 approving review required
- Code owner review required for `src/pyimgtag/` and `.github/` (`@kurok`)
- Stale reviews dismissed on new push — re-approval needed
- All review threads resolved before merge
- Required linear history — squash or rebase only, no merge commits
- Status checks: `test (ubuntu-latest, 3.14)`, `test (macos-latest, 3.15)` and `test (windows-latest, 3.15)` must pass
- CodeQL analysis must pass

PR description must use the repo template (`.github/pull_request_template.md`):

```markdown
## Summary
<!-- what and why -->

## Changes
- bullet list of changes

## Related Issues
<!-- Closes #123 -->

## Testing
- [ ] All existing tests pass (`pytest`)
- [ ] New tests added for new functionality
- [ ] Tested manually (describe what you tested)

## Checklist
- [ ] Commit message follows Conventional Commits
- [ ] Code formatted and linted (`ruff format` + `ruff check`)
- [ ] Type checking passes (`mypy`)
- [ ] Pre-commit hooks pass (`pre-commit run --all-files`)
- [ ] No unnecessary files or debug code included
- [ ] Documentation updated if needed
- [ ] No secrets, credentials, or personal paths in code
```

## Testing Rules

- Tests must not require network access, Ollama, or external services
- Tests run in parallel (`pytest-xdist`) — no shared state between tests
- Use `tmp_path` fixture for all filesystem operations
- Coverage is uploaded to Codecov (informational, non-blocking — no enforced threshold)

## Dependencies

- Keep runtime dependencies minimal (currently: `requests`, `Pillow`, `imagehash`, `exifread`)
- Optional features go in `[project.optional-dependencies]` in `pyproject.toml`
- Guard optional imports with `try/except ImportError`
- New dependencies require justification in the PR description

## CI Pipeline (6 Jobs)

1. lint — ruff format check + ruff check (uv install)
2. typecheck — mypy (uv install)
3. pre-commit — hooks
4. test — each OS with the Python its users get: ubuntu-latest x 3.14 (Ubuntu 26.04 LTS python3), macos-latest x 3.15 (Homebrew python3 on macOS 27), windows-latest x 3.15 (python.org install manager default); coverage uploaded only from ubuntu
5. security — bandit + pip-audit
6. docker — build + smoke tests

## Workflow: Creating a Clean PR

1. Sync: `git fetch origin main && git checkout main && git pull`
   Always do this before creating a worktree or starting any work, even if you think main is current.
2. Create: `git checkout -b feature/descriptive-name`
3. Make changes in `src/pyimgtag/`, add tests in `tests/`
4. Run all checks before committing:
   ```bash
   ruff format src/ tests/             # format first
   pre-commit run --all-files          # MUST run this — uses pinned ruff v0.15.15
   python3 -m pytest tests/ -v
   python3 -m mypy src/pyimgtag/
   python3 -m bandit -r src/pyimgtag/ -c pyproject.toml
   ```
5. Commit with Conventional Commits: `feat: add x`, `fix: resolve y`
6. Push: `git push -u origin feature/descriptive-name`
7. Format before opening PR: `ruff format src/ tests/ && pre-commit run --all-files`
8. Verify your branch is rebased on the latest main before opening the PR:
   ```bash
   git fetch origin main
   git merge-base --is-ancestor origin/main HEAD || echo "WARNING: branch is not based on current main — rebase first"
   ```
   If the warning prints, run: `git rebase origin/main`
9. Create PR using the repo template: `gh pr create --title "type: description"`
10. Monitor CI: `gh run list --branch feature/descriptive-name`

> **Why `pre-commit run --all-files` must run last and is the source of truth:**
> The pre-commit config pins `ruff` at **v0.15.15** (`rev: v0.15.15` in `.pre-commit-config.yaml`).
> The locally installed `ruff` will often be a newer version with different formatting rules.
> Running `ruff format` directly uses the local version and may leave diffs that the pinned
> CI version will reformat, failing the `pre-commit` CI job.
> Always use `pre-commit run --all-files` as the final format/lint step — it installs and
> runs the exact pinned version that CI uses.

## Important Notes

- CLI uses subcommands: `pyimgtag run`, `pyimgtag watch`, `pyimgtag status`, `pyimgtag reprocess`, `pyimgtag preflight`, `pyimgtag cleanup`, `pyimgtag cleanup-drift`, `pyimgtag review`, `pyimgtag faces`, `pyimgtag query`, `pyimgtag index`, `pyimgtag search`, `pyimgtag events`, `pyimgtag export`, `pyimgtag immich-sync`, `pyimgtag judge`, `pyimgtag tags`, `pyimgtag dedup`, `pyimgtag insights`, `pyimgtag mcp`, `pyimgtag prompt`
- `--write-back` flag enables writing tags/description back to Apple Photos via AppleScript
- One Ollama call per image with structured JSON prompt (rich metadata)
- EXIF GPS is source of truth for location — model does not guess location
- Geocoding results cached at ~/.cache/pyimgtag/ (rounded to ~1km)
- Nominatim rate limit: max 1 request/sec
- exiftool preferred for HEIC EXIF; Pillow is fallback
- Never commit `.env` or secrets
- Release: the version comes from the git tag through setuptools-scm (`dynamic = ["version"]`,
  written to `src/pyimgtag/_version.py` at build time). There is no version string to edit in
  `pyproject.toml` or `src/pyimgtag/__init__.py`, and `uv.lock` records `pyimgtag` as an editable
  source with no version, so neither changes. Steps:
  1. On a `release/` branch, move the `[Unreleased]` CHANGELOG entries into `## [X.Y.Z] - YYYY-MM-DD`
     (add any merged PRs it misses) and open a PR. `SECURITY.md` states a policy ("only the most
     recent minor release"), not a version list, so it needs no edit.
  2. After the PR merges, tag the merge commit and push the tag:
     `git tag -a vX.Y.Z -m "pyimgtag X.Y.Z" <merge-sha> && git push origin vX.Y.Z`
  3. The `v*` tag triggers `release.yml` (GitHub release) and `publish.yml` (PyPI). Check both runs
     and the PyPI version.
- Merged PR branches are not always deleted on the remote: check that a `release/vX.Y.Z` name is
  free before pushing one.
- Bandit skips: B404/B603/B607 (exiftool subprocess with fixed args)
