#!/bin/zsh
# Re-run the Linux suite without booting a new Mac or touching other containers.
set -eu
umask 077
cd "${0:A:h}"
source ./host.zsh
DOCKER="$HOME/.docker/bin/docker"
[[ -x "$DOCKER" ]] || DOCKER=$(command -v docker)
"$DOCKER" --context desktop-linux info --format 'Testing in {{.Name}}, {{.OperatingSystem}}'
./Refresh.command "${1:-$PWD/../pyimgtag}"
run=$(mktemp -d "$PWD/logs/$(date +%Y%m%d-%H%M%S)-XXXXXX")
cp snapshot.txt "$run/snapshot.txt"
echo "Results in $run"
if ! "$DOCKER" --context desktop-linux build --progress=plain --no-cache-filter check --output "type=local,dest=$run/linux" ./qa > "$run/build.log" 2>&1; then
  tail -30 "$run/build.log"
  exit 1
fi
cat "$run/linux/status.txt"
tail -1 "$run/linux/full.log"
if ! grep -qx 'fixture PASS' "$run/linux/status.txt"; then
  cat "$run/linux/fixture.log"
  exit 1
fi
cp "$run"/linux/photos/pyimgtag-interop-* share/updated/
if ! "$DOCKER" --context desktop-linux build --progress=plain --no-cache-filter check -f qa/Photos.dockerfile --build-context "photos=$run/linux/photos" --output "type=local,dest=$run/import" ./qa > "$run/photos-build.log" 2>&1; then
  tail -30 "$run/photos-build.log"
  exit 1
fi
echo "darktable $(cat "$run/import/darktable.status")"
grep -qx PASS "$run/import/darktable.status"
[[ $(grep -c ' PASS$' "$run/linux/status.txt") = 8 ]]
if grep -q ' FAIL$' "$run/linux/status.txt"; then
  exit 1
fi
echo 'Linux checks passed.'
