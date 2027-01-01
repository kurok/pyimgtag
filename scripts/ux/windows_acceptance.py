"""Pass/fail checks of an installed pyimgtag on a disposable Windows machine (#541).

Run it with the Python of a virtual environment that has a built wheel of
pyimgtag installed, never from a source install, on a machine you can throw
away: it creates and removes a scheduled task. exiftool must be on PATH.

    <venv>\\Scripts\\python scripts\\ux\\windows_acceptance.py C:\\pw\\work

The model is a stand-in that answers every photo with the same words. The script
writes every result to <work>/report.json and exits with 1 if a check fails.
Checks that need Windows are reported as skipped elsewhere; on Windows a skipped
check fails the run too.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import locale
import os
import shutil
import socket
import subprocess  # nosec B404 — runs the installed package and fixed system tools
import sys
import threading
import time
import traceback
import urllib.request
import xml.etree.ElementTree as ET  # nosec B405 — reads the XML that schtasks printed
from collections.abc import Callable, Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from PIL import Image

import pyimgtag

WINDOWS = sys.platform == "win32"
TAGS = ["lighthouse", "óbidos", "海辺"]
SUMMARY = "A lighthouse above Óbidos — 灯台"
NAMES = ["закат.jpg", "café ü.jpg", "写真.jpg"]
FOLDER = "Фото Архив Ünï 日本"
TASK = "pyimgtag watch"
XP_KEYWORDS = 0x9C9E
#: Windows PowerShell 5.1 and PowerShell 7: the recipe must work in both.
SHELLS = ("powershell", "pwsh")
REPO = Path(__file__).resolve().parents[2]


class Skipped(Exception):
    """A check that cannot run here; the message says why."""


class Report:
    def __init__(self) -> None:
        self.checks: list[dict[str, str]] = []

    def run(self, name: str, check: Callable[[], str | None]) -> None:
        try:
            status, detail = "passed", check() or ""
        except Skipped as exc:
            status, detail = "skipped", str(exc)
        except Exception:  # noqa: BLE001 — every check is reported, then the next one runs
            status, detail = "failed", traceback.format_exc(limit=4)
        self.checks.append({"check": name, "status": status, "detail": detail})
        print(f"[{status.upper():7}] {name}\n          {detail.strip()}", flush=True)


def expect(condition: object, detail: object) -> None:
    if not condition:
        raise AssertionError(str(detail))


# --- a stand-in for Ollama ----------------------------------------------------


class _Model(BaseHTTPRequestHandler):
    def _send(self, payload: object) -> None:
        body = json.dumps(payload).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self) -> None:  # noqa: N802 — http.server API
        self._send({"models": [{"name": "gemma4:e4b"}]})

    def do_POST(self) -> None:  # noqa: N802 — http.server API
        self.rfile.read(int(self.headers["Content-Length"]))
        reply = {"tags": TAGS, "summary": SUMMARY, "cleanup_class": "keep"}
        self._send({"message": {"content": json.dumps(reply)}})

    def log_message(self, *_args: object) -> None:
        pass


# --- helpers ------------------------------------------------------------------


def environment(extra: dict[str, str] | None = None) -> dict[str, str]:
    """The environment of a user's console: nothing that forces an encoding."""
    env = dict(os.environ)
    for name in ("PYTHONIOENCODING", "PYTHONUTF8", "PYTHONPATH", "PYIMGTAG_DB"):
        env.pop(name, None)
    env["PYIMGTAG_NO_UPDATE_CHECK"] = "1"
    env["BROWSER"] = "true"
    env.update(extra or {})
    return env


def cli(*args: str, cwd: Path) -> subprocess.CompletedProcess[bytes]:
    return subprocess.run(  # nosec B603
        [sys.executable, "-m", "pyimgtag", *args],
        capture_output=True,
        cwd=cwd,
        env=environment(),
        timeout=600,
        check=False,
    )


def ok(done: subprocess.CompletedProcess[bytes]) -> str:
    out = done.stdout.decode("utf-8", "replace")
    err = done.stderr.decode("utf-8", "replace")
    expect(done.returncode == 0, f"exit {done.returncode}\n{out}\n{err}")
    expect("Traceback" not in err, err)
    return out


