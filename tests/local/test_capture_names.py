"""``faces capture-names --screenshot`` with the real Vision and face models.

The People pages and the faces on them are drawings (:mod:`.people_page`), so
this needs no photo of anybody and no Apple Photos. Vision reads at the accurate
level, as pyimgtag asks for. That level fails in a virtual Mac with macOS 27, so
the tests are skipped there, and where the [face] or [ocr] extra is missing.

    python -m pytest tests/local/test_capture_names.py --override-ini='addopts='

Nothing here may reach Photos: ``--live`` is never used, and the command runs
with a hook that refuses to start ``osascript`` and ``screencapture``.
"""

from __future__ import annotations

import hashlib
import importlib.util
import subprocess
import sys
from pathlib import Path

import pytest

from pyimgtag.face.ocr import OcrUnavailableError, recognize_text
from pyimgtag.progress_db import ProgressDB
from tests.e2e_support import run_cli
from tests.local.people_page import draw_face, draw_page

pytestmark = [
    pytest.mark.skipif(sys.platform != "darwin", reason="Vision is part of macOS"),
    *(
        pytest.mark.skipif(importlib.util.find_spec(name) is None, reason=f"needs the {extra}")
        for name, extra in (
            ("face_recognition", "[face] extra"),
            ("sklearn", "[face] extra"),
            ("Vision", "[ocr] extra"),
        )
    ),
]

#: Runs in every pyimgtag process, before it. Refuses these programs and notes it.
_GUARD = """import os, sys
def _guard(event, args):
    if event in ("subprocess.Popen", "os.posix_spawn", "os.exec", "os.system"):
        if any(name in str(args) for name in ("osascript", "screencapture")):
            with open(os.environ["REFUSED"], "a", encoding="utf-8") as log:
                log.write(f"{args}\\n")
            raise PermissionError(f"this test may not start {args}")
sys.addaudithook(_guard)
"""


class Faces:
    """A database with two people in two groups without a name, made by the real CLI."""

    def __init__(self, root: Path) -> None:
        self.root = root
        self.db = root / "faces.db"
        self.photos = root / "photos"
        self.refused = root / "refused.txt"
        self.photos.mkdir()
        (root / "guard").mkdir()
        (root / "guard/sitecustomize.py").write_text(_GUARD, encoding="utf-8")
        for who in ("alice", "bo"):
            for index, look in enumerate((((170, 160, 120), 10), ((90, 110, 90), -15))):
                draw_face(who, *look).save(self.photos / f"{who}-{index}.png")
        scan = self.cli("scan", "--input-dir", str(self.photos), "--no-web")
        assert scan.returncode == 0, scan.stderr
        cluster = self.cli("cluster")
        assert cluster.returncode == 0, cluster.stderr

    def cli(self, *args: str) -> subprocess.CompletedProcess[str]:
        env = {"PYTHONPATH": str(self.root / "guard"), "REFUSED": str(self.refused)}
        done = run_cli("faces", *args, "--db", str(self.db), home=self.root, env=env)
        assert not self.refused.exists(), self.refused.read_text(encoding="utf-8")
        return done

    def capture(self, page: Path, *args: str) -> subprocess.CompletedProcess[str]:
        return self.cli("capture-names", "--screenshot", str(page), *args)

    def people(self) -> dict[str, tuple[bool, set[str]]]:
        """Label -> whether it is confirmed, and the photos with that person."""
        with ProgressDB(self.db) as db:
            photo = {
                row[0]: Path(row[1]).name
                for row in db._conn.execute("SELECT id, image_path FROM faces")
            }
            return {
                person.label: (person.confirmed, {photo[face] for face in person.face_ids})
                for person in db.get_persons()
            }

    def hashes(self) -> dict[str, str]:
        return {
            path.name: hashlib.sha256(path.read_bytes()).hexdigest()
            for path in sorted(self.photos.iterdir())
        }


ALICE = {"alice-0.png", "alice-1.png"}
BO = {"bo-0.png", "bo-1.png"}


@pytest.fixture(scope="module", autouse=True)
def accurate_vision(tmp_path_factory: pytest.TempPathFactory) -> None:
    page = draw_page(tmp_path_factory.mktemp("probe") / "probe.png", [("alice", "Alice Marques")])
    try:
        texts = recognize_text(page)
    except OcrUnavailableError as exc:
        pytest.skip(f"Vision cannot read at its accurate level here: {exc}")
    else:
        assert "Alice Marques" in [text.text for text in texts]


@pytest.fixture
def faces(tmp_path: Path) -> Faces:
    made = Faces(tmp_path)
    people = made.people()
    assert sorted(sorted(photos) for _, photos in people.values()) == [sorted(ALICE), sorted(BO)]
    assert not any(confirmed for confirmed, _ in people.values())
    return made


