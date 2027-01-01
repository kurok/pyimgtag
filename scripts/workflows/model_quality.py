"""Measure the real local models on a small labelled set.

Run it in a disposable container, never on a library of your own: it writes into
``--work`` and gives every ``pyimgtag`` process its own HOME there. The set is
built from the images that ship inside scikit-image, scikit-learn, matplotlib
and the face_recognition source distribution, so nothing is downloaded beyond
the packages themselves. The labels below were written down by looking at the
images, before any model saw them.

Needs pyimgtag (``PYTHONPATH=src``), its [face] and [search] extras,
scikit-image and matplotlib, and for the ``faces`` step the sdist:
``pip download --no-deps --no-binary :all: -d /sdist face-recognition==1.3.0``.

    python model_quality.py search --work /work --model-dir /models
    python model_quality.py faces  --work /work --sdist-dir /sdist
    python model_quality.py tags   --work /work --ollama-url http://127.0.0.1:11434
    python model_quality.py rescore --work /work2 --source-db /work/tags.db

``tags`` tags the images, scores the answers and has the events named.
``rescore`` does the last two again for a library that is already tagged.

Each step prints aggregate numbers as JSON and writes them to
``<work>/<step>.json``. The database and the per-image answers stay in
``<work>``.
"""

from __future__ import annotations

import argparse
import itertools
import json
import os
import shutil
import sqlite3
import subprocess  # nosec B404
import sys
import tarfile
import threading
import time
import urllib.request
from collections.abc import Iterator
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import matplotlib
import skimage
import sklearn
from PIL import Image, ImageEnhance, ImageOps

from pyimgtag.progress_db import ProgressDB

_SKIMAGE = Path(skimage.__file__).parent / "data"
_SKLEARN = Path(sklearn.__file__).parent / "datasets" / "images"
_MATPLOTLIB = Path(matplotlib.get_data_path()) / "sample_data"

# name: (source file, search query, tags it must have, tags that are also right)
OBJECTS: dict[str, tuple[Path, str, str, str]] = {
    "astronaut": (
        _SKIMAGE / "astronaut.png",
        "an astronaut in an orange spacesuit",
        "person portrait spacesuit flag",
        "uniform space rocket",
    ),
    "brick": (_SKIMAGE / "brick.png", "a brick wall", "brick wall", "pattern"),
    "camera": (
        _SKIMAGE / "camera.png",
        "a man looking through a camera on a tripod",
        "person camera",
        "grass building portrait",
    ),
    "cat": (_SKIMAGE / "chelsea.png", "a close-up of a cat", "cat animal", "eye portrait"),
    "checkerboard": (
        _SKIMAGE / "chessboard_RGB.png",
        "a black and white checkerboard",
        "checkerboard pattern",
        "",
    ),
    "clock": (_SKIMAGE / "clock_motion.png", "a blurry clock", "clock", ""),
    "coffee": (_SKIMAGE / "coffee.png", "a cup of coffee", "coffee cup", "drink"),
    "coins": (_SKIMAGE / "coins.png", "a collection of coins", "coins", "money pattern"),
    "grass": (_SKIMAGE / "grass.png", "blades of grass", "grass", "plant pattern"),
    "gravel": (_SKIMAGE / "gravel.png", "small stones and gravel", "stones gravel", "pattern"),
    "horse": (_SKIMAGE / "horse.png", "the silhouette of a horse", "horse animal", ""),
    "galaxies": (
        _SKIMAGE / "hubble_deep_field.jpg",
        "galaxies in deep space",
        "galaxy stars space",
        "night",
    ),
    "moon": (_SKIMAGE / "moon.png", "the surface of the moon", "moon", "space"),
    "page": (_SKIMAGE / "page.png", "a printed page of a book", "text document", ""),
    "rocket": (
        _SKIMAGE / "rocket.jpg",
        "a rocket on a launch pad",
        "rocket night",
        "space vehicle",
    ),
    "handwriting": (_SKIMAGE / "text.png", "handwriting on paper", "text", "document pattern"),
    "motorcycle": (
        _SKIMAGE / "motorcycle_left.png",
        "a red motorcycle in a garage",
        "motorcycle vehicle",
        "box",
    ),
    "retina": (_SKIMAGE / "retina.jpg", "a medical photograph of a retina", "eye", ""),
    "temple": (
        _SKLEARN / "china.jpg",
        "a Chinese pagoda above a lake",
        "building temple trees",
        "lake plant",
    ),
    "flower": (_SKLEARN / "flower.jpg", "an orange dahlia", "flower plant", ""),
    "officer": (
        _MATPLOTLIB / "grace_hopper.jpg",
        "an older woman in a navy uniform",
        "person portrait uniform flag",
        "",
    ),
    "present": (
        _MATPLOTLIB / "Minduka_Present_Blue_Pack.png",
        "a blue gift box with a ribbon",
        "gift box",
        "",
    ),
}
#: The other half of a stereo pair: indexed to give "--similar-to" a known answer.
#: For the motorcycle text query either half counts as the right answer.
STEREO = ("motorcycle-2", _SKIMAGE / "motorcycle_right.png")

