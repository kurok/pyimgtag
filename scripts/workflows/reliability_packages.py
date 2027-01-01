"""Install the built packages with each extra, offline, and start what they install."""

from __future__ import annotations

import json
import shutil
import subprocess  # nosec B404 — installs and starts the package in a disposable container
import sys
import tarfile
import time
import zipfile
from pathlib import Path

from reliability_common import (
    MODEL,
    Model,
    Report,
    child_env,
    free_port,
    get,
    kill,
    main_guard,
    make_photos,
    run,
    tree_bytes,
)

HOME = Path("/tmp/work")  # nosec B108 — inside a container that is removed afterwards
WHEEL = next(Path("/dist").glob("*.whl"))
SDIST = next(Path("/dist").glob("*.tar.gz"))
VERSION = WHEEL.name.split("-")[1]
EXTRAS = "minimal heic photos photos-db ocr face review dedup raw vocab mcp search all".split()
#: What an extra has to make importable on Linux.
MODULES = {
    "heic": ["pillow_heif"],
    "face": ["face_recognition", "sklearn"],
    "review": ["fastapi", "uvicorn", "jinja2", "pydantic"],
    "dedup": ["send2trash"],
    "raw": ["rawpy"],
    "vocab": ["yaml"],
    "mcp": ["mcp"],
    "search": ["onnxruntime", "tokenizers", "numpy"],
}
MODULES["all"] = sorted({module for modules in MODULES.values() for module in modules})
#: Linux has none of these: the extras install nothing there.
DARWIN_ONLY = ["photoscript", "osxphotos", "Vision", "Quartz"]
PAGES = (
    "/ /review /faces /tags /query /search /events /judge /insights /map /timeline /dedup"
    " /edit /about"
).split()
ASSETS = ["/static/leaflet/leaflet.js", "/static/leaflet/leaflet.css", "/health"]
SUBCOMMANDS = """
import argparse
from pyimgtag.main import build_parser

def walk(parser, path):
    for action in parser._actions:
        if isinstance(action, argparse._SubParsersAction):
            for name, child in action.choices.items():
                print(" ".join(path + [name]))
                walk(child, path + [name])

walk(build_parser(), [])
"""


class Venv:
    def __init__(self, name: str, requirement: str, report: Report) -> None:
        self.name = name
        self.path = HOME / f"venv-{name}"
        self.report = report
        self.python = str(self.path / "bin" / "python")
        self.cli = str(self.path / "bin" / "pyimgtag")
        self.home = HOME / f"home-{name}"
        self.home.mkdir(parents=True)
        self.db = self.home / "progress.db"
        run([sys.executable, "-m", "venv", str(self.path)], self.home)
        started = time.monotonic()
        done = run(
            [
                self.python,
                "-m",
                "pip",
                "install",
                "--no-index",
                "--find-links",
                "/wheelhouse",
                requirement,
            ],
            self.home,
        )
        self.installed = report.check(
            f"{name}: installs from cached artifacts without network",
            done.returncode == 0,
            done.stderr[-2000:],
        )
        self.seconds = round(time.monotonic() - started, 1)

    def pyimgtag(self, *args: str, timeout: float = 600) -> subprocess.CompletedProcess[str]:
        return run([self.cli, *args], self.home, self.db, timeout)

    def code(self, source: str) -> subprocess.CompletedProcess[str]:
        return run([self.python, "-c", source], self.home, self.db)

    def expect(self, name: str, done: subprocess.CompletedProcess[str], code: int = 0) -> bool:
        output = done.stdout + done.stderr
        return self.report.check(
            f"{self.name}: {name}",
            done.returncode == code and "Traceback" not in output,
            {"exit": done.returncode, "output": output[-1500:]},
        )


def entry_points(venv: Venv) -> None:
    for command in ([venv.cli], [venv.python, "-m", "pyimgtag"]):
        done = run([*command, "--version"], venv.home)
        how = "pyimgtag" if len(command) == 1 else "python -m pyimgtag"
        venv.report.check(
            f"{venv.name}: {how} --version is {VERSION}",
            done.returncode == 0 and done.stdout.strip() == f"pyimgtag {VERSION}",
            done.stdout + done.stderr,
        )
    venv.expect("--help", venv.pyimgtag("--help"))
    venv.expect("pip check", run([venv.python, "-m", "pip", "check"], venv.home))


