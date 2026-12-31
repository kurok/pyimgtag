#!/bin/zsh
# Local, guest-only photo check. Never run on the host.
set -eu
umask 077
share="${0:A:h}"
[[ "$share" == "/Volumes/My Shared Files/pyimgtag" ]] || { echo 'Run from the read-only Tart share in the guest.'; exit 1; }
(cd "$share/updated" && /usr/bin/shasum -a 256 -c "$share/control/input.sha256") || { echo 'Regenerate fixture controls with Prepare-controls.py on the host.'; exit 1; }
previous=""
for folder in "$HOME"/Desktop/pyimgtag.*(/Nom); do
  [[ -s "$folder/report.txt" && -x "$folder/darktable.app/Contents/MacOS/darktable-cli" ]] || continue
  previous=$folder
  break
done
work=$(mktemp -d "$HOME/Desktop/pyimgtag.XXXXXX")
echo "$work"
cd "$work"
mkdir photos config out cache viewer
cp "$share"/updated/pyimgtag* photos/
cp "$share"/updated/pyimgtag* viewer/
cp "$share"/control/{matched-iptc,no-iptc}.jpg photos/
cp "$share"/control/baseline.jpg photos/baseline.jpg
cp "$share"/updated/pyimgtag-interop-sidecar.jpg photos/untagged.jpg
cp "$share"/updated/pyimgtag-interop-sidecar.jpg photos/extended.jpg
cp "$share"/updated/pyimgtag-interop-sidecar.xmp photos/extended.jpg.xmp
cd photos
/usr/bin/shasum -a 256 * > ../before.txt
cd ..
echo 'Copying darktable into this guest...'
if [[ -s "$share/apps/darktable.tar" ]]; then
  /usr/bin/tar -xf "$share/apps/darktable.tar" > copy.log 2>&1 || { tail copy.log; exit 1; }
elif [[ -n "$previous" ]]; then
  /bin/cp -cR "$previous/darktable.app" .
else
  echo 'Stage the darktable archive with Prepare-apps.command on the host.'
  exit 1
fi
offline=(/usr/bin/sandbox-exec -p '(version 1) (allow default) (deny network*)')
tool="$work/darktable.app/Contents/MacOS/darktable-cli"
"${offline[@]}" "$tool" --version > version.log 2>&1 || { tail version.log; exit 1; }
head -n 1 version.log
"${offline[@]}" "$tool" "$work/photos" "$work/out" --core --disable-opencl --library "$work/config/library.db" --configdir "$work/config" --cachedir "$work/cache" --conf plugins/lighttable/metadata/description_flag=4 > import.log 2>&1 || { tail -10 import.log; exit 1; }
cd photos
/usr/bin/shasum -a 256 -c ../before.txt > ../checksums.log
cd ..
/usr/bin/sqlite3 -readonly config/library.db < "$share/Report.sql" > report.txt
cat report.txt
echo 'Input checksums OK. Captions enabled with description_flag=4.'
if [[ ! -s "$share/apps/Bridge.tar" ]]; then
  echo 'No new Bridge archive. Bridge.command can reuse an earlier verified guest copy.'
  exit 0
fi
app='Adobe Bridge 2027.app'
/usr/bin/tar -xf "$share/apps/Bridge.tar" > bridge-copy.log 2>&1 || { tail bridge-copy.log; exit 1; }
/usr/bin/codesign --verify --verbose=1 "$work/$app" > bridge-signature.log 2>&1 || { tail bridge-signature.log; exit 1; }
echo "Bridge verified. Use Bridge.command inside the guest for the offline check."