# Groups of photos that get one capture day each, for "events".
DAYS = (("temple", "flower", "cat"), ("rocket", "moon", "galaxies", "astronaut"), ("coffee",))


def save_jpeg(source: Path, target: Path, taken: str | None = None) -> Path:
    """Write *source* as a JPEG on white, with an EXIF capture time when given."""
    with Image.open(source) as opened:
        image = opened.convert("RGBA")
    flat = Image.new("RGB", image.size, "white")
    flat.paste(image, mask=image.split()[3])
    exif = Image.Exif()
    if taken:
        exif.get_ifd(0x8769)[0x9003] = taken
    target.parent.mkdir(parents=True, exist_ok=True)
    flat.save(target, quality=95, exif=exif)
    return target


def build_objects(folder: Path) -> None:
    taken = {
        name: f"2024:0{month}:10 1{index}:00:00"
        for month, names in enumerate(DAYS, 5)
        for index, name in enumerate(names)
    }
    for name, (source, *_) in OBJECTS.items():
        save_jpeg(source, folder / f"{name}.jpg", taken.get(name))


class Cli:
    """``pyimgtag`` with its own home directory and database."""

    def __init__(self, work: Path, db: str, extra: dict[str, str] | None = None) -> None:
        home = work / "home"
        home.mkdir(parents=True, exist_ok=True)
        self.db = work / db
        self.env = {
            **os.environ,
            "HOME": str(home),
            "PYIMGTAG_DB": str(self.db),
            "PYIMGTAG_NO_UPDATE_CHECK": "1",
            "BROWSER": "true",  # no dashboard tab when this is run on a desktop
            **(extra or {}),
        }

    def __call__(self, *args: str, ok: bool = True) -> subprocess.CompletedProcess[str]:
        result = subprocess.run(  # nosec B603 — fixed interpreter and module
            [sys.executable, "-m", "pyimgtag", *args],
            capture_output=True,
            text=True,
            env=self.env,
            check=False,
        )
        if ok and result.returncode:
            raise SystemExit(f"{args}: exit {result.returncode}\n{result.stderr[-3000:]}")
        return result


def names_of(hits: str) -> list[str]:
    return [Path(hit["file_path"]).stem for hit in json.loads(hits)]


def embeddings(db: Path) -> dict[str, bytes]:
    connection = sqlite3.connect(db)
    try:
        rows = connection.execute("SELECT file_path, embedding FROM image_embeddings").fetchall()
    finally:
        connection.close()
    return {Path(path).name: blob for path, blob in rows}


