#!/bin/bash
# Install the external archives into a new, writable checkout. Never fetch data.
set -euo pipefail
umask 077
[[ $# == 1 ]] || { echo "Usage: bash install.sh /path/to/release-files" >&2;exit 2; }
files=$(realpath -e "$1")
cd "$(dirname "$0")"
base=$PWD
[[ $(uname -m) == aarch64 ]] || { echo 'Expected 64-bit ARM Linux.' >&2;exit 1; }
exec 8>.install.lock
flock -n 8
for name in models bin app/video36 app/libc5.so app/librk730_clock.so app/gst;do
    if [[ -e "$name" || -L "$name" ]];then echo "Refusing to overwrite $name. Use a fresh checkout." >&2;exit 2;fi
done
[[ $(df -Pk . | awk 'END{print $4}') -gt 7700000 ]] || { echo 'Allow at least 8 GiB free after downloading.' >&2;exit 1; }
echo "Checking six archives..."
(cd "$files"; sha256sum -c "$base/checksums/SHA256SUMS")
stage=$(mktemp -d "$PWD/.install.XXXXXXXX")
trap 'rm -rf -- "$stage"' EXIT
cat "$files"/minicpmo45-rknn.tar.part0{0,1,2,3,4} | tar -xf - -C "$stage" --no-same-owner
tar -xzf "$files/miniav-rk3588-arm64.tar.gz" -C "$stage" --no-same-owner
(
    cd "$stage"
    cmp model.sha256 "$base/checksums/model.sha256"
    cmp runtime.sha256 "$base/checksums/runtime.sha256"
    sha256sum --quiet -c model.sha256
    sha256sum --quiet -c runtime.sha256
    chmod 755 bin/engine bin/vision_stream models/audio/sage_apm app/video36
)
for name in models bin app/video36 app/libc5.so app/librk730_clock.so app/gst;do
    mv -T -- "$stage/$name" "$name"
done
echo 'Model and board binaries installed. Run bash check.sh, then configure the optional licensed audio components.'