def exiftool(*args: str, work: Path) -> str:
    """exiftool with its arguments in a UTF-8 file, as the README says to do it."""
    argfile = work / "exiftool-args.txt"
    argfile.write_text("\n".join(args) + "\n", encoding="utf-8")
    done = subprocess.run(  # nosec B603 B607
        ["exiftool", "-charset", "UTF8", "-charset", "filename=utf8", "-@", str(argfile)],
        capture_output=True,
        timeout=120,
        check=False,
    )
    expect(done.returncode == 0, done.stderr.decode("utf-8", "replace"))
    return done.stdout.decode("utf-8")


def picture(path: Path, colour: tuple[int, int, int] = (40, 90, 160)) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", (640, 480), colour).save(path, "JPEG")
    return path


def xp_keywords(path: Path) -> str:
    with Image.open(path) as image:
        raw = image.getexif().get(XP_KEYWORDS, b"")
    return bytes(raw).decode("utf-16-le").rstrip("\0")


def wait_for(
    condition: Callable[[], object], what: str | Callable[[], str], seconds: float = 90
) -> None:
    """Poll *condition*; *what* is read only if the time runs out, to show the latest."""
    deadline = time.monotonic() + seconds
    while not condition():
        if time.monotonic() >= deadline:
            raise AssertionError(f"timed out: {what if isinstance(what, str) else what()}")
        time.sleep(0.5)


def exit_code(checks: list[dict[str, str]], *, windows: bool) -> int:
    """1 for a failed check, and on Windows for a skipped one: there all can run."""
    bad = {"failed", "skipped"} if windows else {"failed"}
    return 1 if any(check["status"] in bad for check in checks) else 0


def free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def tagged(image: Path) -> bool:
    with contextlib.suppress(Exception):
        return xp_keywords(image) == ";".join(TAGS)
    return False


@contextlib.contextmanager
def watching(args: list[str], log: Path, cwd: Path) -> Iterator[subprocess.Popen[bytes]]:
    """A ``pyimgtag watch`` of our own, killed at the end if it is still there."""
    with log.open("wb") as out:
        process = subprocess.Popen(  # nosec B603
            [sys.executable, "-m", "pyimgtag", "watch", *args],
            stdin=subprocess.DEVNULL,
            stdout=out,
            stderr=subprocess.STDOUT,
            cwd=cwd,
            env=environment(),
        )
    try:
        yield process
    finally:
        # Only this child, by its own handle. With a venv on Windows it is the
        # launcher, and the interpreter ends with it.
        if process.poll() is None:
            process.kill()
            process.wait(30)