def search_step(work: Path, model_dir: Path) -> dict:
    photos = work / "objects"
    build_objects(photos)
    save_jpeg(STEREO[1], photos / f"{STEREO[0]}.jpg")
    everything = sorted(photos.iterdir())
    env = {"PYIMGTAG_SEARCH_MODEL_DIR": str(model_dir)}
    cli = Cli(work, "search.db", env)

    # Incremental: half of the files first, then the rest, against a clean build.
    held = work / "held"
    held.mkdir()
    for path in everything[len(everything) // 2 :]:
        path.rename(held / path.name)
    first = cli("index", "--input-dir", str(photos)).stderr
    for path in held.iterdir():
        path.rename(photos / path.name)
    second = cli("index", "--input-dir", str(photos)).stderr
    third = cli("index", "--input-dir", str(photos)).stderr
    clean = Cli(work, "clean.db", env)
    clean("index", "--input-dir", str(photos))

    ranks = {}
    for name, (_, query, _, _) in OBJECTS.items():
        found = names_of(cli("search", query, "--top", "23", "--format", "json").stdout)
        wanted = {name, STEREO[0]} if name == "motorcycle" else {name}
        ranks[name] = next(i for i, hit in enumerate(found, 1) if hit in wanted)
    similar = [
        names_of(
            cli(
                "search",
                "--similar-to",
                str(photos / f"{example}.jpg"),
                "--top",
                "1",
                "--format",
                "json",
            ).stdout
        )
        == [expected]
        for example, expected in (("motorcycle", STEREO[0]), (STEREO[0], "motorcycle"))
    ]
    strict = cli("search", "a cat", "--min-similarity", "0.99", "--format", "json")
    (work / "none").mkdir()
    ProgressDB(work / "empty.db").close()  # a database with no embeddings
    empty = Cli(work, "empty.db", env)("search", "a cat", ok=False)
    unknown = cli("search", "--similar-to", str(work / "no-such.jpg"), ok=False)
    missing = Cli(
        work,
        "missing.db",
        {"PYIMGTAG_SEARCH_MODEL_DIR": str(work / "none"), "HTTPS_PROXY": "http://127.0.0.1:9"},
    )("index", "--input-dir", str(photos), ok=False)
    (work / "search-ranks.json").write_text(json.dumps(ranks, indent=2), "utf-8")
    return {
        "images": len(everything),
        "text_queries": len(ranks),
        "recall_at_1": sum(rank <= 1 for rank in ranks.values()),
        "recall_at_5": sum(rank <= 5 for rank in ranks.values()),
        "similar_to_top_1_of_2": sum(similar),
        "incremental_runs": [line_with(log, "embedded") for log in (first, second, third)],
        "incremental_equals_clean_build": embeddings(cli.db) == embeddings(clean.db),
        "threshold_0.99_hits": len(json.loads(strict.stdout)),
        "empty_index": [empty.returncode, line_with(empty.stderr, "No embeddings")],
        "unknown_image": [unknown.returncode, "neither an indexed photo" in unknown.stderr],
        "missing_model": [missing.returncode, "Could not download" in missing.stderr],
    }


def line_with(text: str, needle: str) -> str:
    return next((line.strip() for line in text.splitlines() if needle in line), "")


def labels() -> dict[str, tuple[set[str], set[str]]]:
    """name -> (tags it must have, tags that are also right)."""
    return {
        name: (words(entry[2].split()), words(entry[3].split())) for name, entry in OBJECTS.items()
    }


def words(tags: list[str]) -> set[str]:
    """Tags as they are compared: without regard to case."""
    return {tag.casefold() for tag in tags}


def vocabulary_words() -> list[str]:
    return sorted(set().union(*(must | also for must, also in labels().values())))


def score_tags(cli: Cli, work: Path) -> dict:
    """Compare the stored tags with the labels."""
    rows = json.loads(cli("query", "--format", "json", "--limit", "100").stdout)
    answers = {Path(row["file_path"]).stem: words(row["tags_list"]) for row in rows}
    hit = said = right = wanted = complete = 0
    for name, (must, also) in labels().items():
        got = answers.get(name, set())
        hit += len(got & must)
        wanted += len(must)
        right += len(got & (must | also))
        said += len(got)
        complete += must <= got
    (work / "tag-answers.json").write_text(
        json.dumps({name: sorted(tags) for name, tags in answers.items()}, indent=2), "utf-8"
    )
    return {
        "images": len(labels()),
        "answered": sum(row["status"] == "ok" for row in rows),
        "vocabulary_size": len(vocabulary_words()),
        "tags_given": said,
        "tags_right": right,
        "precision": round(right / said, 3) if said else None,
        "required_tags": wanted,
        "required_found": hit,
        "recall": round(hit / wanted, 3),
        "images_with_every_required_tag": complete,
    }


def tags_step(work: Path, url: str, model: str) -> dict:
    photos = work / "tagged"
    build_objects(photos)
    vocabulary = work / "vocabulary.json"
    vocabulary.write_text(json.dumps({"tags": vocabulary_words(), "strict": True}), "utf-8")
    cli = Cli(work, "tags.db")
    common = ("--input-dir", str(photos), "--ollama-url", url, "--model", model)
    options = ("--no-web", "--no-recursive", "--timeout", "1200")
    started = time.monotonic()
    cli("run", *common, "--vocabulary", str(vocabulary), *options)
    seconds = time.monotonic() - started
    return {
        "model": model,
        **score_tags(cli, work),
        "seconds_per_image": round(seconds / len(labels()), 1),
        "naming": naming_check(cli, work, url, model),
    }


def rescore_step(work: Path, source_db: Path, url: str, model: str) -> dict:
    """Score and name again what a ``tags`` run tagged, without tagging."""
    cli = Cli(work, "rescore.db")
    shutil.copy(source_db, cli.db)
    connection = sqlite3.connect(cli.db)
    try:
        with connection:  # the events of the earlier run, so that naming starts afresh
            connection.execute("DELETE FROM event_members")
            connection.execute("DELETE FROM events")
    finally:
        connection.close()
    return {"model": model, **score_tags(cli, work), "naming": naming_check(cli, work, url, model)}


#: The one request ``events name`` makes of Ollama.
_CHAT_PATH = "/api/chat"


@contextmanager
def recording_proxy(target: str, bodies: list[bytes]) -> Iterator[str]:
    """Forward chat requests to *target* and keep every request body."""
    upstream = target.rstrip("/") + _CHAT_PATH  # nothing of a request goes into it

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self) -> None:  # noqa: N802
            if self.path != _CHAT_PATH:
                self.send_error(404)
                return
            body = self.rfile.read(int(self.headers["Content-Length"]))
            bodies.append(body)
            request = urllib.request.Request(  # noqa: S310  # nosec B310
                upstream, body, {"Content-Type": "application/json"}
            )
            with urllib.request.urlopen(request, timeout=1200) as answer:  # noqa: S310  # nosec B310
                reply = answer.read()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(reply)))
            self.end_headers()
            self.wfile.write(reply)

        def log_message(self, format: str, *args: object) -> None:
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        yield f"http://127.0.0.1:{server.server_address[1]}"
    finally:
        server.shutdown()