def every_help(venv: Venv) -> None:
    listed = venv.code(SUBCOMMANDS).stdout.split("\n")
    commands = [line.split() for line in listed if line]
    failed = [
        " ".join(command)
        for command in commands
        if venv.pyimgtag(*command, "--help").returncode != 0
    ]
    venv.report.check(
        f"{venv.name}: --help of all {len(commands)} subcommands",
        len(commands) > 30 and not failed,
        failed,
    )


def photos_folder(venv: Venv, count: int = 3) -> str:
    folder = venv.home / "photos"
    if not folder.exists():
        make_photos(folder, count, (640, 480))
    return str(folder)


def tagging(venv: Venv, model: Model, *extra: str) -> None:
    done = venv.pyimgtag(
        "run", "--input-dir", photos_folder(venv), "--ollama-url", model.url, "--no-web", *extra
    )
    venv.expect(f"run tags a folder {' '.join(extra)}".strip(), done)


def serve(venv: Venv, name: str, command: list[str], env_port: bool, paths: list[str]) -> None:
    """Start a web entry point, read *paths* from it and stop it."""
    port = free_port()
    env = child_env(venv.home, venv.db)
    if env_port:
        env.update(HOST="127.0.0.1", PORT=str(port))
    else:
        command = [*command, "--port", str(port), "--no-browser"]
    log = venv.home / "server.log"
    with open(log, "w", encoding="utf-8") as out:
        process = subprocess.Popen(  # nosec B603 — the installed entry points
            command, env=env, stdout=out, stderr=subprocess.STDOUT
        )
    try:
        deadline = time.monotonic() + 90
        answers: dict[str, object] = {}
        while time.monotonic() < deadline and process.poll() is None:
            try:
                get(f"http://127.0.0.1:{port}/health")
                break
            except OSError:
                time.sleep(0.2)
        for path in paths:
            try:
                answers[path] = get(f"http://127.0.0.1:{port}{path}")
            except OSError as exc:
                answers[path] = str(exc)
    finally:
        kill(process)
    bad = {path: status for path, status in answers.items() if status != 200}
    venv.report.check(
        f"{venv.name}: {name} starts and serves {len(paths)} paths",
        not bad and "Traceback" not in log.read_text("utf-8"),
        bad or log.read_text("utf-8")[-1500:],
    )


def dashboards(venv: Venv) -> None:
    serve(
        venv,
        "python -m pyimgtag.webapp",
        [venv.python, "-m", "pyimgtag.webapp"],
        True,
        PAGES + ASSETS,
    )
    serve(venv, "pyimgtag review", [venv.cli, "review"], False, ["/review", "/health"])
    serve(venv, "pyimgtag faces ui", [venv.cli, "faces", "ui"], False, ["/faces", "/health"])


