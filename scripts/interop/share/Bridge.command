#!/bin/zsh
# Run in the guest only. Restrict direct networking for this application process.
set -eu
umask 077
[[ "${0:A:h}" == "/Volumes/My Shared Files/pyimgtag" ]] || exit 1
app='Adobe Bridge 2027.app'
found=0
for work in "$HOME"/Desktop/pyimgtag.*(/Nom); do
  [[ -f "$work/bridge-signature.log" && -d "$work/$app" && -s "$work/report.txt" ]] || continue
  found=1
  break
done
(( found )) || { echo 'Run Verify.command in the guest first.'; exit 1; }
cd "$work"
echo "$work"
for f in "${0:A:h}"/updated/pyimgtag-interop-*; do
  cmp "$f" "$work/viewer/$f:t" || { echo 'Guest viewer inputs differ from updated. Restage the Bridge archive and rerun Verify.command.'; exit 1; }
done
/usr/bin/codesign --verify --verbose=1 "$work/$app"
cd photos
/usr/bin/shasum -a 256 -c ../before.txt > ../recheck.log
cd ..
[[ -x /usr/bin/sandbox-exec ]] || { echo 'Cannot run the offline Bridge check in this guest.'; exit 1; }
echo "Launching Bridge with network access denied for this process. Use $work/viewer."
/usr/bin/sandbox-exec -p '(version 1) (allow default) (deny network*)' "$work/$app/Contents/MacOS/Adobe Bridge 2027" "$work/viewer" > bridge-launch.log 2>&1 || { tail -8 bridge-launch.log; exit 1; }
echo "Bridge process ended. See bridge-launch.log."
