#!/bin/zsh
set -eu
umask 077
cd "${0:A:h}"
source ./host.zsh
exec python3 - "$PWD" "${1:-$PWD/../pyimgtag}" <<'PY'
from datetime import datetime
import hashlib
from pathlib import Path
import os, shutil, subprocess, sys, tempfile
root, repo = (Path(arg).resolve() for arg in sys.argv[1:])
def git(*args):
    return subprocess.check_output(["git", "-C", str(repo), *args])
if Path(os.fsdecode(git("rev-parse", "--show-toplevel")).strip()) != repo:
    sys.exit("Pass the root of the local pyimgtag worktree")
if not (repo / "src/pyimgtag/exif_writer.py").is_file() or repo in root.parents:
    sys.exit("Expected a pyimgtag checkout separate from this VM directory")
snapshot = root / "qa/project"
previous = root / "history" / datetime.now().strftime("%Y%m%d-%H%M%S-%f")
if snapshot.is_symlink() or previous.parent.is_symlink():
    sys.exit("Refusing to replace a linked snapshot")
files = sorted(set(git("ls-files", "-z").split(b"\0")) - {b""})
manifest = [f'HEAD {git("rev-parse", "HEAD").decode().strip()}',
            f'Local time {datetime.now().astimezone().isoformat()}']
with tempfile.TemporaryDirectory(dir=root) as tmp:
    stage = Path(tmp) / "project"
    stage.mkdir()
    for relative in files:
        rel = Path(os.fsdecode(relative))
        src = repo / rel
        if rel.is_absolute() or ".." in rel.parts or src.resolve() != src:
            sys.exit(f"Unexpected snapshot path or symlink: {rel}")
        if not src.is_file():
            continue
        if any(part in {".git",".ssh",".aws",".kube",".venv","build"} for part in rel.parts):
            continue
        if rel.name.startswith(".env") or rel.suffix in {".pem",".p12",".key"}:
            continue
        dst = stage / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, dst)
        manifest.append(f"{hashlib.sha256(dst.read_bytes()).hexdigest()}  {rel}")
    if snapshot.exists():
        previous.parent.mkdir(exist_ok=True)
        snapshot.rename(previous)
    stage.rename(snapshot)
(root / "snapshot.txt").write_text("\n".join(manifest) + "\n", encoding="utf-8")
print(f"Staged {len(manifest)-2} project files from {repo}")
print("Local modifications to tracked files included. Untracked files excluded.")
PY