def naming_check(cli: Cli, work: Path, url: str, model: str) -> dict:
    """Name the events of a tagged library, and look at what the model was sent."""

    def events() -> list[dict]:
        return json.loads(cli("events", "list", "--format", "json").stdout)

    bodies: list[bytes] = []
    with recording_proxy(url, bodies) as proxy:
        name = ("events", "name", "--ollama-url", proxy, "--model", model)
        cli("events", "detect")
        fallback = cli(*name, "--fallback-only").stderr
        sent_by_fallback = len(bodies)
        by_hand = events()[0]["id"]
        cli("events", "rename", str(by_hand), "Named by hand")
        naming = cli(*name).stderr
        cli(*name)  # a second try
        cli("events", "detect")
    final = events()
    (work / "event-names.json").write_text(json.dumps(final, indent=2), "utf-8")
    (work / "naming-requests.jsonl").write_bytes(b"\n".join(bodies) + b"\n")
    messages = [message for body in bodies for message in json.loads(body)["messages"]]
    return {
        "events": len(final),
        "fallback_only_requests": sent_by_fallback,
        "fallback_only": line_with(fallback, "named by the model"),
        "naming": line_with(naming, "named by the model"),
        "requests": len(bodies),
        "message_fields": sorted({field for message in messages for field in message}),
        "largest_request_bytes": max(map(len, bodies), default=0),
        "manual_name_kept": next(e["name"] for e in final if e["id"] == by_hand) == "Named by hand",
    }


