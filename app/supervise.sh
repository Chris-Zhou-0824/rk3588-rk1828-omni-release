#!/bin/bash
set -uo pipefail
flock -n 9 || exit 2
export OMNI_DEMO=live OMNI_NATIVE=1
taskset -c 4-7 python3 -Bu live.py 9>&- 2>&1 | python3 -Bu metrics27.py collect miniav 9>&-
rc=$?
echo "exit=$rc" > "$OMNI_RUNTIME/exit"
exit "$rc"
