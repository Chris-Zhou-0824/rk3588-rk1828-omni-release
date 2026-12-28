#!/bin/bash
set -euo pipefail
umask 077
ulimit -c 0
cd "$(dirname "$0")"
export OMNI_RUNTIME="/dev/shm/miniav-$UID"
ensure_private_dir() {
    if ! mkdir -m 700 "$1" 2>/dev/null; then
        [[ -d "$1" && ! -L "$1" && $(stat -c %u:%a "$1") == "$UID:700" ]] || {
            echo "Unsafe runtime directory: $1" >&2; exit 1;
        }
    fi
}
ensure_private_dir "$OMNI_RUNTIME"
export OMNI_C41=1 OMNI_QUICK=1 OMNI_EARLY=1 OMNI_ADAPTIVE=1
export OMP_NUM_THREADS=4 OPENBLAS_NUM_THREADS=1 PYTHONNOUSERSITE=1 LC_ALL=C.UTF-8
unset LD_PRELOAD NETWORK_SOCKET_DEVICES OMNI_VIEW_ID OMNI_VOICE45
case "${1:-}" in
    status) exec bash app/control.sh status ;;
    stop)
        test -s "$OMNI_RUNTIME/web.pid" || { echo 'Already stopped'; exit 0; }
        pid=$(cat "$OMNI_RUNTIME/web.pid")
        [[ "$pid" =~ ^[1-9][0-9]*$ && "$(readlink -f "/proc/$pid/cwd")" == "$PWD" ]]
        grep -zFxq app/web.py "/proc/$pid/cmdline"
        kill -TERM "$pid"; exit 0 ;;
    example) shift; exec taskset -c 4-7 python3 -Bu app/example.py "$@" ;;
esac
if [[ " $* " != *" --video-test "* && " $* " != *" --help "* ]];then
    if [[ ! -x rocktts/probe || ! -f hci/frontend-s3.json ]];then
        echo 'Configure customer-provided audio SDKs first. File mode: bash start.sh example --help' >&2
        exit 2
    fi
    [[ -x bin/engine && -x bin/vision_stream && -x models/audio/sage_apm && -x app/video36 ]] || { echo 'Install runtime and model resources first.' >&2; exit 2; }
fi
# video36 and the GStreamer bridge share a fixed Unix socket directory.
ensure_private_dir /dev/shm/omni-c27
exec python3 -Bu app/web.py "$@"
