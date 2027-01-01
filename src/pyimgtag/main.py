"""CLI entry point and orchestration for pyimgtag."""

from __future__ import annotations

import argparse
import math
import os
import sqlite3
import sys
from typing import Any

from pyimgtag import __version__
from pyimgtag.ollama_defaults import DEFAULT_OLLAMA_MODEL, ollama_url_from_env
from pyimgtag.scanner import DEFAULT_EXTENSIONS_ARG

_HIERARCHICAL_KEYWORDS_HELP = (
    "Also write XMP-lr:HierarchicalSubject and XMP-digiKam:TagsList trees "
    "and include each leaf in XMP-dc:Subject for Adobe Bridge"
)
_DEFAULT_DB_HELP = (
    "Path to progress database (default: $PYIMGTAG_DB if set, else ~/.cache/pyimgtag/progress.db)"
)


# Per-subcommand help. Each entry is (summary, description, epilog):
#   - summary:     the one-liner shown under ``pyimgtag -h``
#   - description: the overview shown at the top of ``pyimgtag <name> -h``
#   - epilog:      a worked-example block shown at the bottom of ``pyimgtag <name> -h``
# The example blocks rely on a raw formatter (see ``_sub``) to keep their line breaks.
_SUBCOMMAND_HELP: dict[str, tuple[str, str, str]] = {
    "run": (
        "Tag images (default workhorse)",
        "Tag images with the local vision model and EXIF GPS reverse geocoding.\n"
        "Each image gets tags, a scene summary, and rich metadata; results can be\n"
        "written back to Apple Photos (macOS) or to image EXIF/XMP sidecars.",
        """\
Examples:
  # Tag every image in an exported folder
  pyimgtag run --input-dir ~/Pictures/export

  # Tag an Apple Photos library and write keywords + description back (macOS)
  pyimgtag run --photos-library ~/Pictures/Photos.photoslibrary --write-back

  # Resume a large library, reusing cached model results for unchanged files
  pyimgtag run --photos-library LIB --resume-from-db

  # Fastest resume: fully skip photos already complete in the DB
  pyimgtag run --photos-library LIB --skip-existing

  # Use a hosted backend instead of local Ollama
  pyimgtag run --input-dir DIR --backend anthropic --api-key sk-...
""",
    ),
    "status": (
        "Show progress stats from the DB",
        "Print counts of processed images by status (ok / error) from the progress\ndatabase.",
        """\
Examples:
  pyimgtag status
  pyimgtag status --db ./my-run.db
""",
    ),
    "reprocess": (
        "Reset DB entries so photos get re-tagged",
        "Clear processed-image rows so the next run re-tags them. Omit --status to\n"
        "reset everything (requires --yes), or pass --status error to retry only\n"
        "failed images.",
        """\
Examples:
  # Retry only the images that errored last run
  pyimgtag reprocess --status error

  # Reset the whole database (clears all tagging progress)
  pyimgtag reprocess --yes
""",
    ),
    "preflight": (
        "Run preflight checks for prerequisites and exit",
        "Check that prerequisites are in place (Ollama reachable, model pulled,\n"
        "source path readable) and exit without tagging. Optional tools\n"
        "(exiftool, ffmpeg) are reported as warnings.",
        """\
Examples:
  pyimgtag preflight
  pyimgtag preflight --model """
        + DEFAULT_OLLAMA_MODEL
        + """ --input-dir ~/Pictures/export
""",
    ),
    "cleanup": (
        "List photos flagged for cleanup (delete/review) and exit",
        "List photos the model flagged for cleanup. Shows 'delete' candidates by\n"
        "default; add --include-review to also list 'review' candidates.",
        """\
Examples:
  pyimgtag cleanup
  pyimgtag cleanup --include-review
""",
    ),
    "cleanup-drift": (
        "Find DB rows whose backing file is gone (and, on macOS, photos that "
        "Apple Photos no longer indexes). Use --prune to actually delete them.",
        "Find progress-DB rows whose backing file is gone (and, on macOS, photos\n"
        "Apple Photos no longer indexes). Lists dead rows by default; use --prune\n"
        "to delete them from the database.",
        """\
Examples:
  # Dry run: list the dead rows (default behaviour)
  pyimgtag cleanup-drift

  # Actually delete the dead rows from the DB
  pyimgtag cleanup-drift --prune
""",
    ),
    "review": (
        "Launch the local review UI (requires pyimgtag[review])",
        "Start the local web UI to browse, filter, and edit tagged images.\n"
        "Requires the [review] extra: pip install 'pyimgtag[review]'.",
        """\
Examples:
  pyimgtag review
  pyimgtag review --port 9000 --no-browser
""",
    ),
    "faces": (
        "Face detection, clustering, and tagging",
        "Detect faces, cluster them into people, review/label the clusters, and\n"
        "write person keywords back to images. Requires the [face] extra. Run the\n"
        "sub-actions in order: scan -> cluster -> review -> apply.",
        """\
Examples:
  pyimgtag faces scan --input-dir ~/Pictures/export
  pyimgtag faces cluster --eps 0.5 --min-samples 2
  pyimgtag faces review
  pyimgtag faces apply --write-exif
  pyimgtag faces ui            # web UI for naming and merging people

  # Name auto clusters without typing — pick whichever fits your library:
  pyimgtag faces import-photos                     # read names from the Photos DB (osxphotos)
  pyimgtag faces match-references ~/faces/refs     # match clusters to labeled images
  pyimgtag faces capture-names --live --apply      # OCR names off the People-view screenshot

  pyimgtag faces recluster --yes        # clear auto-clusters and re-cluster
  pyimgtag faces reset-untrusted --yes  # drop non-trusted faces, keep named people
  pyimgtag faces reset --yes            # wipe ALL faces/persons and start over

Reset/recluster actions show a preview of what would change; add --yes to apply.
Run them when no 'faces scan' is in progress — a scan re-clusters in the
background, which would race a concurrent reset/recluster.
Run 'pyimgtag faces <action> -h' for action-specific options.
""",
    ),
    "query": (
        "Query images with advanced filters",
        "Query tagged images with filters (tag, city, country, scene category,\n"
        "text presence, cleanup class, status, geographic box, capture year or\n"
        "month) and print them as a table, JSON, or bare file paths.",
        """\
Examples:
  pyimgtag query --tag sunset --country US
  pyimgtag query --scene-category outdoor_travel --format paths
  pyimgtag query --status error --format json

  # Photos taken inside a geographic box (same slice the /map page shows)
  pyimgtag query --bbox 39.30,-9.30,39.42,-9.10 --format paths

  # A box crossing the antimeridian (lon1 > lon2). Use --bbox=... when the
  # first value is negative, so argparse does not read it as a flag.
  pyimgtag query --bbox=-20,170,-10,-170

  # Time slices, composable with every other filter
  pyimgtag query --year 2024 --tag beach
  pyimgtag query --month 2024-03 --city Lisbon --format json
""",
    ),
    "index": (
        "Build the local semantic-search embedding index",
        "Embed every photo with a local CLIP model so 'pyimgtag search' can find\n"
        "them by description. Incremental: unchanged files are skipped. Model\n"
        "files (~153 MB) download once to ~/.cache/pyimgtag/search_models/.\n"
        "Needs the [search] extra: pip install 'pyimgtag[search]'",
        """\
Examples:
  pyimgtag index --input-dir ~/Pictures/exported
  pyimgtag index --photos-library ~/Pictures/Photos.photoslibrary
  pyimgtag index --input-dir ~/Pictures --rebuild     # re-embed everything
""",
    ),
    "search": (
        "Find photos by describing them, or by example",
        "Rank photos by how well they match a free-text description -- or, with\n"
        "--similar-to, how much they look like a photo you already have --\n"
        "using the index built by 'pyimgtag index'. Everything runs on-device:\n"
        "the query is embedded locally and never leaves the machine. Structured\n"
        "filters compose -- they select the candidates, similarity orders them.",
        """\
Examples:
  pyimgtag search "foggy morning on a red bridge"
  pyimgtag search "kids jumping into a pool" --top 25 --format paths
  pyimgtag search "beach sunset" --person Alice --year 2024 --min-score 7

  # Query by example: more photos like this one
  pyimgtag search --similar-to ~/Pictures/exported/IMG_4211.jpg --top 20
  pyimgtag search --similar-to IMG_4211.jpg --person Alice --format paths

  # Tighten it to the same scene rather than broad similarity
  pyimgtag search --similar-to IMG_4211.jpg --min-similarity 0.95
""",
    ),
    "events": (
        "Group photos into events and trips, name them, make albums",
        "Cluster the library into the unit people actually think in -- an\n"
        "afternoon, a dinner, a week away -- from capture times and GPS the\n"
        "tagger already stored. No model call and no new dependency: the\n"
        "clustering is arithmetic over the DB. 'name' can ask a local text\n"
        "model for better titles; without it every event still gets a\n"
        "deterministic name.",
        """\
Examples:
  pyimgtag events detect                        # cluster everything in the DB
  pyimgtag events detect --gap-hours 8 --distance-km 50
  pyimgtag events detect --refresh-dates        # re-read capture dates first (no model)
  pyimgtag events list                          # id, name, dates, trip, count
  pyimgtag events list --unassigned             # photos with no capture date
  pyimgtag events show 12

  # Better names from a local text model (optional)
  pyimgtag events name
  pyimgtag events rename 12 "Anniversary dinner"

  # Turn events into albums
  pyimgtag events apply --export-dir ~/Albums   # a folder per event (symlinks)
  pyimgtag events apply --photos-albums         # Apple Photos albums (macOS)
  pyimgtag events apply --write-keywords        # Event/<name> in the file's metadata
""",
    ),
    "export": (
        "Export the whole library for another photo manager",
        "Dump everything the database knows -- tags, places, judge scores, the\n"
        "event each photo belongs to -- in a format another tool can read.\n"
        "csv and json are flat; digikam is the tag tree as XML. digiKam itself\n"
        "reads the tree from the photos: run --write-exif --hierarchical-keywords.",
        """\
Examples:
  pyimgtag export --format csv --output library.csv
  pyimgtag export --format json --output library.json
  pyimgtag export --format digikam --output tags.xml
""",
    ),
    "immich-sync": (
        "Push tags and favourites to an immich server (experimental)",
        "Match each local photo to an immich asset by filename and capture date,\n"
        "then push its tags and, above --favorite-min-score, mark it a favourite.\n"
        "One-way: nothing is ever read back from immich into the database.\n"
        "Dry run by default -- nothing is written until you pass --apply.",
        """\
Examples:
  export IMMICH_API_KEY=...
  pyimgtag immich-sync --url https://immich.example.com            # dry run
  pyimgtag immich-sync --url https://immich.example.com --apply
  pyimgtag immich-sync --url ... --favorite-min-score 8 --apply
""",
    ),
    "judge": (
        "Score photos with the professional photo-judge rubric",
        "Score photos 1-10 with the photo-judge rubric and print a ranked list.\n"
        "Optionally write the score back to Apple Photos as a keyword.",
        """\
Examples:
  pyimgtag judge --input-dir ~/Pictures/export --min-score 7
  pyimgtag judge --photos-library LIB --sort-by score --verbose
""",
    ),
    "watch": (
        "Continuously tag new and changed photos (polling daemon)",
        "Re-scan the source every --interval seconds and run the standard incremental\n"
        "tagging pipeline on files that are new or changed. A file is only processed\n"
        "once its size and mtime are unchanged across two consecutive polls, so\n"
        "half-copied imports are never tagged. Accepts the same flags as 'run'\n"
        "(--skip-existing is implied; --dry-run/--no-cache are not supported).\n"
        "One watch per progress DB: a second instance exits with the holder's PID.",
        """\
Examples:
  pyimgtag watch --input-dir ~/Pictures/exported                # foreground, every 5 min
  pyimgtag watch --input-dir ~/Pictures --interval 60 --no-web
  pyimgtag watch --photos-library ~/Pictures/Photos\\ Library.photoslibrary --interval 900
  pyimgtag watch --input-dir ~/Pictures --install-service       # launchd / systemd unit
  pyimgtag watch --uninstall-service

Stop with Ctrl-C / SIGTERM (or the dashboard Stop button): the in-flight image
finishes, the DB is committed, and the lock is released.
""",
    ),
    "prompt": (
        "Inspect the tagging prompt template",
        "Print the default tagging prompt template so you can copy it, edit the\n"
        "domain wording, and pass it back with 'pyimgtag run --prompt-template'.\n"
        "Placeholders: {context} {vocabulary} {language} {max_tags} {fields}.",
        """\
Examples:
  pyimgtag prompt show > my-prompt.txt      # default template with placeholders
  pyimgtag prompt show --rendered           # fully expanded prompt, no placeholders
  pyimgtag run --input-dir ~/Pictures --prompt-template my-prompt.txt
""",
    ),
    "insights": (
        "Summarise the tagged library (terminal, HTML, or JSON report)",
        "Aggregate everything already in the progress DB — totals, dates, places,\n"
        "tags, people, judge scores, cleanup candidates — into one report.\n"
        "Pure SQL aggregation: no model calls, no image reads except the\n"
        "thumbnails inlined into the HTML report.",
        """\
Examples:
  pyimgtag insights                          # terminal summary
  pyimgtag insights --output report.html     # self-contained HTML report
  pyimgtag insights --format json            # machine-readable
  pyimgtag insights --top 25 --output report.html --no-thumbnails
""",
    ),
    "dedup": (
        "Find and resolve duplicate photos and bursts",
        "Group photos by perceptual hash, pick the copy worth keeping, and act on\n"
        "the rest. Report-only by default: --move-to relocates the losers (fully\n"
        "reversible with 'dedup undo'), --delete --yes sends them to the OS trash.\n"
        "Apple Photos originals are never touched on disk — they are tagged with\n"
        "the 'pyimgtag:duplicate' keyword instead. Run 'judge' first for the best\n"
        "best-pick quality.",
        """\
Examples:
  pyimgtag dedup scan                          # hash the library and build the plan
  pyimgtag dedup scan --threshold 8            # looser: also groups bursts
  pyimgtag dedup list                          # groups, best pick, reclaimable bytes
  pyimgtag dedup resolve                       # print the plan, change nothing
  pyimgtag dedup resolve --move-to ~/pyimgtag-duplicates
  pyimgtag dedup resolve --delete --yes        # OS trash (needs the [dedup] extra)
  pyimgtag dedup undo                          # move quarantined copies back

Ranking order for the keeper (reorder with --prefer):
  judge score -> resolution -> file size -> format (RAW > HEIC > JPEG > TIFF > PNG)
  -> oldest mtime -> path
""",
    ),
    "mcp": (
        "Serve the library to AI assistants over MCP (stdio)",
        "Expose the tagged library to any MCP client (Claude Desktop, Claude Code,\n"
        "...) as structured tools: query photos, read one photo's metadata, fetch a\n"
        "thumbnail, list tags/people, rank judged photos, summarise the library.\n"
        "Read-only by default; images never leave the machine except as thumbnails.\n"
        "Write tools (set_tags, set_cleanup_class, rename_person, export_photos) are\n"
        "registered only with --enable-writes or PYIMGTAG_MCP_ENABLE_WRITES=1, and\n"
        "export_photos copies only into the directory given by --export-root.\n"
        "Needs the [mcp] extra: pip install 'pyimgtag[mcp]'.",
        """\
Examples:
  pyimgtag mcp                                  # read-only stdio server, default DB
  pyimgtag mcp --db ~/photos.db                 # serve a specific database
  pyimgtag mcp --enable-writes --export-root ~/Desktop/pyimgtag-export

Claude Desktop (claude_desktop_config.json) / Claude Code (.mcp.json):
  {
    "mcpServers": {
      "pyimgtag": {
        "command": "pyimgtag",
        "args": ["mcp"]
      }
    }
  }

With writes enabled:
  {
    "mcpServers": {
      "pyimgtag": {
        "command": "pyimgtag",
        "args": ["mcp", "--enable-writes", "--export-root", "/Users/me/photo-exports"],
        "env": {"PYIMGTAG_MCP_ENABLE_WRITES": "1"}
      }
    }
  }
""",
    ),
    "tags": (
        "Manage tags across the image database",
        "List, rename, delete, or merge tags across all images in the database.",
        """\
Examples:
  pyimgtag tags list
  pyimgtag tags rename beach seaside
  pyimgtag tags merge seaside beach
  pyimgtag tags delete blurry --dry-run

Run 'pyimgtag tags <action> -h' for action-specific options.
""",
    ),
}


