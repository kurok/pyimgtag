#!/bin/zsh
# Run the Linux checks without booting a Mac or touching other containers.
# Linux.command [CHECKOUT [run-linux.py options]]   or   Linux.command --status [CHECKOUT]
set -eu
# A failure in this script is not a test result: 2, or 3 for --status.
failure=2
[[ "${1:-}" != --status ]] || failure=3
trap 'exit $failure' ZERR
umask 077
cd "${0:A:h}"
source ./host.zsh
if [[ "${1:-}" == --status ]]; then
  exec python3 run-linux.py --status "${2:-$PWD/../pyimgtag}"
fi
DOCKER="$HOME/.docker/bin/docker"
[[ -x "$DOCKER" ]] || DOCKER=$(command -v docker)
export DOCKER
"$DOCKER" --context desktop-linux info --format 'Testing in {{.Name}}, {{.OperatingSystem}}'
./Refresh.command "${1:-$PWD/../pyimgtag}"
(( $# )) && shift
exec python3 run-linux.py "$@"
