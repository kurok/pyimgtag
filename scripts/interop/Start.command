#!/bin/zsh
# Start the dedicated Tart VM. Build and run tests only inside Docker Desktop's Linux VM.
set -eu
umask 077
cd "${0:A:h}"
source ./host.zsh
export TART_HOME="$PWD/tart" TART_NO_AUTO_PRUNE=1
[[ -f qa/project/pyproject.toml ]] || { echo "Run Refresh.command with the checkout path first."; exit 1; }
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
echo "Building the Linux test environment. Only dependency installation has network access."
if "$DOCKER" --context desktop-linux build --progress=plain --output "type=local,dest=$run/linux" ./qa > "$run/build.log" 2>&1; then
  cat "$run/linux/status.txt"
  if grep -q '^fixture PASS$' "$run/linux/status.txt"; then
    cp "$run"/linux/photos/pyimgtag-interop-* share/updated/
    echo 'New fixtures are available in the guest under My Shared Files/pyimgtag/updated.'
    "$DOCKER" --context desktop-linux build --progress=plain -f qa/Photos.dockerfile --build-context "photos=$run/linux/photos" --output "type=local,dest=$run/import" ./qa > "$run/photos-build.log" 2>&1 && cat "$run/import/darktable.status" || tail -20 "$run/photos-build.log"
  fi
else
  tail -20 "$run/build.log"
fi
wait "$probe" || true
if [[ -n "${vm_pid:-}" ]]; then
  echo 'Leave this window open until the VM shuts down.'
  wait "$vm_pid" || cat "$run/tart.log"
fi