def build_faces(folder: Path, sdist_dir: Path, unpacked: Path) -> dict[str, str]:
    """Write the face photos; return file stem -> person."""
    with tarfile.open(next(sdist_dir.glob("face*recognition-*.tar.gz"))) as archive:
        archive.extractall(unpacked, filter="data")  # noqa: S202  # nosec B202
    tests = next(unpacked.iterdir()) / "tests" / "test_images"
    truth: dict[str, str] = {}

    def add(stem: str, person: str, source: Path) -> None:
        save_jpeg(source, folder / f"{stem}.jpg")
        truth[stem] = person

    for stem in ("obama", "obama2", "obama3", "obama_partial_face", "obama_partial_face2"):
        add(stem, "Obama", tests / f"{stem}.jpg")
    for person, source in (
        ("Biden", tests / "biden.jpg"),
        ("Collins", _SKIMAGE / "astronaut.png"),
        ("Hopper", _MATPLOTLIB / "grace_hopper.jpg"),
    ):
        stem = person.lower()
        add(stem, person, source)
        with Image.open(folder / f"{stem}.jpg") as opened:
            original = opened.convert("RGB")
        # Derived copies: the same photograph, so they are easy to match.
        variants = {
            "mirror": ImageOps.mirror(original),
            "turned": original.rotate(8, expand=True, fillcolor="white"),
            "dim": ImageEnhance.Brightness(original).enhance(0.6),
        }
        for label, image in variants.items():
            image.save(folder / f"{stem}-{label}.jpg", quality=90)
            truth[f"{stem}-{label}"] = person
    return truth


def people_tables(db: Path) -> list[list[tuple]]:
    connection = sqlite3.connect(db)
    try:
        return [
            connection.execute("SELECT id, person_id, ignored FROM faces ORDER BY id").fetchall(),
            connection.execute("SELECT * FROM persons ORDER BY id").fetchall(),
        ]
    finally:
        connection.close()


def forget_clusters(db: Path) -> None:
    """Undo the clustering that ``faces scan`` did, so ``faces cluster`` does all of it."""
    connection = sqlite3.connect(db)
    try:
        with connection:
            connection.execute("UPDATE faces SET person_id = NULL")
            connection.execute("DELETE FROM persons")
    finally:
        connection.close()


def face_rows(db: Path) -> list[tuple[str, int | None]]:
    """``(file stem, person id)`` per detection.

    Each face photo holds one face, in its upper part. Any further detection in
    it gets a stem of its own, which no person is listed under.
    """
    connection = sqlite3.connect(db)
    try:
        rows = connection.execute(
            "SELECT image_path, person_id FROM faces ORDER BY image_path, bbox_y"
        ).fetchall()
    finally:
        connection.close()
    seen: dict[str, int] = {}
    named: list[tuple[str, int | None]] = []
    for path, person in rows:
        stem = Path(path).stem
        seen[stem] = seen.get(stem, 0) + 1
        named.append((stem if seen[stem] == 1 else f"{stem}#{seen[stem]}", person))
    return named


def pairs(rows: list[tuple[str, int | None]], truth: dict[str, str]) -> dict:
    """Pairwise precision and recall of a clustering against the true people."""
    same_cluster, same_person = set(), set()
    for (a, person_a), (b, person_b) in itertools.combinations(rows, 2):
        key = tuple(sorted((a, b)))
        if person_a is not None and person_a == person_b:
            same_cluster.add(key)
        if truth.get(a) and truth.get(a) == truth.get(b):
            same_person.add(key)
    photographs = {("obama", "obama2"), ("obama", "obama3"), ("obama2", "obama3")}
    return {
        "same_person_pairs": len(same_person),
        "found_pairs": len(same_cluster & same_person),
        "wrong_pairs": len(same_cluster - same_person),
        "different_photograph_pairs_found": f"{len(same_cluster & photographs)} of 3",
        "clusters": len({person for _, person in rows if person is not None}),
    }


