"""CLI-40: ``insights`` as text, JSON and self-contained HTML.

The real CLI runs in a child process against the seeded library, and every
number of the report is compared with the seeded facts. A ``sitecustomize``
module records and refuses any network use of that process.
"""

from __future__ import annotations

import json
import os
import subprocess  # nosec B404
import sys
from html.parser import HTMLParser
from pathlib import Path

import pytest

from pyimgtag.progress_db import ProgressDB
from tests.e2e_support import child_env, run_cli
from tests.workflows.library import build_library, cli, snapshot

_SRC = Path(__file__).resolve().parents[2] / "src"

_NO_NETWORK = """\
import os
import socket


def _refuse(*args, **kwargs):
    with open(os.environ["NETWORK_LOG"], "a", encoding="utf-8") as log:
        log.write(repr(args[-1]) + "\\n")
    raise OSError("this test allows no network")


socket.socket.connect = socket.socket.connect_ex = _refuse
socket.getaddrinfo = _refuse
"""


@pytest.fixture(scope="module")
def library(tmp_path_factory: pytest.TempPathFactory) -> tuple[Path, Path, dict[str, str]]:
    root = tmp_path_factory.mktemp("insights")
    db, paths = build_library(root)
    return root, db, paths


def guarded_env(home: Path) -> tuple[dict[str, str], Path]:
    """The environment of a child that may not use the network, and its log."""
    hook = home / "no-network"
    hook.mkdir(exist_ok=True)
    (hook / "sitecustomize.py").write_text(_NO_NETWORK, "utf-8")
    log = home / "network.log"
    env = {
        "PYTHONPATH": os.pathsep.join([str(hook), str(_SRC)]),
        "NETWORK_LOG": str(log),
        "BROWSER": "true",
    }
    return env, log


def insights(home: Path, db: Path, *args: str):
    """Run ``insights`` with the network refused; fail if it was asked for."""
    env, log = guarded_env(home)
    result = run_cli("insights", *args, home=home, env={**env, "PYIMGTAG_DB": str(db)})
    assert not log.exists(), log.read_text("utf-8")
    assert "Traceback" not in result.stderr, result.stderr
    return result


@pytest.mark.parametrize(
    "attempt",
    [
        "socket.socket().connect(('127.0.0.1', 9))",
        "socket.socket().connect_ex(('127.0.0.1', 9))",
        "socket.getaddrinfo('host.invalid', 443)",
    ],
    ids=["connect", "connect_ex", "getaddrinfo"],
)
def test_the_network_guard_refuses_and_records(tmp_path: Path, attempt: str) -> None:
    """The control for ``insights``: without it an absent log would prove nothing."""
    env, log = guarded_env(tmp_path)

    result = subprocess.run(  # nosec B603 — fixed interpreter and code
        [sys.executable, "-c", f"import socket\n{attempt}"],
        capture_output=True,
        text=True,
        env=child_env(tmp_path, env),
        timeout=60,
        check=False,
    )

    assert result.returncode == 1
    assert "this test allows no network" in result.stderr
    assert len(log.read_text("utf-8").splitlines()) == 1


class _Links(HTMLParser):
    """Every address the page would load or link to, and every image."""

    def __init__(self) -> None:
        super().__init__()
        self.addresses: list[str] = []
        self.images = 0

    def handle_starttag(self, tag: str, attrs: list) -> None:
        self.images += tag == "img"
        self.addresses += [value for name, value in attrs if name in ("src", "href", "action")]


def links(page: str) -> _Links:
    parser = _Links()
    parser.feed(page)
    assert "url(" not in page and "@import" not in page
    assert [a for a in parser.addresses if not a.startswith("data:")] == []
    return parser


def counts(rows: list[dict], key: str = "value") -> dict[str, int]:
    return {row[key]: row["count"] for row in rows}


