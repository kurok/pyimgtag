#!/bin/zsh
# Start the dedicated Tart VM and run the Linux checks in Docker Desktop's Linux VM.
# Exits with the code of run-linux.py after the guest has shut down.
set -eu
# A failure in this script is not a test result.
trap 'exit 2' ZERR
umask 077
cd "${0:A:h}"
source ./host.zsh
export TART_HOME="$PWD/tart" TART_NO_AUTO_PRUNE=1
[[ -f qa/project/pyproject.toml ]] || { echo "Run Refresh.command with the checkout path first."; exit 2; }
TART=/opt/homebrew/bin/tart
[[ -x "$TART" ]] || TART=$(command -v tart)
DOCKER="$HOME/.docker/bin/docker"
[[ -x "$DOCKER" ]] || DOCKER=$(command -v docker)
VM=pyimgtag-357
stamp=$(date +%Y%m%d-%H%M%S)
run=$(mktemp -d "$PWD/logs/$stamp-XXXXXX")
cp snapshot.txt "$run/snapshot.txt"
echo "Local logs and results in $run"
"$TART" get "$VM" --format json > "$run/guest.json"
if ! grep -Eq '"Running" *: *true' "$run/guest.json"; then
  if ! "$TART" set "$VM" --disk-size 100 > "$run/resize.log" 2>&1; then
    echo 'Tart kept its current disk size.'
    cat "$run/resize.log"
  fi
  "$TART" get "$VM"
  "$TART" run --no-audio --no-clipboard --no-usb-accessories --dir="pyimgtag:$PWD/share:ro" "$VM" > "$run/tart.log" 2>&1 &
  vm_pid=$!
  echo "Tart will open a separate macOS desktop. No home directory is shared."
else
  echo "Using the already running pyimgtag VM."
fi
(
  echo 'Checking the VM guest agent.'
  for n in {1..40}; do
    if "$TART" exec "$VM" /usr/bin/sw_vers > "$run/guest-version.txt" 2> "$run/guest-agent.log"; then
      "$TART" exec "$VM" /bin/df -h / > "$run/guest-disk.txt" 2>&1 || true
      echo 'macOS guest online.'
      break
    fi
    sleep 3
  done
) &
probe=$!
linux=0
DOCKER="$DOCKER" python3 run-linux.py --run-dir "$run" || linux=$?
wait "$probe" || true
if [[ -n "${vm_pid:-}" ]]; then
  echo 'Leave this window open until the VM shuts down.'
  wait "$vm_pid" || cat "$run/tart.log"
fi
exit "$linux"
