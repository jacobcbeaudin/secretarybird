#!/bin/bash
# Build the release DMG. It holds a self-contained Secretarybird.app that is signed with the hardened runtime,
# audited, and optionally notarized. docs/BUILDING.md explains the steps.
#
#   pixi run build-release -- --identity <name or -> --out <dir> [--keychain <path>] [--notarize-profile <profile>]
#                             [--dmg-format ULMO|ULFO|UDZO] [--dev [--python-arg <arg>]...]
#
#   --identity          Codesigning identity ("Developer ID Application: Name (TEAMID)"), or - for ad-hoc signing.
#   --keychain          Signing keychain. The script unlocks it at the start (asking in the terminal) and locks it
#                       at the end.
#   --out               Folder that receives Secretarybird.app and Secretarybird-<version>.dmg.
#   --notarize-profile  notarytool keychain profile. With it, the script notarizes and staples the app, then the DMG.
#   --dmg-format        hdiutil format. ULMO (lzma) gives the smallest image and ULFO (lzfse) the fastest.
#   --dev               Make a test build with no Dock icon, no alert, and the log written to <out>. Each
#                       --python-arg replaces the default Python arguments.
#
# The bundle ships src/secretarybird as it is committed at HEAD.
set -euo pipefail

APP_NAME=Secretarybird
RELEASE_BUNDLE_ID=com.jacobbeaudin.secretarybird
DEV_BUNDLE_ID=local.secretarybird.releasedev
ADHOC_IDENTITY=-
MIN_MACOS=14.0  # The mlx wheels that pixi resolves target macOS 14.
ARCH=arm64
PYTHON=python3.12
RELEASE_LOG='~/Library/Logs/Secretarybird/secretarybird.log'  # The launcher expands ~.
DEV_LOG_NAME=secretarybird.log
DEFAULT_PYTHON_ARGS=(-P -m secretarybird app)  # -P keeps the home folder off sys.path.
DEFAULT_DMG_FORMAT=ULMO
READ_ME="Read Me.txt"
SIGN_JOBS=8
SIGN_BATCH=16
NOTARY_ACCEPTED=Accepted
REPLACED_SIGNATURE=': replacing existing signature$'
REFUSED_OUT_DIRS=("$HOME/Applications" /Applications)
LSREGISTER=/System/Library/Frameworks/CoreServices.framework/Frameworks/LaunchServices.framework/Support/lsregister
EX_USAGE=64  # Exit codes from sysexits.h.
EX_SOFTWARE=70
EX_CONFIG=78

here=$(cd "$(dirname "$0")" && pwd -P)
repo=$(cd "$here/../.." && pwd -P)
source_env="$repo/.pixi/envs/default"
source_python="$source_env/bin/$PYTHON"

fail() {
    echo "build_release.sh: $1" >&2
    exit "${2:-1}"
}

[[ ${1:-} != -- ]] || shift  # `pixi run build-release -- ...` passes the separator through, so drop it.
identity=
out_dir=
keychain=
profile=
dmg_format=$DEFAULT_DMG_FORMAT
dev=false
python_args=()
while [[ $# -gt 0 ]]; do
    case $1 in
        --identity | --out | --keychain | --notarize-profile | --dmg-format | --python-arg)
            [[ $# -ge 2 ]] || fail "$1 needs a value" "$EX_USAGE"
            case $1 in
                --identity) identity=$2 ;;
                --out) out_dir=$2 ;;
                --keychain) keychain=$2 ;;
                --notarize-profile) profile=$2 ;;
                --dmg-format) dmg_format=$2 ;;
                --python-arg) python_args+=("$2") ;;
            esac
            shift 2
            ;;
        --dev) dev=true; shift ;;
        *) fail "unknown argument: $1" "$EX_USAGE" ;;
    esac