def _sub(subparsers: Any, name: str) -> argparse.ArgumentParser:
    """Register a top-level subcommand with a documented ``-h`` page.

    Looks up the summary, description, and worked-example epilog from
    :data:`_SUBCOMMAND_HELP` and wires up
    :class:`argparse.RawDescriptionHelpFormatter` so the example block's line
    breaks survive into the rendered help.

    Args:
        subparsers: The subparsers action returned by ``add_subparsers``.
        name: The subcommand name; must be a key in :data:`_SUBCOMMAND_HELP`.

    Returns:
        The created :class:`argparse.ArgumentParser` for the subcommand.
    """
    summary, description, epilog = _SUBCOMMAND_HELP[name]
    return subparsers.add_parser(
        name,
        help=summary,
        description=description,
        epilog=epilog,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )


def add_web_flags(parser: argparse.ArgumentParser) -> None:
    """Register the five standard dashboard flags on ``parser``.

    Flags: ``--web``, ``--no-web``, ``--web-host``, ``--web-port``,
    ``--no-browser``. Defaults match the dashboard's ``web_enabled``
    resolution semantics — dashboard on by default unless ``--no-web`` or
    ``PYIMGTAG_NO_WEB=1``.
    """
    parser.add_argument(
        "--web",
        action="store_true",
        help="Force-enable the live dashboard (overrides PYIMGTAG_NO_WEB)",
    )
    parser.add_argument(
        "--no-web",
        action="store_true",
        help="Disable the live dashboard (terminal-only mode)",
    )
    parser.add_argument(
        "--web-host",
        default="127.0.0.1",
        help="Dashboard bind host (default: 127.0.0.1)",
    )
    parser.add_argument(
        "--web-port",
        type=int,
        default=8770,
        help="Dashboard bind port (default: 8770)",
    )
    parser.add_argument(
        "--no-browser",
        action="store_true",
        help="Do not open the dashboard in a browser",
    )


def _add_run_subcommand(subparsers: Any) -> None:
    _add_run_flags(_sub(subparsers, "run"))


def _add_watch_subcommand(subparsers: Any) -> None:
    watch_p = _sub(subparsers, "watch")
    watch_p.add_argument(
        "--interval",
        type=float,
        default=300.0,
        metavar="SECONDS",
        help="Poll interval in seconds (default: 300)",
    )
    watch_p.add_argument(
        "--max-cycles",
        type=int,
        default=0,
        metavar="N",
        help="Exit after N poll cycles (default: 0 = run until stopped)",
    )
    watch_p.add_argument(
        "--install-service",
        action="store_true",
        help=(
            "Write and load a launchd agent (macOS) / systemd user unit (Linux) that runs "
            "this exact watch command at login; prints a Task Scheduler recipe on Windows"
        ),
    )
    watch_p.add_argument(
        "--uninstall-service",
        action="store_true",
        help="Unload and remove the unit created by --install-service",
    )
    watch_p.add_argument(
        "--force",
        action="store_true",
        help="Allow --install-service to overwrite an existing unit file",
    )
    _add_run_flags(watch_p)


