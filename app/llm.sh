#!/bin/bash
set -euo pipefail
cd "$(dirname "$0")/.."
[[ "$1" == mini && "$(uname -m)" == aarch64 ]]
unset LD_PRELOAD NETWORK_SOCKET_DEVICES C40_SINGLE C40_EARLY C40_SPLIT C40_FULL C40_SHIFT C40_ZERO C40_LATE C40_LONG
export LC_ALL=C LD_LIBRARY_PATH=/usr/lib C28_PROFILE=mini C40_BRIDGE=1 C41_STORAGE=internal C46_CLOSE=1
base="$PWD/models/llm/MiniCPMo45-llm"
exec 3>&1 1>&2
exec ./bin/engine --model "${base}_seg0.rknn" --weight "${base}_seg0.weight" \
  --vocab "$base.tokenizer.gguf" --embed "$base.embed.bin" --stage-count 2 \
  --core-mask 0xff --ctx-size 4096 --bucket-size 128 \
  --device-id "${MINIAV_FIRST:-0002:21:00.0}#${MINIAV_SECOND:-0004:41:00.0}" --prompt '@console' --predict 1
