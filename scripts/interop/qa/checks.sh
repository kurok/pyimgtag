# Runs in the suite container. The source in /check is read-only; only /results
# and /tmp can be written. Every check runs, whatever the earlier ones did.
set -u
export HOME=/tmp/home PYIMGTAG_NO_UPDATE_CHECK=1 PYTHONPATH=/check/src PYTHONUNBUFFERED=1
export PYTHONPYCACHEPREFIX=/tmp/pycache RUFF_NO_CACHE=true OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1
mkdir -p "$HOME"
cd /check
{
  python --version
  echo "ExifTool $(exiftool -ver)"
  ffmpeg -version | head -n 1
  uname -sm
  . /etc/os-release && echo "$PRETTY_NAME"
} > /results/versions.txt
python -m pip freeze > /results/pip-freeze.txt
check() {
  name=$1
  shift
  started=$(date +%s)
  "$@" > "/results/$name.log" 2>&1
  code=$?
  printf '%s\t%s\t%s\n' "$name" "$code" "$(($(date +%s) - started))" >> /results/checks.tsv
  [ "$code" = 0 ] || { echo "$name exited with $code"; tail -20 "/results/$name.log"; }
}
check fixture python -m pyimgtag.interop_fixture --out-dir /results/photos
# A dump to read. tests/test_interop_fixture.py compares these fields.
check metadata exiftool -G1 -j -XMP-lr:HierarchicalSubject -XMP-digiKam:TagsList -XMP-dc:Subject -IPTC:Keywords -XMP:Rating -XMP:Description /results/photos/*.jpg /results/photos/*.xmp
check focus python -m pytest -p no:cacheprovider -n 2 -q --disable-socket --junitxml=/results/focus.xml tests/test_hierarchy.py tests/test_interop_fixture.py tests/test_exif_writer.py tests/test_exiftool.py tests/test_run_write_reporting.py
check lint ruff check .
check format ruff format --check --diff .
check mypy python -m mypy --cache-dir=/tmp/mypy src/pyimgtag
check bandit python -m bandit -r src/pyimgtag/ -c pyproject.toml
export PYIMGTAG_WORKFLOW_REPORT=/results/workflows.json
check full python -m pytest -p no:cacheprovider -n 4 -q -rs --tb=short --junitxml=/results/full.xml
exit 0