def _add_run_flags(run_p: argparse.ArgumentParser) -> None:
    """Register the tagging flags shared by ``run`` and ``watch``."""
    src = run_p.add_mutually_exclusive_group(required=False)
    src.add_argument("--input-dir", help="Path to an exported image folder")
    src.add_argument("--photos-library", help="Path to an Apple Photos library package")
    run_p.add_argument(
        "--backend",
        choices=("ollama", "anthropic", "openai", "gemini"),
        default=os.environ.get("PYIMGTAG_BACKEND") or "ollama",
        help=(
            "Vision-model backend. 'ollama' (default) calls a local or remote "
            "Ollama server; 'anthropic', 'openai', and 'gemini' call hosted "
            "APIs and require an API key (ANTHROPIC_API_KEY, OPENAI_API_KEY, "
            "GOOGLE_API_KEY respectively, or pass --api-key)."
        ),
    )
    run_p.add_argument(
        "--model",
        default=None,
        help=(
            f"Model name. Backend-specific defaults: ollama={DEFAULT_OLLAMA_MODEL}, "
            "anthropic=claude-sonnet-4-6, openai=gpt-4o-mini, gemini=gemini-1.5-flash."
        ),
    )
    run_p.add_argument(
        "--ollama-url",
        default=ollama_url_from_env(),
        help="Ollama base URL (used when --backend=ollama; supports remote Ollama too)",
    )
    run_p.add_argument(
        "--api-base",
        default=None,
        help="Override the cloud-API base URL (anthropic / openai / gemini)",
    )
    run_p.add_argument(
        "--api-key",
        default=None,
        help=(
            "Cloud-API key (prefer env var — this value is visible in process "
            "listings on shared machines). Env vars: ANTHROPIC_API_KEY, "
            "OPENAI_API_KEY, GEMINI_API_KEY / GOOGLE_API_KEY."
        ),
    )
    run_p.add_argument(
        "--max-dim",
        type=int,
        default=1280,
        help="Max image dimension sent to model (default: 1280)",
    )
    run_p.add_argument(
        "--timeout", type=_positive_int, default=120, help="Model request timeout in seconds"
    )
    run_p.add_argument(
        "--limit", type=_non_negative_int, help="Max images to process (0 = no limit)"
    )
    run_p.add_argument("--date", type=_date_arg, help="Process only this date (YYYY-MM-DD)")
    run_p.add_argument(
        "--date-from", type=_date_arg, help="Process images from this date (YYYY-MM-DD)"
    )
    run_p.add_argument(
        "--date-to", type=_date_arg, help="Process images up to this date (YYYY-MM-DD)"
    )
    run_p.add_argument(
        "--hierarchical-keywords",
        action="store_true",
        help=_HIERARCHICAL_KEYWORDS_HELP,
    )
    run_p.add_argument(
        "--write-rating",
        action="store_true",
        help=(
            "With --write-exif or --sidecar-only: map any stored 1-10 judge score "
            "onto the XMP 1-5 star rating"
        ),
    )
    run_p.add_argument(
        "--include-video",
        action="store_true",
        help=(
            "Also tag video clips. Frames are sampled with ffmpeg and the per-frame "
            "results aggregated into one row. Needs ffmpeg and ffprobe on PATH"
        ),
    )
    run_p.add_argument(
        "--video-frames",
        type=int,
        default=3,
        metavar="N",
        help="Frames to sample per clip with --include-video (default: 3)",
    )
    run_p.add_argument(
        "--video-extensions",
        default=None,
        metavar="EXTS",
        help="Comma-separated video extensions (default: mp4,mov,m4v)",
    )
    run_p.add_argument(
        "--extensions",
        default=DEFAULT_EXTENSIONS_ARG,
        help=(
            f"Comma-separated file extensions to scan (default: {DEFAULT_EXTENSIONS_ARG}). "
            "Add RAW formats as needed, e.g. jpg,jpeg,cr2,nef,arw,dng,raf,orf,rw2"
        ),
    )
    run_p.add_argument(
        "--vocabulary",
        default=None,
        help=(
            "Controlled tag vocabulary file (.json, or .yaml with the [vocab] extra). "
            "Embedded in the prompt and used to canonicalize model tags via synonyms; "
            "'strict: true' drops off-vocabulary tags. Env: PYIMGTAG_VOCABULARY."
        ),
    )
    run_p.add_argument(
        "--prompt-template",
        default=None,
        help=(
            "Custom tagging prompt template file (see 'pyimgtag prompt show'). "
            "The JSON-schema block is validated or injected automatically. "
            "Env: PYIMGTAG_PROMPT_TEMPLATE."
        ),
    )
    run_p.add_argument(
        "--tag-language",
        default=None,
        metavar="LANG",
        help=(
            "Ask the model to write tags and summaries in this language (e.g. 'ru', "
            "'Portuguese'). With --vocabulary only the summary is localized. Model-dependent."
        ),
    )
    run_p.add_argument("--skip-no-gps", action="store_true", help="Skip images without GPS data")
    run_p.add_argument("--dry-run", action="store_true", help="Read-only mode, print results only")
    run_p.add_argument("--output-json", help="Write results to a JSON file")
    run_p.add_argument("--output-csv", help="Write results to a CSV file")
    run_p.add_argument("--jsonl-stdout", action="store_true", help="JSONL output to stdout")
    run_p.add_argument("--verbose", "-v", action="store_true", help="Verbose per-file output")
    run_p.add_argument("--cache-dir", help="Geocoding cache directory")
    run_p.add_argument(
        "--dedup", action="store_true", help="Detect and skip duplicate images via phash"
    )
    run_p.add_argument(
        "--dedup-threshold", type=int, default=5, help="Hamming distance threshold (default: 5)"
    )
    run_p.add_argument("--db", help=_DEFAULT_DB_HELP)
    run_p.add_argument(
        "--no-cache", action="store_true", help="Skip progress database, reprocess all images"
    )
    run_p.add_argument(
        "--skip-if-tagged",
        action="store_true",
        help=(
            "Skip Ollama processing for photos that already have keywords in Apple Photos "
            "(--photos-library only; reads existing keywords before tagging)"
        ),
    )
    run_p.add_argument(
        "--skip-existing",
        action="store_true",
        help=(
            "Fully skip any unchanged photo that already has a usable result in the DB "
            "(status ok + non-empty tags): no EXIF re-read, geocoding, write-back, or DB "
            "rewrite. Fastest way to resume a large, mostly-tagged library. Note: cached "
            "photos are NOT (re)written even with --write-back/--write-exif. Takes "
            "precedence over --resume-from-db. Ignored when --no-cache is set."
        ),
    )
    run_p.add_argument(
        "--resume-from-db",
        action="store_true",
        help=(
            "Reuse cached model results for unchanged files; only re-runs local enrichment "
            "(EXIF, geocoding). Ignored when --no-cache is set."
        ),
    )
    run_p.add_argument(
        "--resume-threaded",
        action="store_true",
        help=(
            "With --resume-from-db: enrich cached items in a background thread while "
            "the main thread keeps sending uncached files to Ollama."
        ),
    )
    run_p.add_argument(
        "--write-back",
        action="store_true",
        help="Write tags/description back to Apple Photos (macOS + --photos-library only)",
    )
    run_p.add_argument(
        "--write-back-mode",
        choices=("overwrite", "append"),
        default="overwrite",
        help=(
            "Write-back strategy: overwrite replaces all keywords; "
            "append merges new tags with existing ones (default: overwrite)"
        ),
    )
    run_p.add_argument(
        "--write-exif",
        action="store_true",
        help="Write description and keywords to image EXIF via exiftool",
    )
    run_p.add_argument(
        "--sidecar-only",
        action="store_true",
        help="Write metadata to an XMP sidecar (.xmp) instead of modifying the original file",
    )
    run_p.add_argument(
        "--metadata-format",
        choices=["auto", "xmp", "iptc", "exif"],
        default="auto",
        help="Metadata fields to write when using --write-exif (default: auto writes all fields)",
    )
    run_p.add_argument(
        "--no-recursive",
        action="store_true",
        help="Only scan the top-level directory (do not descend into subdirectories)",
    )
    run_p.add_argument(
        "--newest-first",
        action="store_true",
        help="Process newest files first (by modification time)",
    )
    _add_concurrency_flags(run_p)
    add_web_flags(run_p)


def _add_concurrency_flags(p: argparse.ArgumentParser) -> None:
    """Register ``-j/--jobs`` and ``--max-rps`` (shared by ``run`` and ``judge``)."""
    p.add_argument(
        "--jobs",
        "-j",
        type=_non_negative_int,
        default=1,
        metavar="N",
        help=(
            "Concurrent model requests (default 1 = serial, unchanged behaviour). "
            "Workers only compute; SQLite writes, output rows, and write-back stay "
            "single-threaded and in scan order. Try -j 4..8 for cloud backends and "
            "-j 2..4 for Ollama (raise OLLAMA_NUM_PARALLEL to match). "
            "0 = auto (2 for ollama, min(8, CPUs) for cloud backends)."
        ),
    )
    p.add_argument(
        "--max-rps",
        type=float,
        default=None,
        metavar="RPS",
        help=(
            "Cap model requests per second across all workers (default: unlimited). "
            "Safety valve for cloud rate limits; 429/503 responses are retried with "
            "Retry-After or exponential backoff regardless."
        ),
    )


def _add_status_reprocess_preflight_subcommands(subparsers: Any) -> None:
    status_p = _sub(subparsers, "status")
    status_p.add_argument("--db", help=_DEFAULT_DB_HELP)
    _add_format_arg(status_p)

    reprocess_p = _sub(subparsers, "reprocess")
    reprocess_p.add_argument("--db", help=_DEFAULT_DB_HELP)
    reprocess_p.add_argument(
        "--status",
        help="Only reset entries with this status (e.g. 'error'). Omit to reset everything.",
    )
    reprocess_p.add_argument(
        "--yes",
        action="store_true",
        default=False,
        help="Confirm resetting ALL rows (required when --status is omitted).",
    )

    preflight_p = _sub(subparsers, "preflight")
    preflight_p.add_argument(
        "--ollama-url",
        default=ollama_url_from_env(),
        help="Ollama base URL",
    )
    preflight_p.add_argument(
        "--model",
        default=DEFAULT_OLLAMA_MODEL,
        help=f"Ollama model (default: {DEFAULT_OLLAMA_MODEL})",
    )
    src_pre = preflight_p.add_mutually_exclusive_group(required=False)
    src_pre.add_argument("--input-dir", help="Path to an exported image folder")
    src_pre.add_argument("--photos-library", help="Path to an Apple Photos library package")


