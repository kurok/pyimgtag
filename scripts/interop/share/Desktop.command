#!/bin/zsh
# Compare the interactive application with darktable-cli on a new, private catalog.
set -eu
umask 077
share="${0:A:h}"
[[ "$share" == "/Volumes/My Shared Files/pyimgtag" ]] || exit 1
found=0
for work in "$HOME"/Desktop/pyimgtag.*(/Nom); do
  [[ -x "$work/darktable.app/Contents/MacOS/darktable" && -s "$work/report.txt" ]] || continue
  found=1
  break
done
(( found )) || { echo 'Run Verify.command first.'; exit 1; }
cd "$work/photos"
/usr/bin/shasum -a 256 -c ../before.txt > ../desktop-inputs.log
target=$(mktemp -d "$work/desktop.XXXXXX")
cd "$target"
mkdir photos config cache
cp "$work/photos/"*.{jpg,xmp} photos/
echo "$target"
echo 'Close the darktable window after import to read the database.'
/usr/bin/sandbox-exec -p '(version 1) (allow default) (deny network*)' "$work/darktable.app/Contents/MacOS/darktable" --disable-opencl --library "$target/config/library.db" --configdir "$target/config" --cachedir "$target/cache" --conf write_sidecar_files=never --conf plugins/lighttable/metadata/description_flag=4 "$target/photos" > import.log 2>&1 || { tail -12 import.log; exit 1; }
/usr/bin/sqlite3 -readonly config/library.db < "$share/Report.sql" > report.txt
cat report.txt
cd photos
/usr/bin/shasum -a 256 -c "$work/before.txt" > ../checksums.log
echo 'Input checksums OK.'