done
[[ -n $identity ]] || fail "--identity is required (a codesigning identity, or - for ad-hoc)" "$EX_USAGE"
[[ -n $out_dir ]] || fail "--out is required" "$EX_USAGE"
[[ ${#python_args[@]} -eq 0 ]] || $dev || fail "--python-arg is for --dev builds only" "$EX_USAGE"
[[ ${#python_args[@]} -gt 0 ]] || python_args=("${DEFAULT_PYTHON_ARGS[@]}")
adhoc=false
[[ $identity != "$ADHOC_IDENTITY" ]] || adhoc=true
[[ -z $profile ]] || ! $adhoc || fail "notarization needs a Developer ID identity, not ad-hoc" "$EX_USAGE"
[[ -z $keychain ]] || ! $adhoc || fail "an ad-hoc build signs with no keychain" "$EX_USAGE"
[[ -z $keychain || -f $keychain ]] || fail "no keychain at $keychain" "$EX_CONFIG"
[[ -x $source_python ]] || fail "no env at $source_env: run pixi install" "$EX_CONFIG"
keychain_args=()
[[ -z $keychain ]] || keychain_args=(--keychain "$keychain")
if [[ -n $keychain ]]; then
    trap '/usr/bin/security lock-keychain "$keychain"' EXIT
    /usr/bin/security unlock-keychain "$keychain" || fail "the keychain $keychain did not unlock" "$EX_CONFIG"
fi
if ! $adhoc; then
    /usr/bin/security find-identity -v -p codesigning ${keychain:+"$keychain"} | /usr/bin/grep -qF "\"$identity\"" ||
        fail "no valid codesigning identity named \"$identity\" (security find-identity -v -p codesigning)" "$EX_CONFIG"
fi

mkdir -p "$out_dir"
out_dir=$(cd "$out_dir" && pwd -P)
for refused in "${REFUSED_OUT_DIRS[@]}"; do
    [[ $out_dir != "$(cd "$refused" 2>/dev/null && pwd -P)" ]] || fail "the build never writes into $refused"
done

version=$(sed -n 's/^version = "\(.*\)"$/\1/p' "$repo/pyproject.toml" | head -n 1)
[[ -n $version ]] || fail "no version in pyproject.toml"
commit=$(git -C "$repo" rev-parse --short HEAD)
$dev || [[ -z $(git -C "$repo" status --porcelain --untracked-files=no) ]] || fail "uncommitted changes: a release is HEAD as committed"
if $dev; then
    bundle_id=$DEV_BUNDLE_ID
    log_path="$out_dir/$DEV_LOG_NAME"
    ui_element=true
    no_alert=true
else
    bundle_id=$RELEASE_BUNDLE_ID
    log_path=$RELEASE_LOG
    ui_element=false
    no_alert=false
fi
entitlements="$here/entitlements.plist"
timestamp=--timestamp
if $adhoc; then
    entitlements="$here/entitlements-adhoc.plist"
    timestamp=--timestamp=none
fi

stage=$(mktemp -d "$out_dir/.build.XXXXXX")
trap 'rm -rf "$stage"; [[ -z $keychain ]] || /usr/bin/security lock-keychain "$keychain"' EXIT
app="$stage/$APP_NAME.app"
res="$app/Contents/Resources"
py="$res/python"
site="$py/lib/$PYTHON/site-packages"
mkdir -p "$app/Contents/MacOS" "$res"

echo "== launcher, icon"
/usr/bin/swiftc -O -target "$ARCH-apple-macos$MIN_MACOS" -o "$app/Contents/MacOS/$APP_NAME" "$repo/packaging/launcher.swift"
icon_svg="$repo/packaging/icon/master.svg"
"$repo/packaging/make_icns.sh" "$icon_svg" "$res/AppIcon.icns"

echo "== the runtime-only env"
"${PIXI_EXE:-pixi}" install --locked --manifest-path "$repo/pyproject.toml"  # --locked skips a new solve.
/usr/bin/ditto "$source_env" "$py"
"$source_python" -I "$here/bundle.py" prune "$py" "$here/runtime.toml"
git -C "$repo" archive --format=tar HEAD src/secretarybird | tar -x -C "$stage"
mv "$stage/src/secretarybird" "$site/secretarybird"
# Compile unchecked-hash bytecode so that Python never writes into the sealed bundle.
"$source_python" -I -m compileall -q -j 0 --invalidation-mode unchecked-hash "$py/lib/$PYTHON" >/dev/null
"$source_python" -I "$here/notices.py" "$res" "$source_env" "$version" "$commit"

echo "== Info.plist"
plist="$app/Contents/Info.plist"
cp "$repo/packaging/Info.plist.in" "$plist"
/usr/bin/plutil -replace CFBundleIdentifier -string "$bundle_id" "$plist"
/usr/bin/plutil -replace CFBundleShortVersionString -string "$version" "$plist"
# Updaters compare CFBundleVersion as a number, so the commit goes in SBSourceCommit instead.
/usr/bin/plutil -replace CFBundleVersion -string "$version" "$plist"
/usr/bin/plutil -replace LSMinimumSystemVersion -string "$MIN_MACOS" "$plist"
/usr/bin/plutil -replace LSUIElement -bool "$ui_element" "$plist"
/usr/bin/plutil -replace SBLogPath -string "$log_path" "$plist"
/usr/bin/plutil -replace SBNoAlert -bool "$no_alert" "$plist"
/usr/bin/plutil -remove SBRepoPath "$plist"  # This bundle holds its own copy of the source.
/usr/bin/plutil -insert SBSourceCommit -string "$commit" "$plist"
/usr/bin/plutil -replace SBPythonArgs -array "$plist"
for arg in "${python_args[@]}"; do
    /usr/bin/plutil -insert SBPythonArgs -string "$arg" -append "$plist"
done
/usr/bin/plutil -lint -s "$plist"
! /usr/bin/grep -q '@[A-Z_]*@' "$plist" || fail "a placeholder is left in Info.plist"

echo "== load paths"
"$source_python" -I "$here/bundle.py" fix-rpaths "$res"
"$source_python" -I "$here/bundle.py" audit "$app" "$MIN_MACOS" \
    || fail "the bundle loads code from outside itself or needs a newer macOS: run pixi reinstall --locked" "$EX_SOFTWARE"

echo "== signing ($identity)"
/usr/bin/xattr -cr "$app"
/bin/chmod -R go-w "$app"  # Conda leaves 664 and 775, which in /Applications let another admin rewrite libpython.
# Sign inside-out: first each Mach-O in Resources, then the app with its entitlements and seal.
{
    "$source_python" -I "$here/bundle.py" machos "$res" |
        xargs -0 -P "$SIGN_JOBS" -n "$SIGN_BATCH" /usr/bin/codesign --force --sign "$identity" "$timestamp" \
            ${keychain_args[@]+"${keychain_args[@]}"} --options runtime
    /usr/bin/codesign --force --sign "$identity" "$timestamp" ${keychain_args[@]+"${keychain_args[@]}"} \
        --options runtime --entitlements "$entitlements" "$app"
} 2> >(/usr/bin/grep -v -e "$REPLACED_SIGNATURE" -e "^$" >&2 || true)
/usr/bin/codesign --verify --deep --strict "$app"

notarize() {  # <file>
    local result="$stage/notary.json" status id
    /usr/bin/xcrun notarytool submit "$1" --keychain-profile "$profile" ${keychain_args[@]+"${keychain_args[@]}"} \
        --wait --output-format json >"$result"
    status=$(/usr/bin/plutil -extract status raw -o - "$result")
    id=$(/usr/bin/plutil -extract id raw -o - "$result")
    if [[ $status != "$NOTARY_ACCEPTED" ]]; then
        /usr/bin/xcrun notarytool log "$id" --keychain-profile "$profile" ${keychain_args[@]+"${keychain_args[@]}"} >&2 ||
            true
        fail "notarization of $(basename "$1") ended $status (submission $id)"
    fi
}

dest="$out_dir/$APP_NAME.app"
[[ ! -d $dest ]] || "$LSREGISTER" -u "$dest" 2>/dev/null || true
rm -rf "$dest"
mv "$app" "$dest"
if [[ -n $profile ]]; then
    echo "== notarizing the app"
    /usr/bin/ditto -c -k --keepParent "$dest" "$stage/$APP_NAME.zip"
    notarize "$stage/$APP_NAME.zip"
    /usr/bin/xcrun stapler staple "$dest"
    /usr/bin/xcrun stapler validate "$dest"
fi

echo "== DMG ($dmg_format)"
dmg="$out_dir/$APP_NAME-$version.dmg"
volume="$stage/volume"
mkdir "$volume"
/usr/bin/ditto "$dest" "$volume/$APP_NAME.app"
ln -s /Applications "$volume/Applications"
cp "$here/$READ_ME" "$volume/$READ_ME"
rm -f "$dmg"
/usr/bin/hdiutil create -quiet -volname "$APP_NAME" -srcfolder "$volume" -fs APFS -format "$dmg_format" -ov "$dmg"
/usr/bin/codesign --force --sign "$identity" "$timestamp" ${keychain_args[@]+"${keychain_args[@]}"} "$dmg"
if [[ -n $profile ]]; then
    echo "== notarizing the DMG"
    notarize "$dmg"
    /usr/bin/xcrun stapler staple "$dmg"
    /usr/bin/xcrun stapler validate "$dmg"
    /usr/sbin/spctl -a -t open --context context:primary-signature -vv "$dmg"
    /usr/sbin/spctl -a -t exec -vv "$dest"
fi

echo "built $dest ($(du -sh "$dest" | cut -f1), $bundle_id, signed by $identity)"
echo "built $dmg ($(du -h "$dmg" | cut -f1), $dmg_format)"