def _add_format_arg(parser: argparse.ArgumentParser) -> None:
    """Add ``--format {table,json}``; JSON goes to stdout and nothing else does."""
    parser.add_argument(
        "--format",
        choices=["table", "json"],
        default="table",
        help="Output format (default: table)",
    )


def _add_cleanup_subcommands(subparsers: Any) -> None:
    cleanup_p = _sub(subparsers, "cleanup")
    cleanup_p.add_argument("--db", help=_DEFAULT_DB_HELP)
    cleanup_p.add_argument(
        "--include-review",
        action="store_true",
        help="Also show photos flagged as 'review' (default: delete only)",
    )
    _add_format_arg(cleanup_p)

    drift_p = _sub(subparsers, "cleanup-drift")
    drift_p.add_argument("--db", help=_DEFAULT_DB_HELP)
    drift_mode = drift_p.add_mutually_exclusive_group()
    drift_mode.add_argument(
        "--dry-run",
        action="store_true",
        default=False,
        help="List dead rows and exit (default behaviour).",
    )
    drift_mode.add_argument(
        "--prune",
        action="store_true",
        default=False,
        help=(
            "Delete rows whose file is gone from a folder that is still in use. A file "
            "missing from a Photos library counts only when that library is open in "
            "Photos, Photos does not know the photo, and Photos knows every photo of "
            "that library that is in the database and on the disk."
        ),
    )
    drift_p.add_argument(
        "--prune-photos-missing",
        action="store_true",
        default=False,
        help=(
            "Also delete rows whose file is still on disk but not indexed by "
            "Apple Photos (implies --prune). Riskier: a degraded or partial "
            "Photos probe can flag live photos, so verify the dry-run first."
        ),
    )
    drift_p.add_argument(
        "--prune-unreachable",
        action="store_true",
        default=False,
        help=(
            "Also delete rows whose folder is missing, empty or unreadable, and "
            "rows missing from a Photos library that Photos could not confirm "
            "(implies --prune). A drive that is not connected and a photo that is "
            "only in iCloud look the same, so use it only when the photos are "
            "really gone."
        ),
    )


def _add_review_subcommand(subparsers: Any) -> None:
    review_p = _sub(subparsers, "review")
    review_p.add_argument("--db", help=_DEFAULT_DB_HELP)
    review_p.add_argument(
        "--host",
        default="127.0.0.1",
        help=(
            "Bind host (default: 127.0.0.1). "
            "WARNING: 0.0.0.0 exposes the server with no authentication."
        ),
    )
    review_p.add_argument("--port", type=int, default=8765, help="Bind port (default: 8765)")
    review_p.add_argument(
        "--no-browser", action="store_true", help="Do not open the browser automatically"
    )


def _add_faces_subcommand(subparsers: Any) -> None:
    faces_p = _sub(subparsers, "faces")
    faces_sub = faces_p.add_subparsers(dest="faces_action")

    faces_scan = faces_sub.add_parser("scan", help="Detect faces and compute embeddings")
    faces_scan_src = faces_scan.add_mutually_exclusive_group(required=True)
    faces_scan_src.add_argument("--input-dir", help="Path to an exported image folder")
    faces_scan_src.add_argument("--photos-library", help="Path to an Apple Photos library package")
    faces_scan.add_argument("--db", help=_DEFAULT_DB_HELP)
    faces_scan.add_argument(
        "--quality",
        choices=["fast", "balanced", "accurate"],
        default="balanced",
        help="Detection quality preset (default: balanced). 'fast' matches the "
        "old behaviour (hog, no upsample/jitter); 'accurate' uses the cnn model "
        "(much slower on CPU). The individual flags below override the preset.",
    )
    faces_scan.add_argument(
        "--max-dim",
        type=int,
        default=None,
        help="Override the preset's max image dimension for detection",
    )
    faces_scan.add_argument(
        "--detection-model",
        choices=["hog", "cnn"],
        default=None,
        help="Override the preset's model: hog (fast, CPU) or cnn (accurate, GPU)",
    )
    faces_scan.add_argument(
        "--upsample",
        type=int,
        default=None,
        help="Override upsample passes; higher finds smaller faces but is slower",
    )
    faces_scan.add_argument(
        "--num-jitters",
        type=int,
        default=None,
        help="Override encoding jitters; higher improves matching but is slower",
    )
    faces_scan.add_argument(
        "--min-face-size",
        type=int,
        default=0,
        help="Drop faces smaller than N px (shorter side) (default: 0 = keep all)",
    )
    faces_scan.add_argument(
        "--extensions", default="jpg,jpeg,heic,png", help="Comma-separated extensions"
    )
    faces_scan.add_argument("--limit", type=_non_negative_int, help="Max images to scan")
    faces_scan.add_argument(
        "--jobs",
        "-j",
        type=_non_negative_int,
        default=1,
        help="Worker processes for detection+embedding (default 1 = serial). "
        "Use e.g. -j 8 to detect across CPU cores — the big speedup for large "
        "libraries. 0 = auto (one per core).",
    )
    add_web_flags(faces_scan)

    faces_cluster = faces_sub.add_parser("cluster", help="Cluster faces into person groups")
    faces_cluster.add_argument("--db", help=_DEFAULT_DB_HELP)
    faces_cluster.add_argument(
        "--eps", type=_positive_float, default=0.5, help="DBSCAN eps radius (default: 0.5)"
    )
    faces_cluster.add_argument(
        "--min-samples",
        type=_positive_int,
        default=2,
        help="Minimum faces to form a cluster (default: 2)",
    )

    faces_review = faces_sub.add_parser("review", help="List detected persons and face counts")
    faces_review.add_argument("--db", help=_DEFAULT_DB_HELP)
    _add_format_arg(faces_review)
    faces_review.add_argument(
        "--limit",
        type=_positive_int,
        metavar="N",
        help="Show at most N persons (default: all)",
    )
    faces_review.add_argument(
        "--offset",
        type=_non_negative_int,
        metavar="N",
        help="Skip the first N persons, in the order they are listed",
    )

    faces_apply = faces_sub.add_parser(
        "apply",
        help="Write person keywords to image metadata",
        description="Write person keywords to image metadata. Exits 1 when a write failed. "
        "A photo that may be only in iCloud is skipped, which is no failure. A Photos library "
        "that is not there, as when its drive is not connected, is one.",
    )
    faces_apply.add_argument("--db", help=_DEFAULT_DB_HELP)
    faces_apply.add_argument(
        "--hierarchical-keywords",
        action="store_true",
        help=_HIERARCHICAL_KEYWORDS_HELP,
    )
    faces_apply.add_argument(
        "--write-exif",
        action="store_true",
        help="Write person keywords to image EXIF via exiftool",
    )
    faces_apply.add_argument(
        "--sidecar-only",
        action="store_true",
        help="Write to XMP sidecar instead of modifying the original file",
    )
    faces_apply.add_argument(
        "--dry-run",
        action="store_true",
        help="Preview keyword changes without writing",
    )

    faces_import = faces_sub.add_parser(
        "import-photos", help="Import named persons from Apple Photos library"
    )
    faces_import.add_argument("--db", help=_DEFAULT_DB_HELP)
    faces_import.add_argument(
        "--library",
        help="Path to a .photoslibrary for the osxphotos reader "
        "(default: auto-detect the system library).",
    )

    faces_match = faces_sub.add_parser(
        "match-references",
        help="Name auto clusters from a folder of labeled reference faces",
    )
    faces_match.add_argument(
        "reference_dir",
        help="Folder of labeled face images: 'Name.jpg' or 'Name/<images>'.",
    )
    faces_match.add_argument("--db", help=_DEFAULT_DB_HELP)
    faces_match.add_argument(
        "--threshold",
        type=float,
        default=0.5,
        help="Max embedding distance for a match (default: 0.5; lower = stricter).",
    )
    faces_match.add_argument(
        "--apply",
        action="store_true",
        default=False,
        help="Write the names (without it, only a preview of proposed matches is shown).",
    )

    faces_capture = faces_sub.add_parser(
        "capture-names",
        help="Name auto clusters from a screenshot of Apple Photos' People view (Vision OCR)",
    )
    faces_capture_src = faces_capture.add_mutually_exclusive_group(required=True)
    faces_capture_src.add_argument(
        "--screenshot",
        help="Path to an existing screenshot of the People grid (faces + name captions).",
    )
    faces_capture_src.add_argument(
        "--live",
        action="store_true",
        default=False,
        help="Capture the Apple Photos window now (macOS; open the People album first).",
    )
    faces_capture.add_argument(
        "--save-screenshot",
        help="With --live, also keep the captured screenshot at this path.",
    )
    faces_capture.add_argument(
        "--languages",
        help="Comma-separated Vision OCR language hints, e.g. 'ru-RU,en-US' (improves "
        "non-Latin names).",
    )
    faces_capture.add_argument("--db", help=_DEFAULT_DB_HELP)
    faces_capture.add_argument(
        "--threshold",
        type=float,
        default=0.5,
        help="Max embedding distance for a match (default: 0.5; lower = stricter).",
    )
    faces_capture.add_argument(
        "--apply",
        action="store_true",
        default=False,
        help="Write the names (without it, only a preview of proposed matches is shown).",
    )

    faces_ui = faces_sub.add_parser("ui", help="Start face management web UI")
    faces_ui.add_argument("--db", help=_DEFAULT_DB_HELP)
    faces_ui.add_argument(
        "--host",
        default="127.0.0.1",
        help=(
            "Bind address (default: 127.0.0.1). "
            "WARNING: 0.0.0.0 exposes the server with no authentication."
        ),
    )
    faces_ui.add_argument("--port", type=int, default=8766, help="Port (default: 8766)")
    faces_ui.add_argument(
        "--no-browser",
        action="store_true",
        help="Do not automatically open the browser",
    )

    _RESET_YES_HELP = (
        "Perform the reset (without it, only a preview of what would be removed is shown)"
    )

    faces_reset = faces_sub.add_parser(
        "reset", help="Delete ALL faces, persons (incl. trusted), and the scan cache"
    )
    faces_reset.add_argument("--db", help=_DEFAULT_DB_HELP)
    faces_reset.add_argument("--yes", action="store_true", help=_RESET_YES_HELP)

    faces_reset_unt = faces_sub.add_parser(
        "reset-untrusted",
        help="Delete non-trusted faces and clusters; keep trusted/named people",
    )
    faces_reset_unt.add_argument("--db", help=_DEFAULT_DB_HELP)
    faces_reset_unt.add_argument("--yes", action="store_true", help=_RESET_YES_HELP)

    faces_recluster = faces_sub.add_parser(
        "recluster",
        help="Clear auto-clusters and re-cluster from scratch (keeps trusted people)",
    )
    faces_recluster.add_argument("--db", help=_DEFAULT_DB_HELP)
    faces_recluster.add_argument(
        "--eps", type=_positive_float, default=0.5, help="DBSCAN eps radius (default: 0.5)"
    )
    faces_recluster.add_argument(
        "--min-samples",
        type=_positive_int,
        default=2,
        help="Minimum faces to form a cluster (default: 2)",
    )
    faces_recluster.add_argument("--yes", action="store_true", help=_RESET_YES_HELP)


