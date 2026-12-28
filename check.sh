#!/bin/bash
set -euo pipefail
cd "$(dirname "$0")"
umask 077
ulimit -c 0
export PYTHONNOUSERSITE=1 OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=4 LC_ALL=C.UTF-8
unset LD_PRELOAD NETWORK_SOCKET_DEVICES
check_runtime(){
    [[ $(uname -m) == aarch64 ]]
    for exe in bin/engine bin/vision_stream models/audio/sage_apm app/video36;do
        test -x "$exe" || { echo "Missing $exe";exit 1; }
        libs=$(LD_LIBRARY_PATH=/usr/lib ldd "$exe")
        if grep -q 'not found' <<<"$libs"; then grep 'not found' <<<"$libs";exit 1;fi
    done
    for bdf in "${MINIAV_FIRST:-0002:21:00.0}" "${MINIAV_SECOND:-0004:41:00.0}";do
        [[ -e /sys/bus/pci/devices/$bdf/driver ]] || { echo "Check PCIe device $bdf"; exit 1; }
    done
    test -f models/audio/assets/mel_filters.f32
    for name in llm/MiniCPMo45-llm_seg{0,1}.weight vision/resample/resample.weight audio/models/stream.weight;do test -s "models/$name";done
    (cd app; python3 -B -c 'import live, duplex, model, numpy, PIL;print("Python imports OK")')
}
case "${1:-}" in
    --verify) sha256sum --quiet -c checksums/model.sha256; sha256sum --quiet -c checksums/runtime.sha256; echo 'Payload verified' ;;
    --audio) check_runtime; test -x rocktts/probe; test -f hci/frontend-s3.json; python3 -B app/audio_check.py ;;
    '')
        check_runtime
        for exe in taskset amixer aplay unshare gst-inspect-1.0;do command -v "$exe" >/dev/null;done
        python3 -B -c "import gi; gi.require_version('GstWebRTC','1.0'); gi.require_version('GstSdp','1.0'); from gi.repository import GstWebRTC,GstSdp"
        temp=$(mktemp -d)
        trap 'rm -rf -- "$temp"' EXIT
        export GST_PLUGIN_PATH="$PWD/app/gst" GST_REGISTRY="$temp/gst.bin"
        for element in nicesrc nicesink webrtcbin mpph264enc rtph264pay h264parse;do
            gst-inspect-1.0 "$element" >/dev/null
        done
        test -c /dev/video62
        grep -q rockchiprk730 /proc/asound/card0/id
        echo 'Board preflight passed. No camera or audio streams were opened.'
        if [[ ! -f hci/frontend-s3.json || ! -x rocktts/probe ]];then echo 'Local audio SDKs pending. The file input example is available.';fi ;;
    *) exit 2 ;;
esac