def powershell(shell: str, work: Path, lines: str) -> str:
    """Run *lines* in *shell*; its output, or an error with what it said."""
    script = work / "task.ps1"
    script.write_text(
        "[Console]::OutputEncoding = [Text.UTF8Encoding]::new()\n"
        f"$ErrorActionPreference = 'Stop'\n{lines}\n",
        encoding="utf-8-sig",
    )
    done = subprocess.run(  # nosec B603
        [shell, "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(script)],
        capture_output=True,
        timeout=180,
        check=False,
    )
    out = done.stdout.decode("utf-8-sig", "replace")
    expect(done.returncode == 0, f"{shell}: {lines}\n{out}{done.stderr.decode('utf-8', 'replace')}")
    return out


def schtasks(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(  # nosec B603 B607
        ["schtasks", *args],
        capture_output=True,
        text=True,
        errors="replace",
        timeout=60,
        check=False,
    )


# --- the checks ---------------------------------------------------------------


class Checks:
    def __init__(self, work: Path, url: str) -> None:
        self.work = work
        self.url = url
        self.db = work / "library.db"
        self.photos = work / FOLDER
        self.images = [self.photos / name for name in NAMES]

    def installed_from_the_wheel(self) -> str:
        package = Path(pyimgtag.__file__).resolve()
        expect("site-packages" in package.parts, package)
        expect(not package.is_relative_to(REPO), f"{package} is the checkout")
        script = shutil.which("pyimgtag", path=str(Path(sys.executable).parent))
        expect(script, "no pyimgtag command next to the interpreter")
        done = subprocess.run(  # nosec B603
            [str(script), "--version"],
            capture_output=True,
            text=True,
            cwd=self.work,
            env=environment(),
            timeout=120,
            check=False,
        )
        expect(done.returncode == 0 and "0.0.0" not in done.stdout, done.stdout + done.stderr)
        return f"{done.stdout.strip()} in {package.parent}, python {sys.version.split()[0]}"

    def non_ascii_names_are_tagged_and_found(self) -> str:
        for image in self.images:
            picture(image)
        with Image.open(self.images[0]) as image:
            self.pixels = hashlib.sha256(image.tobytes()).hexdigest()
        exiftool(
            "-overwrite_original",
            "-DateTimeOriginal=2024:05:06 07:08:09",
            str(self.images[0]),
            work=self.work,
        )
        ok(
            cli(
                "run",
                *("--input-dir", str(self.photos), "--db", str(self.db)),
                *("--ollama-url", self.url, "--write-exif", "--no-web"),
                cwd=self.work,
            )
        )
        found = json.loads(
            ok(cli("query", "--db", str(self.db), "--format", "json", cwd=self.work))
        )
        expect(
            {Path(row["file_path"]) for row in found} == {p.resolve() for p in self.images}, found
        )
        none = json.loads(
            ok(
                cli(
                    "query",
                    *("--db", str(self.db), "--tag", "never", "--format", "json"),
                    cwd=self.work,
                )
            )
        )
        expect(none == [], none)
        return f"{len(found)} files with Cyrillic, accented and Japanese names"

    def console_output_in_the_default_code_page(self) -> str:
        listing = ok(cli("query", "--db", str(self.db), "--format", "paths", cwd=self.work))
        expect(all(name in listing for name in NAMES), listing)
        for command in (("status",), ("tags", "list"), ("query",)):
            out = ok(cli(*command, "--db", str(self.db), cwd=self.work))
            if command[0] != "status":
                expect("óbidos" in out, out)
        preview = cli(
            "run",
            *("--input-dir", str(self.photos), "--ollama-url", self.url),
            *("--dry-run", "--no-web"),
            cwd=self.work,
        )
        err = preview.stdout + preview.stderr
        ok(preview)
        expect(all(name.encode() in err for name in NAMES), err.decode("utf-8", "replace"))
        pages = []
        if WINDOWS:
            for page in ("437", "850", "1252"):
                out = self.work / f"console-{page}.txt"
                script = self.work / f"console-{page}.cmd"
                script.write_text(
                    f"@chcp {page} >nul\r\n"
                    f'@"{sys.executable}" -m pyimgtag query --db "{self.db}" '
                    f'--format paths > "{out}" 2>&1\r\n',
                    encoding="mbcs",
                )
                done = subprocess.run(  # nosec B603 B607
                    ["cmd", "/d", "/c", str(script)],
                    env=environment(),
                    cwd=self.work,
                    timeout=300,
                    check=False,
                )
                text = out.read_bytes().decode("utf-8")
                expect(done.returncode == 0 and all(name in text for name in NAMES), text)
                pages.append(page)
        code_pages = pages or "not on this system"
        return (
            "piped and redirected output is UTF-8 "
            f"(ANSI code page {locale.getpreferredencoding(False)}; cmd code pages {code_pages}). "
            "A visible console window is not looked at"
        )

    def xp_keywords_are_written_and_read_back(self) -> str:
        wanted = ";".join(TAGS)
        for image in self.images:
            expect(xp_keywords(image) == wanted, f"{image.name}: {xp_keywords(image)!r}")
        seen = exiftool("-s3", "-XPKeywords", str(self.images[0]), work=self.work).strip()
        expect(seen == wanted, seen)
        return f"XPKeywords = {wanted} (read with Pillow and exiftool)"

    def the_write_left_picture_and_date_alone(self) -> str:
        with Image.open(self.images[0]) as image:
            expect(hashlib.sha256(image.tobytes()).hexdigest() == self.pixels, "pixels changed")
        date = exiftool("-s3", "-DateTimeOriginal", str(self.images[0]), work=self.work).strip()
        expect(date == "2024:05:06 07:08:09", date)
        return "decoded pixels and DateTimeOriginal unchanged"

    def windows_explorer_reads_the_xp_keywords(self) -> str:
        if not WINDOWS:
            raise Skipped("the Windows property system reads them")
        alone = self.work / "xp-only.jpg"
        shutil.copy2(self.images[0], alone)
        exiftool("-overwrite_original", "-XMP:all=", "-IPTC:all=", str(alone), work=self.work)
        script = self.work / "shell.ps1"
        script.write_text(
            "[Console]::OutputEncoding = [Text.UTF8Encoding]::new()\n"
            f"$folder = (New-Object -ComObject Shell.Application).Namespace('{self.work}')\n"
            f"$item = $folder.ParseName('{alone.name}')\n"
            "@($item.ExtendedProperty('System.Keywords')) -join ';'\n",
            encoding="utf-8-sig",
        )
        done = subprocess.run(  # nosec B603 B607
            ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(script)],
            capture_output=True,
            timeout=180,
            check=False,
        )
        shown = done.stdout.decode("utf-8-sig", "replace").strip()
        expect({t.strip() for t in shown.split(";")} == set(TAGS), shown or done.stderr)
        return f"System.Keywords of a copy with only EXIF: {shown}"

    def watch_tags_refuses_a_second_one_and_stops(self) -> str:
        folder, db, port = self.work / "watched Ünï", self.work / "watch.db", free_port()
        first = picture(folder / "первый.jpg")
        args = ["--input-dir", str(folder), "--db", str(db), "--ollama-url", self.url]
        args += ["--interval", "1", "--write-exif"]
        log = self.work / "watch.log"
        web = ["--web-port", str(port), "--no-browser"]
        with watching([*args, *web], log, self.work) as process:
            wait_for(lambda: tagged(first), lambda: f"the first photo\n{log.read_bytes()!r}")
            later = picture(folder / "写真 2.jpg", (160, 90, 40))
            wait_for(lambda: tagged(later), "a photo added later")
            second = cli("watch", *args, "--no-web", "--max-cycles", "1", cwd=self.work)
            expect(second.returncode != 0, "a second watch was not refused")
            expect(b"already using this DB" in second.stderr, second.stderr)
            stop = urllib.request.Request(  # noqa: S310 — our own dashboard on loopback
                f"http://127.0.0.1:{port}/api/run/current/stop", data=b"", method="POST"
            )
            with urllib.request.urlopen(stop, timeout=30) as answer:  # noqa: S310  # nosec B310
                expect(answer.status == 200, answer.status)
            expect(process.wait(60) is not None, "Stop did not end watch")
        ok(cli("watch", *args, "--no-web", "--max-cycles", "1", cwd=self.work))
        return f"2 files tagged, second watch refused, dashboard Stop: exit {process.returncode}"

    def watch_starts_again_after_it_was_killed(self) -> str:
        folder, db = self.work / "killed", self.work / "killed.db"
        image = picture(folder / "a.jpg")
        args = ["--input-dir", str(folder), "--db", str(db), "--ollama-url", self.url]
        args += ["--interval", "1", "--write-exif", "--no-web"]
        with watching(args, self.work / "killed.log", self.work) as process:
            wait_for(lambda: tagged(image), "the photo")
            expect(process.poll() is None, "watch ended by itself")
        time.sleep(2)
        ok(cli("watch", *args, "--max-cycles", "1", cwd=self.work))
        return "the lock of a killed watch does not block the next one"

    @contextlib.contextmanager
    def _printed_task(self, shell: str) -> Iterator[tuple[str, ET.Element, Path]]:
        """Create the task with the printed line; yield that line, its XML and a photo.

        The task is removed again with the printed removal lines. A task of the
        same name that was there before is not touched.
        """
        if not WINDOWS:
            raise Skipped("Task Scheduler is a Windows service manager")
        expect(
            schtasks("/Query", "/TN", TASK).returncode != 0,
            f"a task named {TASK} exists already: not touching it",
        )
        # A space, "&" and a typographic quote: each has broken a command line.
        folder = self.work / "svc & o\u2019neil photos"
        image = folder / "закат.jpg"
        picture(image)  # a new picture each time, so the task has something to tag
        args = ["--input-dir", str(folder), "--db", str(self.work / "svc.db")]
        args += ["--ollama-url", self.url, "--interval", "1", "--write-exif"]
        done = cli("watch", *args, "--install-service", cwd=self.work)
        ok(done)
        recipe = done.stderr.decode("utf-8")
        create = next(ln.strip() for ln in recipe.splitlines() if "Register-ScheduledTask -" in ln)
        removal = cli("watch", "--uninstall-service", cwd=self.work)
        ok(removal)
        remove = "\n".join(
            ln.strip()
            for ln in removal.stderr.decode("utf-8").splitlines()
            if "-ScheduledTask -" in ln
        )
        try:
            powershell(shell, self.work, create)
            xml = powershell(shell, self.work, f"Export-ScheduledTask -TaskName '{TASK}'")
            yield create, ET.fromstring(xml[xml.index("<Task") :]), image  # nosec B314
            powershell(shell, self.work, remove)
            expect(schtasks("/Query", "/TN", TASK).returncode != 0, f"still there after {remove}")
        finally:
            # Our own task, if a step above failed before it was removed.
            schtasks("/End", "/TN", TASK)
            schtasks("/Delete", "/TN", TASK, "/F")

    def the_printed_task_recipe_stores_the_whole_command(self) -> str:
        found = []
        space = {"t": "http://schemas.microsoft.com/windows/2004/02/mit/task"}
        for shell in SHELLS:
            with self._printed_task(shell) as (create, task, image):
                command = task.findtext(".//t:Exec/t:Command", "", space)
                arguments = task.findtext(".//t:Exec/t:Arguments", "", space)
                expect(command.strip('"') == sys.executable, command)
                expect(f'--input-dir "{image.parent}"' in arguments, arguments)
                expect("--no-web" in arguments, arguments)
                limit = task.findtext(".//t:Settings/t:ExecutionTimeLimit", "", space)
                expect(limit == "PT0S", f"time limit {limit}")
                level = task.findtext(".//t:Principal/t:RunLevel", "LeastPrivilege", space)
                expect(level == "LeastPrivilege", f"run level {level}")
                found.append(f"{shell}: {command} {arguments}")
        return f"{create}\n          " + "\n          ".join(found)

    def the_started_task_tags_a_photo(self) -> str:
        # An at-logon task runs only while its user is logged on. Where it does not
        # start, this check fails: starting the command by hand proves something else.
        for shell in SHELLS:
            with self._printed_task(shell) as (_create, _task, image):
                ran = schtasks("/Run", "/TN", TASK)
                expect(ran.returncode == 0, ran.stdout + ran.stderr)
                wait_for(
                    lambda: tagged(image),
                    lambda: schtasks("/Query", "/TN", TASK, "/V", "/FO", "LIST").stdout,
                )
        return f"started with schtasks /Run, created by {' and '.join(SHELLS)}; tasks removed"

    def install_and_uninstall_service_change_nothing(self) -> str:
        if not WINDOWS:
            raise Skipped("on other systems these commands install a real service")
        done = cli("watch", "--uninstall-service", cwd=self.work)
        ok(done)
        expect(b"Unregister-ScheduledTask" in done.stderr, done.stderr)
        return "--uninstall-service only prints how to delete the task"


def main() -> int:
    if len(sys.argv) != 2:
        print(__doc__)
        return 2
    work = Path(sys.argv[1]).resolve()
    work.mkdir(parents=True, exist_ok=True)
    if any(work.iterdir()):
        print(f"{work} is not empty", file=sys.stderr)
        return 2
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[union-attr]

    server = ThreadingHTTPServer(("127.0.0.1", 0), _Model)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    checks = Checks(work, f"http://127.0.0.1:{server.server_address[1]}")
    report = Report()
    try:
        for check in (
            checks.installed_from_the_wheel,
            checks.non_ascii_names_are_tagged_and_found,
            checks.console_output_in_the_default_code_page,
            checks.xp_keywords_are_written_and_read_back,
            checks.the_write_left_picture_and_date_alone,
            checks.windows_explorer_reads_the_xp_keywords,
            checks.watch_tags_refuses_a_second_one_and_stops,
            checks.watch_starts_again_after_it_was_killed,
            checks.install_and_uninstall_service_change_nothing,
            checks.the_printed_task_recipe_stores_the_whole_command,
            checks.the_started_task_tags_a_photo,
        ):
            report.run(check.__name__.replace("_", " "), check)
    finally:
        server.shutdown()
        server.server_close()

    (work / "report.json").write_text(
        json.dumps({"platform": sys.platform, "checks": report.checks}, indent=2), encoding="utf-8"
    )
    counts = {
        s: sum(c["status"] == s for c in report.checks) for s in ("passed", "failed", "skipped")
    }
    print(counts)
    return exit_code(report.checks, windows=WINDOWS)


if __name__ == "__main__":
    sys.exit(main())