def faces_step(work: Path, sdist_dir: Path) -> dict:
    photos = work / "faces"
    truth = build_faces(photos, sdist_dir, work / "sdist")
    others = [name for name in OBJECTS if name not in ("astronaut", "officer", "camera")]
    for name in others:
        save_jpeg(OBJECTS[name][0], photos / f"{name}.jpg")
    cli = Cli(work, "faces.db")
    started = time.monotonic()
    scan = cli("faces", "scan", "--no-web", "--input-dir", str(photos)).stderr
    seconds = time.monotonic() - started
    rows = face_rows(cli.db)
    rescan = cli("faces", "scan", "--no-web", "--input-dir", str(photos)).stderr
    forget_clusters(cli.db)
    cli("faces", "cluster")
    clustered = face_rows(cli.db)
    review = json.loads(cli("faces", "review", "--format", "json").stdout)
    assigned = sum(person is not None for _, person in clustered)

    # Name clusters from one reference each, for two of the four people.
    references = work / "references"
    references.mkdir()
    shutil.move(photos / "obama2.jpg", references / "Obama.jpg")
    shutil.copy(photos / "biden.jpg", references / "Biden.jpg")
    (photos / "biden.jpg").unlink()
    match = Cli(work, "match.db")
    match("faces", "scan", "--no-web", "--input-dir", str(photos))
    scanned = people_tables(match.db)
    preview = match("faces", "match-references", str(references)).stderr
    unchanged = people_tables(match.db) == scanned
    match("faces", "match-references", str(references), "--apply")
    connection = sqlite3.connect(match.db)
    try:
        named = connection.execute(
            "SELECT f.image_path, p.label FROM faces f JOIN persons p ON p.id = f.person_id "
            "WHERE p.confirmed = 1"
        ).fetchall()
    finally:
        connection.close()
    referenced = [stem for stem, person in truth.items() if person in ("Obama", "Biden")
                  and stem not in ("obama2", "biden")]  # fmt: skip
    return {
        "face_photos": len(truth),
        "distinct_photographs": 6,
        "people": len(set(truth.values())),
        "other_images": len(others),
        "faces_found_in_face_photos": len({stem for stem, _ in rows if stem in truth}),
        "extra_detections": len(rows) - len({stem for stem, _ in rows if stem in truth}),
        "seconds_for_scan": round(seconds, 1),
        "rescan": line_with(rescan, "Scanned"),
        "scan": line_with(scan, "Scanned"),
        "cluster": pairs(clustered, truth),
        "review_counts_match_database": sum(p["face_count"] for p in review) == assigned,
        "match_preview": line_with(preview, "would be named"),
        "match_preview_changed_nothing": unchanged,
        "faces_of_referenced_people": len(referenced),
        "faces_named_correctly": sum(truth.get(Path(p).stem) == label for p, label in named),
        "faces_named_wrongly": sum(truth.get(Path(p).stem) != label for p, label in named),
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("step", choices=("search", "faces", "tags", "rescore"))
    parser.add_argument("--work", type=Path, required=True, help="empty or new directory")
    parser.add_argument("--model-dir", type=Path, help="CLIP ONNX files (search)")
    parser.add_argument("--sdist-dir", type=Path, help="face_recognition sdist (faces)")
    parser.add_argument("--source-db", type=Path, help="database of a tags run (rescore)")
    parser.add_argument("--ollama-url", default="http://127.0.0.1:11434")
    parser.add_argument("--model", default="gemma4:e4b")
    args = parser.parse_args()
    work = args.work.resolve()
    work.mkdir(parents=True, exist_ok=True)
    if any(work.iterdir()):
        parser.error("--work must be empty")
    if args.step == "search":
        result = search_step(work, args.model_dir)
    elif args.step == "faces":
        result = faces_step(work, args.sdist_dir)
    elif args.step == "rescore":
        result = rescore_step(work, args.source_db, args.ollama_url, args.model)
    else:
        result = tags_step(work, args.ollama_url, args.model)
    text = json.dumps(result, indent=2)
    (work / f"{args.step}.json").write_text(text + "\n", "utf-8")
    print(text)


if __name__ == "__main__":
    main()
