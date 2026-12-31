#!/bin/zsh
# Host only. Stage application bundles from local installations, with internal links intact.
set -eu
umask 077
cd "${0:A:h}"
source ./host.zsh
[[ -d tart/vms ]] || { echo "Create the local Tart guest first."; exit 1; }
temp=$(mktemp -d "$PWD/share/apps/build.XXXXXX")
trap '/bin/rm -f "$temp/darktable.tar" "$temp/Bridge.tar"; rmdir "$temp"' EXIT
/usr/bin/tar -cf "$temp/darktable.tar" -C /Applications darktable.app
mv "$temp/darktable.tar" share/apps/
if [[ "${1:-}" == --with-bridge ]]; then
  /usr/bin/tar -cf "$temp/Bridge.tar" -C "/Applications/Adobe Bridge 2027" "Adobe Bridge 2027.app"
  mv "$temp/Bridge.tar" share/apps/
fi
echo 'Ready to run Verify.command inside the guest.'
