#!/bin/bash
# Build AppIcon.icns from an SVG master with sips and iconutil, without Xcode.
# Usage: packaging/make_icns.sh <master.svg> <out.icns>
set -euo pipefail

MASTER_PX=1024
POINT_SIZES=(16 32 128 256 512)
RETINA_SCALE=2
USAGE_ARGS=2
EX_USAGE=64  # sysexits.h

if [[ $# -ne $USAGE_ARGS ]]; then
    echo "usage: $0 <master.svg> <out.icns>" >&2
    exit "$EX_USAGE"
fi
svg=$1
out=$2
work=$(mktemp -d "${TMPDIR:-/tmp}/secretarybird-icon.XXXXXX")
trap 'rm -rf "$work"' EXIT

# sips exits 0 even when it cannot read its input, so check that it wrote a file.
/usr/bin/sips -s format png -z "$MASTER_PX" "$MASTER_PX" "$svg" --out "$work/master.png" >/dev/null 2>&1 || true
if [[ ! -s "$work/master.png" ]]; then
    echo "$0: sips could not render $svg" >&2
    exit 1
fi
mkdir "$work/AppIcon.iconset"
for s in "${POINT_SIZES[@]}"; do
    /usr/bin/sips -z "$s" "$s" "$work/master.png" --out "$work/AppIcon.iconset/icon_${s}x${s}.png" >/dev/null
    r=$((s * RETINA_SCALE))
    /usr/bin/sips -z "$r" "$r" "$work/master.png" --out "$work/AppIcon.iconset/icon_${s}x${s}@2x.png" >/dev/null
done
/usr/bin/iconutil -c icns "$work/AppIcon.iconset" -o "$out"