@pytest.mark.workflow("CLI-40", case="success", kind="real")
def test_json_report_matches_the_database(library) -> None:
    root, db, paths = library
    before = snapshot(db)

    result = insights(root, db, "--format", "json")

    assert result.returncode == 0, result.stderr
    report = json.loads(result.stdout)
    overview = report["overview"]
    assert (overview["total"], overview["ok"], overview["error"]) == (10, 9, 1)
    assert overview["size_bytes"] == sum(Path(path).stat().st_size for name, path in paths.items())
    assert report["time"]["dated"] == 8
    assert counts(report["time"]["per_year"], "period") == {"2022": 1, "2023": 2, "2024": 5}
    assert report["places"]["located"] == 7
    assert counts(report["places"]["countries"]) == {"Portugal": 5, "Fiji": 2}
    assert counts(report["places"]["cities"]) == {
        "Óbidos": 3,
        "Lisboa": 2,
        "Savusavu": 1,
        "Taveuni": 1,
    }
    assert counts(report["content"]["top_tags"]) == {
        "castle": 3,
        "beach": 2,
        "reef": 2,
        "sea": 2,
        "street": 1,
        "sunset": 1,
        "tram": 1,
        "óbidos": 1,
    }
    assert report["content"]["has_text"] == 1
    # The face in the trash counts for nothing.
    assert report["people"]["faces"] == 2
    assert {p["label"]: p["photos"] for p in report["people"]["top_people"]} == {
        "Ana": 1,
        "Person 1": 1,
    }
    assert (report["quality"]["judged"], report["quality"]["average"]) == (2, 7.5)
    assert [(p["file_path"], p["score"]) for p in report["quality"]["top_photos"]] == [
        (paths["obidos-1.jpg"], 9),
        (paths["lisbon-1.jpg"], 6),
    ]
    housekeeping = report["housekeeping"]
    assert housekeeping["delete_candidates"]["count"] == 1
    assert housekeeping["review_candidates"]["count"] == 1
    assert (housekeeping["errors"], housekeeping["untagged"]) == (1, 0)
    assert snapshot(db) == before


@pytest.mark.workflow("CLI-40", case="success", kind="real")
def test_text_and_html_reports_show_the_same_numbers(library, tmp_path: Path) -> None:
    root, db, _ = library
    page, bare = tmp_path / "report.html", tmp_path / "bare.html"

    text = insights(root, db)
    html = insights(root, db, "-o", str(page))
    without = insights(root, db, "-o", str(bare), "--no-thumbnails")

    assert (text.returncode, html.returncode, without.returncode) == (0, 0, 0), html.stderr
    lines = [" ".join(line.split()) for line in text.stdout.splitlines()]
    for line in (
        "Photos in DB 10 (9 ok, 1 error)",
        "Dated photos 8",
        "Unique tags 8",
        "Judged photos 2 (22.2% coverage)",
        "Average score 7.50 / 10",
        "Errors 1",
    ):
        assert line in lines
    assert any(line.startswith("castle 3 ") for line in lines)
    assert any(line.startswith("Portugal 5 ") for line in lines)

    with_thumbnails, placeholders = page.read_text("utf-8"), bare.read_text("utf-8")
    for body in (with_thumbnails, placeholders):
        assert '<div class="val">10</div><div class="lbl">photos in database</div>' in body
        assert "<td>castle</td><td class='n'>3</td>" in body
        assert "<td>Óbidos</td><td class='n'>3</td>" in body
        assert "<td>Ana</td><td class='n'>1</td>" in body
    assert links(with_thumbnails).images == 2
    assert links(placeholders).images == 0
    assert "obidos-1.jpg" in placeholders


@pytest.mark.workflow("CLI-40", case="safety", kind="real")
def test_report_stays_readable_when_files_are_gone(tmp_path: Path) -> None:
    db, paths = build_library(tmp_path)
    whole = insights(tmp_path, db, "--format", "json")
    for path in paths.values():
        Path(path).unlink()
    page = tmp_path / "report.html"

    after = insights(tmp_path, db, "--format", "json")
    text = insights(tmp_path, db)
    html = insights(tmp_path, db, "-o", str(page))

    assert (after.returncode, text.returncode, html.returncode) == (0, 0, 0), html.stderr
    assert after.stdout == whole.stdout  # the report is about the database
    assert links(page.read_text("utf-8")).images == 0
    assert "<div class='ph'>obidos-1.jpg</div>" in page.read_text("utf-8")


@pytest.mark.workflow("CLI-40", case="safety", kind="real")
def test_empty_and_missing_databases(tmp_path: Path) -> None:
    empty = tmp_path / "empty.db"
    with ProgressDB(empty):
        pass
    page = tmp_path / "empty.html"

    text = insights(tmp_path, empty)
    document = insights(tmp_path, empty, "--format", "json")
    html = insights(tmp_path, empty, "-o", str(page))
    missing = insights(tmp_path, tmp_path / "typo.db")

    assert (text.returncode, document.returncode, html.returncode) == (0, 0, 0)
    assert "Nothing tagged yet" in text.stdout
    assert json.loads(document.stdout)["empty"] is True
    assert "Database is empty" in document.stderr
    assert "Nothing tagged yet" in page.read_text("utf-8")
    links(page.read_text("utf-8"))
    assert missing.returncode == 1
    assert "no database at" in missing.stderr
    assert not (tmp_path / "typo.db").exists()


@pytest.mark.workflow("CLI-40", case="safety", kind="real")
def test_an_unwritable_report_path_is_an_error_message(library, tmp_path: Path) -> None:
    root, db, _ = library

    result = cli(root, db, "insights", "-o", str(tmp_path / "no-such-folder" / "r.html"))

    assert result.returncode == 1
    assert "Error: could not write " in result.stderr
    assert "Traceback" not in result.stderr
