#!/bin/zsh
# Isolate darktable's description import setting in separate temporary catalogs.
set -eu
umask 077
share="${0:A:h}"
[[ "$share" == "/Volumes/My Shared Files/pyimgtag" ]] || exit 1
found=0
for work in "$HOME"/Desktop/pyimgtag.*(/Nom); do
  [[ -x "$work/darktable.app/Contents/MacOS/darktable-cli" && -s "$work/report.txt" ]] || continue
  found=1
  break
done
(( found )) || { echo 'Run Verify.command first.'; exit 1; }
cd "$work/photos"
/usr/bin/shasum -a 256 -c ../before.txt > ../caption-inputs.log
target=$(mktemp -d "$work/description.XXXXXX")
echo "$target"
key=plugins/lighttable/metadata/description_flag
for cfg in "$work/config/darktablerc" "$work"/desktop.*/config/darktablerc(N); do
  [[ -f "$cfg" ]] || continue
  echo "$cfg"
  grep -E 'description_flag|import_apply_metadata' "$cfg" || true
done
for flag in defaults 4 1 2 8; do
  mkdir "$target/$flag"
  cd "$target/$flag"
  mkdir photos config out cache
  cp "$work"/photos/*.{jpg,xmp} photos/
  opts=()
  if [[ "$flag" != defaults ]]; then
    opts=(--conf "$key=$flag")
  fi
  /usr/bin/sandbox-exec -p '(version 1) (allow default) (deny network*)' "$work/darktable.app/Contents/MacOS/darktable-cli" "$PWD/photos" "$PWD/out" --core --disable-opencl --library "$PWD/config/library.db" --configdir "$PWD/config" --cachedir "$PWD/cache" "${opts[@]}" > import.log 2>&1 || { tail -10 import.log; exit 1; }
  /usr/bin/sqlite3 -readonly config/library.db < "$share/Report.sql" > report.txt
  (cd photos && /usr/bin/shasum -a 256 -c "$work/before.txt") > checksums.log
  echo "description_flag=$flag"
  awk '/^embedded|^sidecar|^matched-iptc/ {print $1,"stars",$2,"paths",$3,"flat",$4,"caption",$7}' report.txt
done
echo 'All catalog runs completed. Input checksums OK.'
