#!/bin/bash
set -euo pipefail
umask 077
ulimit -c 0
cd "$(dirname "$0")"
runtime=${OMNI_RUNTIME:?use start.sh}
exec 8>control.lock
flock -w 4 8
exec 9>run.lock
if flock -n 9;then busy=0;else busy=1;fi
case "${1:-}" in
  status)
    if [[ $busy == 0 ]];then echo idle;else echo active;fi
    for f in phase status exit;do if [[ -f "$runtime/$f" ]];then cat "$runtime/$f";fi;done ;;
  webstop)
    [[ "${OMNI_VIEW_ID:-}" =~ ^[0-9a-f]{32}$ ]]
    if [[ $busy == 1 ]]; then
        [[ -f "$runtime/web-owner" && $(cat "$runtime/web-owner") == "$OMNI_VIEW_ID" ]]
        touch STOP
    fi ;;
  miniav)
    [[ $busy == 0 && "${OMNI_VIEW_ID:-}" =~ ^[0-9a-f]{32}$ && -f "$runtime/pulse-$OMNI_VIEW_ID" ]]
    [[ -x ../rocktts/probe && -f ../hci/frontend-s3.json && -x ../bin/engine ]]
    rm -f STOP "$runtime"/{status,phase,exit,results,native_counts,web-owner}
    printf '%s\n' "$OMNI_VIEW_ID" > "$runtime/web-owner"
    setsid -f bash supervise.sh 8>&- </dev/null >/dev/null 2>&1 ;;
  *) exit 2 ;;
esac