def mcp(venv: Venv, writes: bool) -> None:
    command = [venv.cli, "mcp", "--db", str(venv.db)] + (["--enable-writes"] if writes else [])
    requests = [
        {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {
                "protocolVersion": "2025-06-18",
                "capabilities": {},
                "clientInfo": {"name": "reliability", "version": "0"},
            },
        },
        {"jsonrpc": "2.0", "method": "notifications/initialized"},
        {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
    ]
    done = subprocess.run(  # nosec B603 — the installed entry point
        command,
        input="".join(json.dumps(request) + "\n" for request in requests),
        capture_output=True,
        text=True,
        env=child_env(venv.home, venv.db),
        timeout=120,
        check=False,
    )
    tools: list[str] = []
    for line in done.stdout.splitlines():
        reply = json.loads(line)
        if reply.get("id") == 2:
            tools = [tool["name"] for tool in reply["result"]["tools"]]
    wanted = 14 if writes else 10
    venv.report.check(
        f"{venv.name}: mcp answers initialize and lists {wanted} tools",
        done.returncode == 0 and len(tools) == wanted,
        {"exit": done.returncode, "tools": tools, "stderr": done.stderr[-1500:]},
    )


def missing_extras(venv: Venv, model: Model) -> None:
    """Every command that needs an extra says so, without a traceback."""
    photos = photos_folder(venv)
    tagging(venv, model)
    # Two equal copies, for the delete action of dedup.
    twins = venv.home / "twins"
    twins.mkdir()
    for name in ("a.jpg", "b.jpg"):
        shutil.copy(next(Path(photos).iterdir()), twins / name)
    venv.pyimgtag("run", "--input-dir", str(twins), "--ollama-url", model.url, "--no-web")
    venv.pyimgtag("dedup", "scan")
    words = venv.home / "words.yaml"
    words.write_text("tags: [beach]\n", encoding="utf-8")
    picture = str(sorted(Path(photos).iterdir())[0])
    # search asks for an index before it loads the model: give it one row.
    venv.expect(
        "a row in the search index",
        venv.code(
            "import numpy\n"
            "from pathlib import Path\n"
            "from pyimgtag.progress_db import ProgressDB\n"
            "from pyimgtag.search.embedder import DEFAULT_MODEL_ID\n"
            f"ProgressDB({str(venv.db)!r}).upsert_embedding("
            f"Path({picture!r}), DEFAULT_MODEL_ID, numpy.zeros(512, 'float32'))\n"
        ),
    )
    cases = {
        "review": ("[review]", ["review", "--no-browser"]),
        "faces ui": ("[review]", ["faces", "ui", "--no-browser"]),
        "mcp": ("[mcp]", ["mcp"]),
        "index": ("[search]", ["index", "--input-dir", photos]),
        "search": ("[search]", ["search", "a beach"]),
        "faces scan": ("[face]", ["faces", "scan", "--input-dir", photos]),
        "faces cluster": ("[face]", ["faces", "cluster"]),
        "faces recluster": ("[face]", ["faces", "recluster", "--yes"]),
        "dedup delete": ("[dedup]", ["dedup", "resolve", "--delete", "--yes"]),
        "vocabulary": (
            "[vocab]",
            [
                "run",
                "--input-dir",
                photos,
                "--ollama-url",
                model.url,
                "--no-web",
                "--vocabulary",
                str(words),
            ],
        ),
        # capture-names needs [face] and [ocr], and asks for the first one first.
        "capture-names": ("[face]", ["faces", "capture-names", "--live"]),
        "import-photos": ("[photos", ["faces", "import-photos"]),
    }
    for name, (hint, args) in cases.items():
        done = venv.pyimgtag(*args, timeout=120)
        output = done.stdout + done.stderr
        venv.report.check(
            f"minimal: {name} says what is missing ({hint})",
            done.returncode != 0 and hint in output and "Traceback" not in output,
            {"exit": done.returncode, "output": output[-1500:]},
        )
    done = run([venv.python, "-m", "pyimgtag.webapp"], venv.home, venv.db, 60)
    venv.report.check(
        "minimal: python -m pyimgtag.webapp says what is missing ([review])",
        done.returncode == 1 and "[review]" in done.stderr and "Traceback" not in done.stderr,
        done.stderr[-1500:],
    )
    # The dashboard is on by default for run: without the extra the run goes on.
    done = venv.pyimgtag("run", "--input-dir", photos, "--ollama-url", model.url)
    venv.report.check(
        "minimal: run goes on without the dashboard and says why",
        done.returncode == 0 and "[review]" in done.stderr and "Traceback" not in done.stderr,
        {"exit": done.returncode, "stderr": done.stderr[-1500:]},
    )


def features(venv: Venv, model: Model) -> None:
    """Use what the extra adds, with only what the extra installed."""
    extra = venv.name
    photos = photos_folder(venv)
    if extra in ("review", "all"):
        tagging(venv, model)
        dashboards(venv)
    if extra in ("mcp", "all"):
        tagging(venv, model)
        mcp(venv, writes=False)
        mcp(venv, writes=True)
    if extra in ("vocab", "all"):
        words = venv.home / "words.yaml"
        words.write_text("tags: [beach]\n", encoding="utf-8")
        tagging(venv, model, "--vocabulary", str(words))
    if extra in ("heic", "all"):
        heic = venv.home / "heic"
        made = venv.code(
            "from pathlib import Path\n"
            "from PIL import Image\n"
            "import pillow_heif\n"
            "pillow_heif.register_heif_opener()\n"
            f"Path({str(heic)!r}).mkdir()\n"
            f"Image.new('RGB', (64, 48), 'red').save({str(heic / 'a.heic')!r})\n"
        )
        venv.expect("writes a HEIC file", made)
        done = venv.pyimgtag(
            "run", "--input-dir", str(heic), "--ollama-url", model.url, "--no-web", "--verbose"
        )
        venv.expect("run tags a HEIC file", done)
    if extra in ("face", "all"):
        # No face in these pictures: the detector and its model files still load and run.
        venv.expect("faces scan", venv.pyimgtag("faces", "scan", "--input-dir", photos))
        venv.expect("faces cluster", venv.pyimgtag("faces", "cluster"))
    if extra == "face":
        # Screen OCR is Apple's: with [face] in place the message is about that.
        # --screenshot gets as far as OCR only with a face in the picture.
        done = venv.pyimgtag("faces", "capture-names", "--live", timeout=120)
        venv.report.check(
            f"{extra}: capture-names --live says it needs macOS",
            done.returncode == 1 and "macOS" in done.stderr and "Traceback" not in done.stderr,
            {"exit": done.returncode, "stderr": done.stderr[-1500:]},
        )
    if extra in ("dedup", "all"):
        tagging(venv, model)
        twins = venv.home / "twins"
        twins.mkdir()
        source = sorted(Path(photos).iterdir())[0]
        for name in ("a.jpg", "b.jpg"):
            shutil.copy(source, twins / name)
        venv.pyimgtag("run", "--input-dir", str(twins), "--ollama-url", model.url, "--no-web")
        venv.expect("dedup scan", venv.pyimgtag("dedup", "scan"))
        before = len(list(twins.iterdir())) + len(list(Path(photos).iterdir()))
        done = venv.pyimgtag("dedup", "resolve", "--delete", "--yes")
        after = len(list(twins.iterdir())) + len(list(Path(photos).iterdir()))
        venv.expect("dedup resolve --delete", done)
        venv.report.check(
            f"{extra}: the trashed copies are in the trash of the throwaway home",
            after < before and tree_bytes(venv.home / ".local" / "share" / "Trash") > 0,
            {"before": before, "after": after},
        )
    if extra in ("search", "all") and Path("/search_models").is_dir():
        tagging(venv, model)
        models = ("--model-dir", "/search_models")
        venv.expect("index", venv.pyimgtag("index", "--input-dir", photos, *models))
        done = venv.pyimgtag("search", "a beach", *models, "--format", "json")
        venv.expect("search", done)
        venv.report.check(
            f"{extra}: search finds indexed photos",
            done.returncode == 0 and len(json.loads(done.stdout or "[]")) >= 3,
            done.stdout[-800:],
        )


def package_files(report: Report) -> None:
    """The wheel holds every file of the sources in the sdist, templates and all."""
    with zipfile.ZipFile(WHEEL) as wheel:
        names = set(wheel.namelist())
        metadata = next(name for name in names if name.endswith(".dist-info/METADATA"))
        lines = wheel.read(metadata).decode().splitlines()
    with tarfile.open(SDIST) as sdist:
        sources = [
            member.name.split("/src/", 1)[1]
            for member in sdist.getmembers()
            if member.isfile() and "/src/pyimgtag/" in member.name
        ]
    missing = sorted(set(sources) - names)
    report.check(
        f"the wheel holds all {len(sources)} source files of the sdist",
        len(sources) > 100 and not missing,
        missing,
    )
    report.note("pillow_requirement", [x for x in lines if x.startswith("Requires-Dist: Pillow")])


def main() -> int:
    main_guard()
    HOME.mkdir(parents=True, exist_ok=True)
    report = Report(Path("/results/packages.json"))
    report.note("version", VERSION)
    report.note("python", sys.version.split()[0])
    package_files(report)
    model = Model()
    report.note("model", f"{MODEL}: a stand-in, not a model")
    sizes: dict[str, object] = {}
    for extra in [*EXTRAS, "sdist-minimal"]:
        if extra == "sdist-minimal":
            requirement = str(SDIST)
        else:
            requirement = str(WHEEL) if extra == "minimal" else f"{WHEEL}[{extra}]"
        venv = Venv(extra, requirement, report)
        if not venv.installed:
            continue
        entry_points(venv)
        listing = run([venv.python, "-m", "pip", "list", "--format", "json"], venv.home)
        versions = {p["name"].lower(): p["version"] for p in json.loads(listing.stdout)}
        sizes[extra] = {
            "install_seconds": venv.seconds,
            "venv_mib": tree_bytes(venv.path) // 2**20,
            "distributions": len(versions),
            "pillow": versions.get("pillow"),
        }
        for module in MODULES.get(extra, []):
            venv.expect(f"imports {module}", venv.code(f"import {module}"))
        if extra in ("photos", "photos-db", "ocr", "all"):
            done = venv.code(
                f"import importlib.util as u\nprint([m for m in {DARWIN_ONLY} if u.find_spec(m)])"
            )
            report.check(
                f"{extra}: nothing of macOS is installed on Linux",
                done.stdout.strip() == "[]",
                done.stdout + done.stderr,
            )
        if extra in ("minimal", "sdist-minimal", "all"):
            every_help(venv)
        if extra == "minimal":
            missing_extras(venv, model)
        elif extra == "sdist-minimal":
            tagging(venv, model)
        else:
            features(venv, model)
        shutil.rmtree(venv.path)
    report.note("installs", sizes)
    return report.finish()


if __name__ == "__main__":
    sys.exit(main())
