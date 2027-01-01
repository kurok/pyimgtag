# Runs in the reader container. Arguments are NAME=FLAG, one per catalog, where
# an empty FLAG keeps darktable's default. /photos is read-only, and every
# catalog, cache and configuration is new and lives in /tmp.
set -u
export HOME=/tmp/home
mkdir -p "$HOME"
key=plugins/lighttable/metadata/description_flag
darktable-cli --version > /results/version.txt
for setting in "$@"; do
  name=${setting%%=*}
  flag=${setting#*=}
  dir=/tmp/catalogs/$name
  mkdir -p "$dir/config" "$dir/cache" "$dir/export"
  set --
  [ -z "$flag" ] || set -- --conf "$key=$flag"
  started=$(date +%s)
  xvfb-run -a darktable-cli /photos "$dir/export" --core --disable-opencl --library "$dir/library.db" --configdir "$dir/config" --cachedir "$dir/cache" "$@" > "/results/$name.import.log" 2>&1
  code=$?
  # Without --conf darktable saves the default that it used.
  [ -n "$flag" ] || flag="default, $(sed -n "s|^$key=||p" "$dir/config/darktablerc")"
  printf '%s\t%s\t%s\t%s\n' "$name" "$flag" "$code" "$(($(date +%s) - started))" >> /results/catalogs.tsv
  python /read-darktable.py "$dir/library.db" "$dir/config/data.db" /expected.json "/results/$name.json" > "/results/$name.txt" 2>&1
done
exit 0