def _arg_type(parser: Any) -> Any:
    """Adapt a ``filters`` parse function into an argparse ``type=`` callable.

    argparse swallows the message of a plain :class:`ValueError` ("invalid
    <fn> value"), so the wrapper re-raises it as
    :class:`argparse.ArgumentTypeError`, which argparse prints verbatim.
    """

    def convert(value: str) -> Any:
        try:
            return parser(value)
        except ValueError as exc:
            raise argparse.ArgumentTypeError(str(exc)) from exc

    convert.__name__ = getattr(parser, "__name__", "convert")
    return convert


def _int_at_least(minimum: int, what: str) -> Any:
    def convert(value: str) -> int:
        try:
            number = int(value)
        except ValueError:
            raise argparse.ArgumentTypeError(f"expected {what}, got {value!r}") from None
        if number < minimum:
            raise argparse.ArgumentTypeError(f"expected {what}, got {value!r}")
        return number

    return convert


#: argparse ``type=`` for counts that must be 1 or more (``--timeout``, ``--top``, and
#: ``--limit`` on ``query`` / ``index``, where 0 would silently produce nothing).
_positive_int = _int_at_least(1, "a whole number of 1 or more")
#: argparse ``type=`` for counts where 0 has a meaning: ``-j 0`` is auto, and ``--limit 0``
#: on run / watch / judge / faces scan / events list / immich-sync means no limit.
_non_negative_int = _int_at_least(0, "a whole number of 0 or more")


def _non_negative_float(value: str) -> float:
    """Validate a number of 0 or more; NaN is refused."""
    try:
        number = float(value)
    except ValueError:
        number = math.nan
    if not number >= 0:
        raise argparse.ArgumentTypeError(f"expected a number of 0 or more, got {value!r}")
    return number


def _positive_float(value: str) -> float:
    """Validate a finite floating-point number strictly greater than 0."""
    try:
        number = float(value)
    except ValueError:
        raise argparse.ArgumentTypeError(
            f"expected a positive finite number, got {value!r}"
        ) from None
    if not math.isfinite(number) or number <= 0:
        raise argparse.ArgumentTypeError(f"expected a positive finite number, got {value!r}")
    return number


def _date_arg(value: str) -> str:
    """Validate a ``YYYY-MM-DD`` flag at parse time and keep the original string.

    The run loop parses the string again with :func:`filters.parse_date`, so
    the namespace keeps the value exactly as typed.
    """
    from pyimgtag.filters import parse_date

    try:
        parse_date(value)
    except ValueError:
        raise argparse.ArgumentTypeError(f"expected YYYY-MM-DD, got {value!r}") from None
    return value


def _add_query_subcommand(subparsers: Any) -> None:
    from pyimgtag.filters import parse_bbox, parse_month, parse_year

    query_p = _sub(subparsers, "query")
    query_p.add_argument("--db", help=_DEFAULT_DB_HELP)
    query_p.add_argument("--tag", help="Filter by tag (case-insensitive substring match)")
    query_text_grp = query_p.add_mutually_exclusive_group()
    query_text_grp.add_argument(
        "--has-text", action="store_true", default=False, help="Only images with detected text"
    )
    query_text_grp.add_argument(
        "--no-text", action="store_true", default=False, help="Only images without detected text"
    )
    query_p.add_argument(
        "--cleanup", metavar="CLASS", help="Filter by cleanup_class (e.g. delete, review)"
    )
    query_p.add_argument("--scene-category", help="Filter by scene_category (exact match)")
    query_p.add_argument(
        "--city",
        help=(
            "Filter by nearest_city: substring, ignoring case and accents; "
            "common English names (Munich, Vienna) find the native one"
        ),
    )
    query_p.add_argument(
        "--country",
        help=(
            "Filter by nearest_country: substring, ignoring case and accents; "
            "an English name or two-letter code (Switzerland, CH) finds the native one"
        ),
    )
    query_p.add_argument("--status", choices=["ok", "error"], help="Filter by processing status")
    query_p.add_argument(
        "--bbox",
        metavar="LAT1,LON1,LAT2,LON2",
        type=_arg_type(parse_bbox),
        help=(
            "Only photos whose EXIF coordinates fall inside this box (inclusive). "
            "Pass lon1 > lon2 for a box crossing the antimeridian. A negative first "
            "value works as --bbox -20,170,-10,-170 or --bbox=-20,170,-10,-170. "
            "Requires coordinates in the DB — see 'run --resume-from-db'."
        ),
    )
    query_date_grp = query_p.add_mutually_exclusive_group()
    query_date_grp.add_argument(
        "--year", metavar="YYYY", type=_arg_type(parse_year), help="Only photos taken in this year"
    )
    query_date_grp.add_argument(
        "--month",
        metavar="YYYY-MM",
        type=_arg_type(parse_month),
        help="Only photos taken in this month",
    )
    query_p.add_argument(
        "--format",
        choices=["table", "json", "paths"],
        default="table",
        help="Output format (default: table)",
    )
    # 1 or more: query builds LIMIT N, so 0 would silently return nothing.
    query_p.add_argument("--limit", type=_positive_int, help="Max results to return")
    query_p.add_argument(
        "--offset",
        type=_non_negative_int,
        default=0,
        metavar="N",
        help="Skip the first N results, e.g. with --limit to read the next page",
    )
    query_p.add_argument(
        "--type",
        dest="media_type",
        choices=["image", "video"],
        help="Only stills, or only video clips",
    )
    query_p.add_argument(
        "--event",
        type=int,
        metavar="ID",
        help="Only photos in this event (see 'pyimgtag events list')",
    )
    query_p.add_argument(
        "--include-children",
        action="store_true",
        help=(
            "Hierarchy roll-up: match --tag and every descendant tag from the "
            "vocabulary (exact tag match instead of substring). Requires --vocabulary "
            "or PYIMGTAG_VOCABULARY."
        ),
    )
    query_p.add_argument(
        "--vocabulary",
        default=None,
        help="Vocabulary file used by --include-children (env: PYIMGTAG_VOCABULARY)",
    )


def _add_index_subcommand(subparsers: Any) -> None:
    index_p = _sub(subparsers, "index")
    index_src = index_p.add_mutually_exclusive_group(required=True)
    index_src.add_argument("--input-dir", metavar="DIR", help="Directory of images to embed")
    index_src.add_argument(
        "--photos-library", metavar="LIBRARY", help="Path to Photos library (.photoslibrary)"
    )
    index_p.add_argument("--db", help=_DEFAULT_DB_HELP)
    index_p.add_argument(
        "--extensions",
        default=DEFAULT_EXTENSIONS_ARG,
        help=f"Comma-separated file extensions (default: {DEFAULT_EXTENSIONS_ARG})",
    )
    index_p.add_argument(
        "--rebuild",
        action="store_true",
        help="Re-embed every image, discarding the existing index",
    )
    # 1 or more: the indexer stops once N are embedded, so 0 would embed nothing.
    index_p.add_argument(
        "--limit", type=_positive_int, metavar="N", help="Embed at most N new images"
    )
    index_p.add_argument(
        "--model-dir",
        metavar="DIR",
        help="Directory holding the ONNX model files (env: PYIMGTAG_SEARCH_MODEL_DIR)",
    )
    index_p.add_argument(
        "-v", "--verbose", action="store_true", help="Print each file as it is embedded"
    )


def _add_search_subcommand(subparsers: Any) -> None:
    from pyimgtag.filters import parse_month, parse_year

    search_p = _sub(subparsers, "search")
    search_p.add_argument(
        "query",
        nargs="?",
        help="Free-text description of the photo you want (omit when using --similar-to)",
    )
    search_p.add_argument(
        "--similar-to",
        metavar="IMAGE",
        help=(
            "Find photos like this one instead of like a description. An already "
            "indexed photo is answered from its stored vector without loading the "
            "model; any other image file is embedded on the fly"
        ),
    )
    search_p.add_argument("--db", help=_DEFAULT_DB_HELP)
    search_p.add_argument(
        "--top", type=_positive_int, default=20, metavar="N", help="Number of results (default: 20)"
    )
    search_p.add_argument(
        "--min-similarity",
        type=float,
        metavar="SCORE",
        help="Drop results whose cosine score is below this (0-1)",
    )
    search_p.add_argument(
        "--format",
        choices=["table", "json", "paths"],
        default="table",
        help="Output format (default: table)",
    )
    search_p.add_argument(
        "--model-dir",
        metavar="DIR",
        help="Directory holding the ONNX model files (env: PYIMGTAG_SEARCH_MODEL_DIR)",
    )
    # Structured filters: these choose the candidates, similarity orders them.
    search_p.add_argument("--tag", help="Only photos carrying this tag (substring match)")
    search_p.add_argument("--scene-category", help="Only photos in this scene category")
    search_p.add_argument("--cleanup", metavar="CLASS", help="Only photos with this cleanup_class")
    search_p.add_argument("--city", help="Only photos near this city")
    search_p.add_argument("--country", help="Only photos in this country")
    search_p.add_argument("--person", help="Only photos containing this named person")
    search_p.add_argument(
        "--min-score", type=int, metavar="N", help="Only photos with a judge score >= N"
    )
    search_date_grp = search_p.add_mutually_exclusive_group()
    search_date_grp.add_argument(
        "--year", metavar="YYYY", type=_arg_type(parse_year), help="Only photos taken in this year"
    )
    search_date_grp.add_argument(
        "--month",
        metavar="YYYY-MM",
        type=_arg_type(parse_month),
        help="Only photos taken in this month",
    )


