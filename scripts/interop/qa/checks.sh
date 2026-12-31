set -eu
mkdir -p /results
cd /check
{
  python --version
  exiftool -ver
  uname -sm
  cat /etc/os-release
} > /results/versions.txt
check() {
  name="$1"
  shift
  if "$@" > "/results/$name.log" 2>&1; then
    echo "$name PASS" | tee -a /results/status.txt
  else
    echo "$name FAIL" | tee -a /results/status.txt
    tail -20 "/results/$name.log"
  fi
}
check fixture python -m pyimgtag.interop_fixture --out-dir /results/photos
check metadata exiftool -G1 -j -XMP-lr:HierarchicalSubject -XMP-digiKam:TagsList -XMP-dc:Subject -IPTC:Keywords -XMP:Rating -XMP:Description /results/photos/*.jpg /results/photos/*.xmp
check focus python -m pytest -n 2 -q --disable-socket tests/test_hierarchy.py tests/test_interop_fixture.py tests/test_exif_writer.py tests/test_exiftool.py tests/test_run_write_reporting.py
check lint ruff check .
check format ruff format --check --diff .
check mypy python -m mypy src/pyimgtag
check bandit python -m bandit -r src/pyimgtag/ -c pyproject.toml
check full python -m pytest -n 4 -q -rs --tb=short
