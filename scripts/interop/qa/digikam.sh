# Runs in the reader container. Arguments are NAME=COMPATIBLE, one per catalog.
# COMPATIBLE is true to pair photo.jpg with photo.xmp, or false for photo.jpg.xmp.
# The photos of a catalog are in /photos/NAME. Everything that digiKam writes is
# new and lives in /tmp, including the copy of the photos.
set -u
export LANG=C.UTF-8 QT_QPA_PLATFORM=xcb XDG_RUNTIME_DIR=/tmp/run DISPLAY=:9
# The container is the sandbox: it has no network and no privileges, so the
# embedded browser of digiKam cannot create one of its own.
export QTWEBENGINE_DISABLE_SANDBOX=1
mkdir -p -m 700 "$XDG_RUNTIME_DIR"
mkdir -m 1777 /tmp/.X11-unix
Xvfb :9 -screen 0 1600x1000x24 > /results/xvfb.log 2>&1 &
sleep 2
openbox > /dev/null 2>&1 &

# Wait until a query returns something, for at most 90 seconds.
wait_for() {
  tries=0
  until [ -n "$(sqlite3 -readonly "$db" "$1" 2>/dev/null)" ]; do
    tries=$((tries + 1))
    [ "$tries" -lt 90 ] || return 1
    sleep 1
  done
}
start() {
  digikam --database-directory "$dir/db" >> "/results/$name.import.log" 2>&1 &
  app=$!
}

dpkg-query -W -f 'digiKam ${Version}\n' digikam > /results/version.txt
for setting in "$@"; do
  name=${setting%%=*}
  dir=/tmp/catalogs/$name
  db=$dir/db/digikam4.db
  export HOME=$dir/home
  mkdir -p "$HOME/.config" "$dir/db"
  cp -R "/photos/$name" "$dir/photos"
  # A configuration with a version and an album group skips the first-run assistant.
  cat > "$HOME/.config/digikamrc" <<RC
[General Settings]
Version=8.6.0
[Album Settings]
Show Folder Tree View Items Count=true
[Database Settings]
Database Type=QSQLITE
Database Name=$dir/db/
Database Name Thumbnails=$dir/db/
Database Name Face=$dir/db/
Database Name Similarity=$dir/db/
Internal Database Server=false
[Metadata Settings]
Use XMP Sidecar For Reading=true
Use Compatible File Name=${setting#*=}
RC
  started=$(date +%s)
  # The first start creates the database. It cannot add a collection without
  # the settings dialog, so the album is added here and the second start scans it.
  start
  code=0
  wait_for "SELECT value FROM Settings WHERE keyword = 'DBVersion'" || code=1
  sleep 3
  kill "$app"
  wait "$app" 2>/dev/null
  sqlite3 "$db" "DELETE FROM Settings WHERE keyword = 'Scanned'; INSERT INTO AlbumRoots (label, status, type, identifier, specificPath, caseSensitivity) VALUES ('fixture', 0, 1, 'volumeid:?path=$dir/photos', '/', 0);" || code=1
  start
  wait_for "SELECT value FROM Settings WHERE keyword = 'Scanned'" || code=1
  sleep 3
  import -window root "/results/$name.png"
  kill "$app"
  wait "$app" 2>/dev/null
  printf '%s\t%s\t%s\t%s\n' "$name" "${setting#*=}" "$code" "$(($(date +%s) - started))" >> /results/catalogs.tsv
  python3 /read-digikam.py "$db" "/expected/$name.json" "/results/$name.json" > "/results/$name.txt" 2>&1
done
exit 0