def _add_events_subcommand(subparsers: Any) -> None:
    from pyimgtag.events import DEFAULT_DISTANCE_KM, DEFAULT_GAP_HOURS

    events_p = _sub(subparsers, "events")
    events_sub = events_p.add_subparsers(dest="events_action")

    detect = events_sub.add_parser("detect", help="Cluster photos into events and trips")
    detect.add_argument("--db", help=_DEFAULT_DB_HELP)
    detect.add_argument(
        "--gap-hours",
        type=_non_negative_float,
        default=DEFAULT_GAP_HOURS,
        metavar="H",
        help=f"A gap longer than this ends an event (default: {DEFAULT_GAP_HOURS})",
    )
    detect.add_argument(
        "--distance-km",
        type=_non_negative_float,
        default=DEFAULT_DISTANCE_KM,
        metavar="KM",
        help=f"A jump further than this ends an event (default: {DEFAULT_DISTANCE_KM})",
    )
    detect.add_argument(
        "--refresh-dates",
        action="store_true",
        help=(
            "First re-read every photo's capture date from its file (no model, no "
            "geocoding), so rows dated by file copy time become undated"
        ),
    )

    listing = events_sub.add_parser("list", help="List detected events")
    listing.add_argument("--db", help=_DEFAULT_DB_HELP)
    listing.add_argument("--limit", type=_non_negative_int, help="Show at most N events")
    listing.add_argument(
        "--unassigned",
        action="store_true",
        help="List photos with no capture date instead (they belong to no event)",
    )
    listing.add_argument(
        "--format", choices=["table", "json"], default="table", help="Output format"
    )

    show = events_sub.add_parser("show", help="Show one event and its photos")
    show.add_argument("event_id", type=int, help="Event id from 'events list'")
    show.add_argument("--db", help=_DEFAULT_DB_HELP)
    show.add_argument("--format", choices=["table", "json"], default="table", help="Output format")

    name = events_sub.add_parser("name", help="Name events with a local text model")
    name.add_argument("--db", help=_DEFAULT_DB_HELP)
    name.add_argument("--backend", help="Text backend (default: ollama, or PYIMGTAG_BACKEND)")
    name.add_argument("--model", help="Model name for the backend")
    name.add_argument("--ollama-url", help="Ollama base URL")
    name.add_argument("--api-key", help="API key for a cloud backend")
    name.add_argument(
        "--fallback-only",
        action="store_true",
        help="Do not call any model; keep the deterministic generated names",
    )
    name.add_argument("-v", "--verbose", action="store_true", help="Print each name as it is set")

    rename = events_sub.add_parser("rename", help="Give one event a name by hand")
    rename.add_argument("event_id", type=int, help="Event id from 'events list'")
    rename.add_argument("name", help="The new name")
    rename.add_argument("--db", help=_DEFAULT_DB_HELP)

    apply_p = events_sub.add_parser(
        "apply",
        help="Materialize events as albums",
        description="Materialize events as albums, folders or keywords. Exits 1 when an album, "
        "a link, a copy or a keyword write failed. A photo that may be only in iCloud is "
        "skipped, which is no failure. With --copy, a Photos library that is not there, as "
        "when its drive is not connected, is one.",
    )
    apply_p.add_argument("--db", help=_DEFAULT_DB_HELP)
    apply_target = apply_p.add_mutually_exclusive_group()
    apply_target.add_argument(
        "--export-dir", metavar="DIR", help="Create a folder per event under DIR"
    )
    apply_target.add_argument(
        "--photos-albums",
        action="store_true",
        help="Create Apple Photos albums and add the photos (macOS; adds membership only)",
    )
    apply_target.add_argument(
        "--write-keywords",
        action="store_true",
        help="Write an Event/<name> keyword into each file's metadata",
    )
    apply_p.add_argument(
        "--hierarchical-keywords",
        action="store_true",
        help=_HIERARCHICAL_KEYWORDS_HELP,
    )
    apply_p.add_argument(
        "--copy",
        action="store_true",
        help="With --export-dir, copy the files instead of symlinking them",
    )
    apply_p.add_argument(
        "--dry-run", action="store_true", help="Report what would happen and change nothing"
    )


def _add_export_subcommand(subparsers: Any) -> None:
    export_p = _sub(subparsers, "export")
    export_p.add_argument("--db", help=_DEFAULT_DB_HELP)
    export_p.add_argument(
        "--format",
        choices=["csv", "json", "digikam"],
        default="csv",
        help="Output format (default: csv)",
    )
    export_p.add_argument(
        "-o", "--output", required=True, metavar="FILE", help="Where to write the export"
    )


def _add_immich_sync_subcommand(subparsers: Any) -> None:
    immich_p = _sub(subparsers, "immich-sync")
    immich_p.add_argument("--db", help=_DEFAULT_DB_HELP)
    immich_p.add_argument("--url", required=True, metavar="URL", help="Immich server base URL")
    immich_p.add_argument(
        "--api-key",
        metavar="KEY",
        help=(
            "API key. Prefer IMMICH_API_KEY in the environment: an argument is "
            "visible in `ps aux` to every other user on the machine"
        ),
    )
    # --dry-run is already the default; it exists so a script can say what it
    # means, and so that passing both is an argparse error rather than a
    # silent write.
    immich_mode = immich_p.add_mutually_exclusive_group()
    immich_mode.add_argument(
        "--apply",
        action="store_true",
        help="Actually write to immich. Without it this is a dry run",
    )
    immich_mode.add_argument(
        "--dry-run",
        action="store_true",
        help="Print the plan and write nothing (the default)",
    )
    immich_p.add_argument(
        "--favorite-min-score",
        type=int,
        metavar="N",
        help="Mark photos with a judge score of at least N as immich favourites",
    )
    immich_p.add_argument(
        "--tag-prefix",
        default="",
        metavar="PREFIX",
        help="Prefix every pushed tag, e.g. 'pyimgtag/' to keep them separable",
    )
    immich_p.add_argument(
        "--limit", type=_non_negative_int, metavar="N", help="Sync at most N photos"
    )


def _add_judge_subcommand(subparsers: Any) -> None:
    judge_p = _sub(subparsers, "judge")
    judge_src = judge_p.add_mutually_exclusive_group(required=False)
    judge_src.add_argument("--input-dir", metavar="DIR", help="Directory of images to judge")
    judge_src.add_argument(
        "--photos-library", metavar="LIBRARY", help="Path to Photos library (.photoslibrary)"
    )
    judge_p.add_argument(
        "--extensions",
        default=DEFAULT_EXTENSIONS_ARG,
        help=f"Comma-separated file extensions (default: {DEFAULT_EXTENSIONS_ARG})",
    )
    judge_p.add_argument(
        "--limit", type=_non_negative_int, metavar="N", help="Process at most N images"
    )
    judge_p.add_argument(
        "--include-video",
        action="store_true",
        help=(
            "Also score video clips. The middle frame stands for the clip (a v1 "
            "heuristic); needs ffmpeg on PATH"
        ),
    )
    judge_p.add_argument(
        "--video-extensions",
        default=None,
        metavar="EXTS",
        help="Comma-separated video extensions (default: mp4,mov,m4v)",
    )
    judge_p.add_argument(
        "--min-score",
        type=float,
        metavar="SCORE",
        help="Only show images with weighted score >= SCORE",
    )
    judge_p.add_argument(
        "--sort-by",
        choices=("score", "name"),
        default="score",
        help="Final sort order (default: score)",
    )
    judge_p.add_argument("--output-json", metavar="FILE", help="Write results to JSON file")
    judge_p.add_argument(
        "-v",
        "--verbose",
        action="store_true",
        help="Show the score and the model's reason per image",
    )
    judge_p.add_argument("--no-recursive", action="store_true", help="Do not scan subdirectories")
    judge_p.add_argument(
        "--write-back",
        action="store_true",
        help="Write score keyword back to Apple Photos (macOS + --photos-library only)",
    )
    judge_p.add_argument(
        "--write-back-mode",
        choices=("overwrite", "append"),
        default="overwrite",
        help=(
            "Write-back strategy: overwrite replaces all keywords; "
            "append merges score keyword with existing ones (default: overwrite)"
        ),
    )
    judge_p.add_argument("--db", help=_DEFAULT_DB_HELP)
    judge_p.add_argument(
        "--backend",
        choices=("ollama", "anthropic", "openai", "gemini"),
        default=os.environ.get("PYIMGTAG_BACKEND") or "ollama",
        help=(
            "Vision-model backend. 'ollama' (default) calls a local or remote "
            "Ollama server; the others call hosted APIs and need an API key."
        ),
    )
    judge_p.add_argument(
        "--model",
        default=None,
        help=(
            f"Model name. Backend-specific defaults: ollama={DEFAULT_OLLAMA_MODEL}, "
            "anthropic=claude-sonnet-4-6, openai=gpt-4o-mini, gemini=gemini-1.5-flash."
        ),
    )
    judge_p.add_argument(
        "--ollama-url",
        default=ollama_url_from_env(),
        metavar="URL",
        help="Ollama API base URL (used when --backend=ollama; supports remote Ollama)",
    )
    judge_p.add_argument(
        "--api-base",
        default=None,
        help="Override the cloud-API base URL (anthropic / openai / gemini)",
    )
    judge_p.add_argument(
        "--api-key",
        default=None,
        help=(
            "Cloud-API key (prefer env var — this value is visible in process "
            "listings on shared machines). Env vars: ANTHROPIC_API_KEY, "
            "OPENAI_API_KEY, GEMINI_API_KEY / GOOGLE_API_KEY."
        ),
    )
    judge_p.add_argument(
        "--max-dim",
        type=int,
        default=1280,
        metavar="PX",
        help="Max image dimension before resize",
    )
    judge_p.add_argument(
        "--timeout",
        type=_positive_int,
        default=120,
        metavar="SEC",
        help="Model request timeout in seconds",
    )
    judge_p.add_argument(
        "--skip-judged",
        action="store_true",
        help=(
            "Skip images that already have a row in the judge_scores DB. "
            "Lets repeat runs over the same source pick up where the last "
            "one left off instead of rescoring from scratch."
        ),
    )
    _add_concurrency_flags(judge_p)
    add_web_flags(judge_p)