@pytest.mark.workflow("CLI-15", case="success", kind="real")
@pytest.mark.parametrize("over_picture", [True, False], ids=["photos-12", "name-under-tile"])
def test_the_groups_get_the_names_of_the_page(
    faces: Faces, tmp_path: Path, over_picture: bool
) -> None:
    page = draw_page(
        tmp_path / "people.png",
        [("stranger", "Carol Dias"), ("bo", "Bo Nilsson"), ("alice", "Alice Marques")],
        over_picture=over_picture,
    )
    before, photos = faces.people(), faces.hashes()

    preview = faces.capture(page)

    assert preview.returncode == 0, preview.stderr
    assert "Read 3 name(s) from 3 face(s): Alice Marques, Bo Nilsson, Carol Dias" in preview.stderr
    assert "2 cluster(s) would be named." in preview.stderr
    assert faces.people() == before

    named = {"Alice Marques": (True, ALICE), "Bo Nilsson": (True, BO)}
    for _ in range(2):  # a repeat changes nothing
        applied = faces.capture(page, "--apply")
        assert applied.returncode == 0, applied.stderr
        assert faces.people() == named
    assert faces.hashes() == photos


@pytest.mark.workflow("CLI-15", case="success", kind="real")
@pytest.mark.parametrize(
    ("alice", "bo", "languages"),
    [
        ("José Muñoz", "Inês Gonçalves", ()),
        ("Юрій Шевченко", "Мария Иванова", ("--languages", "uk-UA,ru-RU")),
    ],
    ids=["accents", "cyrillic"],
)
def test_names_outside_ascii_are_stored_exactly(
    faces: Faces, tmp_path: Path, alice: str, bo: str, languages: tuple[str, ...]
) -> None:
    page = draw_page(tmp_path / "people.png", [("alice", alice), ("bo", bo)])

    applied = faces.capture(page, *languages, "--apply")

    assert applied.returncode == 0, applied.stderr
    assert faces.people() == {alice: (True, ALICE), bo: (True, BO)}


@pytest.mark.workflow("CLI-15", case="safety", kind="real")
def test_an_uncertain_match_names_nobody(faces: Faces, tmp_path: Path) -> None:
    before = faces.people()
    stranger = draw_page(tmp_path / "stranger.png", [("stranger", "Carol Dias")])
    known = draw_page(tmp_path / "known.png", [("alice", "Alice Marques"), ("bo", "Bo Nilsson")])

    unknown = faces.capture(stranger, "--apply")
    strict = faces.capture(known, "--apply", "--threshold", "0.0001")

    for done, names in ((unknown, "Carol Dias"), (strict, "Alice Marques, Bo Nilsson")):
        assert done.returncode == 0, done.stderr
        assert names in done.stderr
        assert "No clusters matched a recognized name within the threshold." in done.stderr
    assert faces.people() == before


@pytest.mark.workflow("CLI-15", case="safety", kind="real")
@pytest.mark.parametrize("over_picture", [True, False], ids=["photos-12", "name-under-tile"])
def test_a_face_without_a_name_does_not_get_another_text(
    faces: Faces, tmp_path: Path, over_picture: bool
) -> None:
    # To the right of Bo is a named pet, below is "Finding People".
    def page(name_of_bo: str | None) -> Path:
        tiles = [("alice", "Alice Marques"), (None, "Minka"), ("bo", name_of_bo), (None, "Rex")]
        return draw_page(tmp_path / "people.png", tiles, columns=4, over_picture=over_picture)

    # Without this the test would also pass when the face of Bo is not found.
    control = faces.capture(page("Bo Nilsson"))
    assert "from 2 face(s): Alice Marques, Bo Nilsson\n" in control.stderr

    done = faces.capture(page(None), "--apply")

    assert done.returncode == 0, done.stderr
    assert "Read 1 name(s) from 1 face(s): Alice Marques\n" in done.stderr
    people = faces.people()
    alice = people.pop("Alice Marques")
    assert alice == (True, ALICE)
    assert list(people.values()) == [(False, BO)]


@pytest.mark.workflow("CLI-15", case="safety", kind="real")
@pytest.mark.parametrize(
    ("first", "width", "room"),
    [("stranger", 320, 1240), ("alice", 320, 1060), ("alice", 720, None)],
    ids=["two-unnamed-faces", "footer-below-unnamed", "large-zoom"],
)
def test_finding_people_never_becomes_a_name(
    faces: Faces, tmp_path: Path, first: str, width: int, room: int | None
) -> None:
    names = {"stranger": "Carol Dias", "alice": "Alice Marques", "bo": "Bo Nilsson"}
    shown = ["stranger", "bo", "alice"] if first == "stranger" else ["alice", "bo"]

    def page(*named: str) -> Path:
        tiles = [(who, names[who] if who in named else None) for who in shown]
        size = {"columns": len(tiles), "width": width, "room": room}
        return draw_page(tmp_path / "people.png", tiles, **size)

    control = faces.capture(page(*shown))  # every face is found
    assert f"from {len(shown)} face(s)" in control.stderr

    done = faces.capture(page(first), "--apply")

    assert f"Read 1 name(s) from 1 face(s): {names[first]}\n" in done.stderr
    assert {name for name, (confirmed, _) in faces.people().items() if confirmed} == (
        {names[first]} - {"Carol Dias"}
    )


@pytest.mark.workflow("CLI-15", case="safety", kind="real")
def test_an_unusable_picture_names_nobody(faces: Faces, tmp_path: Path) -> None:
    before = faces.people()
    empty = draw_page(tmp_path / "empty.png", [(None, None)])

    for picture, reason in ((empty, "No named faces found"), (tmp_path / "gone.png", "not found")):
        done = faces.capture(picture, "--apply")
        assert done.returncode == 1
        assert reason in done.stderr
    assert faces.people() == before
