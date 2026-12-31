set -eu
d=/tmp/dt
mkdir -p "$d/config" "$d/input" "$d/export" "$d/cache" "$d/home"
cp /results/photos/* "$d/input/"
export HOME="$d/home"
darktable-cli --version
xvfb-run -a darktable-cli "$d/input" "$d/export" --core --disable-opencl --library "$d/library.db" --configdir "$d/config" --cachedir "$d/cache"
python /read-darktable.py