def _add_mcp_subcommand(subparsers: Any) -> None:
    mcp_p = _sub(subparsers, "mcp")
    mcp_p.add_argument("--db", help=_DEFAULT_DB_HELP)
    mcp_p.add_argument(
        "--enable-writes",
        action="store_true",
        help=(
            "Register the write tools (set_tags, set_cleanup_class, rename_person, "
            "export_photos). Same effect as PYIMGTAG_MCP_ENABLE_WRITES=1"
        ),
    )
    mcp_p.add_argument(
        "--export-root",
        help="Directory export_photos may copy into; without it exports are refused",
    )
    mcp_p.add_argument(
        "--model-dir",
        help=(
            "Folder holding the CLIP model files for search_photos (default: "
            "$PYIMGTAG_SEARCH_MODEL_DIR, else ~/.cache/pyimgtag/search_models); use the "
            "same --model-dir you gave 'pyimgtag index'"
        ),
    )


def _add_prompt_subcommand(subparsers: Any) -> None:
    prompt_p = _sub(subparsers, "prompt")
    prompt_sub = prompt_p.add_subparsers(dest="prompt_action")
    show_p = prompt_sub.add_parser("show", help="Print the default tagging prompt template")
    show_p.add_argument(
        "--rendered",
        action="store_true",
        help="Print the fully expanded default prompt instead of the template",
    )


def _add_insights_subcommand(subparsers: Any) -> None:
    from pyimgtag.insights_report import DEFAULT_MAX_THUMBS

    insights_p = _sub(subparsers, "insights")
    insights_p.add_argument("--db", help=_DEFAULT_DB_HELP)
    insights_p.add_argument(
        "--format",
        choices=["terminal", "json", "html"],
        default="terminal",
        help="Output format (default: terminal; inferred from --output extension)",
    )
    insights_p.add_argument(
        "--output",
        "-o",
        help="Write the report to this file instead of stdout (.html/.json pick the format)",
    )
    insights_p.add_argument(
        "--top",
        type=_positive_int,
        default=10,
        help="Length of every top-N list: tags, places, people, photos (default: 10)",
    )
    insights_p.add_argument(
        "--max-thumbnails",
        type=int,
        default=DEFAULT_MAX_THUMBS,
        help=f"Cap on thumbnails inlined into the HTML report (default: {DEFAULT_MAX_THUMBS})",
    )
    insights_p.add_argument(
        "--no-thumbnails",
        action="store_true",
        help="Skip thumbnails in the HTML report (no image files are read at all)",
    )


def _add_tags_subcommand(subparsers: Any) -> None:
    tags_p = _sub(subparsers, "tags")
    tags_sub = tags_p.add_subparsers(dest="tags_action")

    tags_list_p = tags_sub.add_parser("list", help="List all tags with image counts")
    tags_list_p.add_argument("--db", help=_DEFAULT_DB_HELP)
    _add_format_arg(tags_list_p)

    tags_rename_p = tags_sub.add_parser("rename", help="Rename a tag across all images")
    tags_rename_p.add_argument("old_tag", help="Tag to rename")
    tags_rename_p.add_argument("new_tag", help="Replacement tag")
    tags_rename_p.add_argument("--dry-run", action="store_true", help="Preview without writing")
    tags_rename_p.add_argument("--db", help=_DEFAULT_DB_HELP)

    tags_delete_p = tags_sub.add_parser("delete", help="Delete a tag from all images")
    tags_delete_p.add_argument("tag", help="Tag to delete")
    tags_delete_p.add_argument("--dry-run", action="store_true", help="Preview without writing")
    tags_delete_p.add_argument("--db", help=_DEFAULT_DB_HELP)

    tags_merge_p = tags_sub.add_parser(
        "merge", help="Merge source tag into target tag across all images"
    )
    tags_merge_p.add_argument("source_tag", help="Tag to replace")
    tags_merge_p.add_argument("target_tag", help="Tag to add (source is removed)")
    tags_merge_p.add_argument("--dry-run", action="store_true", help="Preview without writing")
    tags_merge_p.add_argument("--db", help=_DEFAULT_DB_HELP)


def _add_dedup_subcommand(subparsers: Any) -> None:
    from pyimgtag.dedup_groups import CRITERIA, DEFAULT_THRESHOLD

    prefer_help = (
        "Comma-separated ranking criteria, highest priority first "
        f"(choose from: {', '.join(CRITERIA)}). Unlisted criteria keep their "
        "default relative order."
    )

    dedup_p = _sub(subparsers, "dedup")
    dedup_sub = dedup_p.add_subparsers(dest="dedup_action")

    scan_p = dedup_sub.add_parser("scan", help="Hash the library and (re)build duplicate groups")
    scan_p.add_argument("--db", help=_DEFAULT_DB_HELP)
    scan_p.add_argument(
        "--threshold",
        type=int,
        default=DEFAULT_THRESHOLD,
        metavar="N",
        help=f"Hamming distance for a match (default: {DEFAULT_THRESHOLD}; 6-10 finds bursts)",
    )
    scan_p.add_argument(
        "--rehash",
        action="store_true",
        help="Recompute hashes for every known photo, not just the ones missing one",
    )

    list_p = dedup_sub.add_parser("list", help="List duplicate groups with the best pick")
    list_p.add_argument("--db", help=_DEFAULT_DB_HELP)
    list_p.add_argument(
        "--include-resolved",
        action="store_true",
        help="Also list groups that were already resolved",
    )
    list_p.add_argument(
        "--format",
        choices=["table", "json"],
        default="table",
        help="Output format (default: table)",
    )
    list_p.add_argument("--prefer", default=None, metavar="CRITERIA", help=prefer_help)

    resolve_p = dedup_sub.add_parser(
        "resolve", help="Act on duplicate groups (report-only default)"
    )
    resolve_p.add_argument("--db", help=_DEFAULT_DB_HELP)
    resolve_action = resolve_p.add_mutually_exclusive_group()
    resolve_action.add_argument(
        "--move-to",
        metavar="DIR",
        help="Relocate losing copies under DIR, preserving path structure (reversible)",
    )
    resolve_action.add_argument(
        "--delete",
        action="store_true",
        help="Send losing copies to the OS trash (requires --yes and the [dedup] extra)",
    )
    resolve_p.add_argument(
        "--yes",
        action="store_true",
        help="Confirm --delete. Without it, --delete refuses to run.",
    )
    resolve_p.add_argument(
        "--dry-run",
        action="store_true",
        help="Print the plan and touch nothing (implied when no action flag is given)",
    )
    resolve_p.add_argument("--group", type=int, metavar="ID", help="Only resolve this group id")
    resolve_p.add_argument(
        "--write-back",
        action="store_true",
        help=(
            "For Apple Photos originals, add the 'pyimgtag:duplicate' keyword via "
            "AppleScript (macOS only). Without it the tag action is only recorded."
        ),
    )
    resolve_p.add_argument("--prefer", default=None, metavar="CRITERIA", help=prefer_help)

    undo_p = dedup_sub.add_parser("undo", help="Move quarantined copies back and un-resolve")
    undo_p.add_argument("--db", help=_DEFAULT_DB_HELP)
    undo_p.add_argument("--group", type=int, metavar="ID", help="Only undo this group id")
    undo_p.add_argument(
        "--forget-missing",
        action="store_true",
        help=(
            "With --group: forget copies whose quarantine folder you are sure was deleted "
            "(not just unmounted or mounted under another name), so the group can be "
            "planned again. Only applies while the library itself is reachable"
        ),
    )


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="pyimgtag",
        description="Tag images using a local Ollama Gemma vision model "
        "with EXIF GPS reverse geocoding.",
    )
    p.add_argument("--version", action="version", version=f"%(prog)s {__version__}")

    subparsers = p.add_subparsers(dest="subcommand")

    _add_run_subcommand(subparsers)
    _add_watch_subcommand(subparsers)
    _add_status_reprocess_preflight_subcommands(subparsers)
    _add_cleanup_subcommands(subparsers)
    _add_review_subcommand(subparsers)
    _add_faces_subcommand(subparsers)
    _add_query_subcommand(subparsers)
    _add_index_subcommand(subparsers)
    _add_search_subcommand(subparsers)
    _add_events_subcommand(subparsers)
    _add_export_subcommand(subparsers)
    _add_immich_sync_subcommand(subparsers)
    _add_judge_subcommand(subparsers)
    _add_tags_subcommand(subparsers)
    _add_dedup_subcommand(subparsers)
    _add_insights_subcommand(subparsers)
    _add_mcp_subcommand(subparsers)
    _add_prompt_subcommand(subparsers)

    return p


