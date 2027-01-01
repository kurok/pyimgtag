"""Import the seven control photos into fresh darktable and digiKam catalogs.

Usage, after a Linux.command run in the same private directory:

    python3 run-controls.py

It makes the controls with Prepare-controls.py and expects the seven names, the
seven paths, four stars and the caption from every tagged one. So the known
differences are listed, and the exit codes are those of run-linux.py: 0 all
equal, 1 a reader differs, 2 the run broke. Reports go to reader-logs/.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import traceback
from datetime import datetime
from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path

ROOT = Path(__file__).resolve().parent
spec = spec_from_file_location("run_linux", ROOT / "run-linux.py")
assert spec and spec.loader
linux = module_from_spec(spec)
spec.loader.exec_module(linux)

linux.HARNESS = (
    *linux.HARNESS,
    *("run-controls.py", "Prepare-controls.py", "qa/Digikam.dockerfile"),
    *("qa/digikam.sh", "qa/read-digikam.py"),
)
EMBEDDED, BARE, SIDECAR = (
    f"updated/pyimgtag-interop-{name}" for name in ("embedded.jpg", "sidecar.jpg", "sidecar.xmp")
)
#: File in the catalog -> file below share/.
CONTROLS = {
    "pyimgtag-interop-embedded.jpg": EMBEDDED,
    "pyimgtag-interop-sidecar.jpg": BARE,
    "pyimgtag-interop-sidecar.xmp": SIDECAR,
    "matched-iptc.jpg": "control/matched-iptc.jpg",
    "no-iptc.jpg": "control/no-iptc.jpg",
    "baseline.jpg": "control/baseline.jpg",
    "extended.jpg": BARE,
    "extended.jpg.xmp": SIDECAR,
    "untagged.jpg": BARE,
}
#: digiKam gives a byte-identical copy the data of the first one that it saw, so
#: the three copies of the bare JPEG need a catalog each.
#: Catalog -> (photo.xmp instead of photo.jpg.xmp, files)
DIGIKAM = {
    "standard": ("true", [n for n in CONTROLS if not n.startswith(("extended", "untagged"))]),
    "extended": ("false", ["extended.jpg", "extended.jpg.xmp"]),
    "untagged": ("true", ["untagged.jpg"]),
}
DARKTABLE = {"default": "", "caption": "4"}


def manifest(files: list[str], full: dict, untagged_rating: int | None) -> dict:
    bare = {"paths": [], "subjects": [], "rating": untagged_rating, "caption": None}
    photos = [name for name in files if name.endswith(".jpg")]
    return {"files": {n: bare if n == "untagged.jpg" else full for n in photos}}


class Controls(linux.Run):
    """The reader half of a Linux run, with more photos and a second reader."""

    def stages(self) -> None:
        self.describe_source()
        subprocess.run([sys.executable, str(ROOT / "Prepare-controls.py")], check=True)
        full = json.loads(self.expected.read_text("utf-8"))["files"][Path(EMBEDDED).name]
        catalogs = {"darktable": list(CONTROLS), **{n: files for n, (_, files) in DIGIKAM.items()}}
        photos, expected = self.dir / "photos", self.dir / "expected"
        expected.mkdir()
        for catalog, files in catalogs.items():
            (photos / catalog).mkdir(parents=True)
            for name in files:
                shutil.copy2(ROOT / "share" / CONTROLS[name], photos / catalog / name)
            # darktable gives every new photo one star.
            rows = manifest(files, full, 1 if catalog == "darktable" else None)
            linux.save(expected / f"{catalog}.json", rows)
        before = linux.hashes(photos)
        self.report["fixtures"] = self.normalized["fixtures"] = before
        self.normalized["readers"] = {}
        qa = ROOT / "qa"
        common = {"/read-darktable.py": qa / "read-darktable.py"}
        self.read(
            "readers",
            "qa/Photos.dockerfile",
            {
                **common,
                "/photos": photos / "darktable",
                "/expected.json": expected / "darktable.json",
                "/darktable.sh": qa / "darktable.sh",
            },
            ["/darktable.sh", *(f"{name}={flag}" for name, flag in DARKTABLE.items())],
        )
        self.read(
            "digikam",
            "qa/Digikam.dockerfile",
            {
                **common,
                "/photos": photos,
                "/expected": expected,
                "/digikam.sh": qa / "digikam.sh",
                "/read-digikam.py": qa / "read-digikam.py",
            },
            ["/digikam.sh", *(f"{name}={pairs}" for name, (pairs, _) in DIGIKAM.items())],
        )
        if linux.hashes(photos) != before:
            self.problems.append("the input photos changed while a reader used them")

    def read(self, name: str, dockerfile: str, mounts: dict, command: list[str]) -> None:
        """Run one reader, then print and record every catalog."""
        self.container(name, dockerfile, mounts, "sh", *command)
        results = self.dir / name
        if not results.is_dir():
            return
        version_file = results / "version.txt"
        lines = version_file.read_text("utf-8").splitlines() if version_file.is_file() else []
        version = lines[0].strip() if lines else f"{name} (unknown version)"
        self.report["versions"][name] = version
        rows = linux.table(results / "catalogs.tsv")
        catalogs = self.normalized["readers"][name] = {"version": version}
        for setting in command[1:]:
            catalog = setting.split("=")[0]
            found = results / f"{catalog}.json"
            if catalog not in rows or not found.is_file():
                self.problems.append(f"{version}, {catalog} catalog left no result")
                continue
            if rows[catalog][1] != "0":
                self.problems.append(f"{version}, {catalog} catalog: the import failed")
            catalogs[catalog] = json.loads(found.read_text("utf-8"))
            for file in catalogs[catalog]["files"]:
                if file["differences"]:
                    fields = ", ".join(sorted(file["differences"]))
                    self.differences.append(
                        f"{version}, {catalog} catalog: {file['file']} differs in {fields}"
                    )
            print(f"\n{version}, {catalog} catalog ({rows[catalog][0]})")
            print((results / f"{catalog}.txt").read_text("utf-8"), end="")


def main() -> int:
    try:
        os.umask(0o077)
        logs = ROOT / "reader-logs"
        logs.mkdir(exist_ok=True)
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S-%f-")
        directory = Path(tempfile.mkdtemp(prefix=stamp, dir=logs))
        return Controls(directory, ROOT / "qa/expected.json").execute()
    except Exception:  # Python would exit with 1, which means "a result differs"
        traceback.print_exc()
        return 2


if __name__ == "__main__":
    sys.exit(main())