def _check_for_update() -> None:
    """Print a one-line banner if a newer pyimgtag is on PyPI.

    Best-effort and short-circuited by the ``PYIMGTAG_NO_UPDATE_CHECK``
    env var so CI / scripted invocations don't pay an HTTP round-trip.
    Failure modes (no network, PyPI down, malformed response) silently
    drop the banner — the check must never block a real run.
    """
    if os.environ.get("PYIMGTAG_NO_UPDATE_CHECK"):
        return
    try:
        from pyimgtag.update_check import is_newer, latest_pypi_version
    except ImportError:
        return  # update-check helpers unavailable → silent no-op
    try:
        latest = latest_pypi_version()
    except Exception:  # noqa: BLE001 — never let the check block a run
        return
    if latest and is_newer(latest, __version__):
        print(
            f"pyimgtag {latest} is available (you're on {__version__}). "
            "Run: pip install --upgrade pyimgtag",
            file=sys.stderr,
        )


def force_utf8_console() -> None:
    """Make stdout/stderr write UTF-8, replacing what still cannot be encoded.

    On Windows, when stdout/stderr is piped or redirected (CI, ``> file``,
    PowerShell capture), Python 3.12-3.14 encodes with the ANSI code page
    (cp1252, ...), so printing "→", "·" or a Cyrillic file name raised
    UnicodeEncodeError and killed the command. (An interactive console is
    already UTF-8, and Python 3.15 defaults to UTF-8 mode.) The check is on the
    stream's encoding rather than the platform: a UTF-8 stream is left alone,
    and a stream that cannot be reconfigured (a test capture) is skipped. A
    non-UTF-8 POSIX locale therefore also gets UTF-8 output.
    """
    import codecs

    for stream in (sys.stdout, sys.stderr):
        encoding = getattr(stream, "encoding", None)
        reconfigure = getattr(stream, "reconfigure", None)
        if not encoding or reconfigure is None:
            continue
        try:
            if codecs.lookup(encoding).name == "utf-8":
                continue
            reconfigure(encoding="utf-8", errors="replace")
        except (LookupError, ValueError, OSError):
            continue


#: Options whose value may start with "-" (a negative coordinate). On Python
#: 3.12/3.13 argparse reads "--bbox -20,170,-10,-170" as two options (3.14
#: accepts it); joining them as "--bbox=-20,..." works on every version.
_NEGATIVE_VALUE_OPTIONS = ("--bbox",)
#: Shortest abbreviation argparse would accept for these options.
_MIN_ABBREV = 4


def _join_negative_option_values(argv: list[str]) -> list[str]:
    """Rewrite ``--bbox -20,...`` to ``--bbox=-20,...`` before argparse sees it."""
    out: list[str] = []
    i = 0
    while i < len(argv):
        token = argv[i]
        if token == "--":  # nosec B105 — the argv separator, not a password
            out.extend(argv[i:])  # everything after "--" is positional
            break
        nxt = argv[i + 1] if i + 1 < len(argv) else None
        if (
            len(token) >= _MIN_ABBREV
            and any(opt.startswith(token) for opt in _NEGATIVE_VALUE_OPTIONS)
            and nxt is not None
            and len(nxt) > 1
            and nxt[0] == "-"
            and (nxt[1].isdigit() or nxt[1] == ".")
        ):
            out.append(f"{token}={nxt}")
            i += 2
            continue
        out.append(token)
        i += 1
    return out


def main(argv: list[str] | None = None) -> int:
    """Parse argv, dispatch to the selected subcommand, and return its exit code.

    Args:
        argv: Argument list; defaults to ``sys.argv[1:]`` when ``None``.

    Returns:
        Process exit code; 1 when no subcommand or an unknown one is given,
        otherwise the handler's exit code.
    """
    force_utf8_console()
    parser = build_parser()
    args = parser.parse_args(_join_negative_option_values(sys.argv[1:] if argv is None else argv))
    # The raw argv is what `watch --install-service` bakes into the unit file.
    args._argv = list(argv) if argv is not None else sys.argv[1:]
    # --db, else $PYIMGTAG_DB, else the default (None) for every subcommand
    # that takes --db. An env-chosen path counts as named, like --db.
    if hasattr(args, "db"):
        from pyimgtag.db_location import resolve_db_path

        args.db = resolve_db_path(args.db)

    if args.subcommand is None:
        parser.print_help()
        return 1

    if args.subcommand in ("run", "watch") and args.date and (args.date_from or args.date_to):
        parser.error("--date cannot be combined with --date-from/--date-to")
    if args.subcommand == "cleanup-drift" and args.dry_run and args.prune_photos_missing:
        parser.error("--dry-run cannot be combined with --prune-photos-missing")
    if args.subcommand == "cleanup-drift" and args.dry_run and args.prune_unreachable:
        parser.error("--dry-run cannot be combined with --prune-unreachable")
    if args.subcommand == "dedup" and getattr(args, "prefer", None):
        from pyimgtag.dedup_groups import parse_prefer

        try:
            parse_prefer(args.prefer)
        except ValueError as exc:
            parser.error(str(exc))
    if args.subcommand == "query" and args.include_children:
        if not args.tag:
            parser.error("--include-children requires --tag")
        if not (args.vocabulary or os.environ.get("PYIMGTAG_VOCABULARY")):
            parser.error("--include-children requires --vocabulary (or PYIMGTAG_VOCABULARY)")
    if args.subcommand == "search":
        # Exactly one query mode. Combining them would mean deciding what
        # "like this photo, but also foggy" means, and v1 does not do vector
        # arithmetic -- so it says so rather than quietly honouring one.
        if args.query and args.similar_to:
            parser.error("a text query cannot be combined with --similar-to; pass one or the other")
        if not args.query and not args.similar_to:
            parser.error("give a text query, or --similar-to IMAGE")

    _check_for_update()

    from pyimgtag.db.progress_db import (
        DatabaseBusyError,
        DatabaseNotFoundError,
        MigrationBackupError,
        SchemaTooNewError,
    )

    try:
        return _dispatch(args, parser)
    except (
        SchemaTooNewError,
        MigrationBackupError,
        DatabaseBusyError,
        DatabaseNotFoundError,
    ) as exc:
        # Raised by whichever handler opens the database first; one place
        # turns it into a message instead of a traceback.
        print(f"Error: {exc}", file=sys.stderr)
        return 1
    except sqlite3.OperationalError as exc:
        if getattr(exc, "sqlite_errorcode", 0) & 0xFF not in _STORAGE_ERRORS:
            raise
        print(
            f"Error: {exc}. Everything stored before this is kept; "
            "run the same command again when the database can be written.",
            file=sys.stderr,
        )
        return 1


#: SQLite result codes for a full, read-only, failing or missing disk.
_STORAGE_ERRORS = {
    sqlite3.SQLITE_FULL,
    sqlite3.SQLITE_READONLY,
    sqlite3.SQLITE_IOERR,
    sqlite3.SQLITE_CANTOPEN,
}


def _dispatch(args: argparse.Namespace, parser: argparse.ArgumentParser) -> int:
    """Run the handler for ``args.subcommand`` and return its exit code."""
    from pyimgtag.commands.cleanup_drift import cmd_cleanup_drift
    from pyimgtag.commands.db import cmd_cleanup, cmd_reprocess, cmd_status
    from pyimgtag.commands.dedup import cmd_dedup
    from pyimgtag.commands.events import cmd_events
    from pyimgtag.commands.export import cmd_export
    from pyimgtag.commands.faces import cmd_faces
    from pyimgtag.commands.immich import cmd_immich_sync
    from pyimgtag.commands.insights import cmd_insights
    from pyimgtag.commands.judge import cmd_judge
    from pyimgtag.commands.mcp_cmd import cmd_mcp
    from pyimgtag.commands.preflight_cmd import cmd_preflight
    from pyimgtag.commands.prompt_cmd import cmd_prompt
    from pyimgtag.commands.query import cmd_query
    from pyimgtag.commands.review_cmd import cmd_review
    from pyimgtag.commands.run import cmd_run
    from pyimgtag.commands.search import cmd_index, cmd_search
    from pyimgtag.commands.tags import cmd_tags
    from pyimgtag.commands.watch import cmd_watch
    from pyimgtag.progress_db import ProgressDB

    progress_db: ProgressDB | None = None
    if args.subcommand == "judge":
        # Always open the progress DB for judge — without this, omitting
        # ``--db`` silently dropped every score because ``cmd_judge``'s
        # ``_db`` parameter stayed ``None`` and ``save_judge_result`` was
        # never called. The dashboard then opened the default
        # ``~/.cache/pyimgtag/progress.db`` and showed "0 scored" while
        # the CLI was happily printing scores.
        progress_db = ProgressDB(db_path=getattr(args, "db", None))

    dispatch: dict[str, Any] = {
        "run": lambda: cmd_run(args, parser),
        "watch": lambda: cmd_watch(args, parser),
        "status": lambda: cmd_status(args),
        "reprocess": lambda: cmd_reprocess(args),
        "preflight": lambda: cmd_preflight(args),
        "cleanup": lambda: cmd_cleanup(args),
        "cleanup-drift": lambda: cmd_cleanup_drift(args),
        "review": lambda: cmd_review(args),
        "faces": lambda: cmd_faces(args),
        "query": lambda: cmd_query(args),
        "index": lambda: cmd_index(args),
        "search": lambda: cmd_search(args),
        "events": lambda: cmd_events(args),
        "export": lambda: cmd_export(args),
        "immich-sync": lambda: cmd_immich_sync(args),
        "judge": lambda: cmd_judge(args, progress_db),
        "tags": lambda: cmd_tags(args),
        "dedup": lambda: cmd_dedup(args),
        "insights": lambda: cmd_insights(args),
        "mcp": lambda: cmd_mcp(args),
        "prompt": lambda: cmd_prompt(args),
    }

    handler = dispatch.get(args.subcommand)
    if handler is None:
        parser.print_help()
        return 1
    try:
        exit_code = handler()
    finally:
        if progress_db is not None:
            progress_db.close()
    return exit_code


if __name__ == "__main__":
    sys.exit(main())
