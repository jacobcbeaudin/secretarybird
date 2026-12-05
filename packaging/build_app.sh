#!/bin/bash
# Build Secretarybird.app, a signed launcher that points at the repo's pixi env, so a Python change needs no rebuild.
#
#   pixi run build-app
#       Local build. It runs only from ../secretarybird-app, is signed by $SECRETARYBIRD_SIGN_IDENTITY
#       and is installed to ~/Applications.
#   pixi run build-app --dev <out dir> [--repo-path <path>] [-- <python args>...]
#       Ad-hoc signed dev build in <out dir>. It has no Dock icon, shows no alert and is never installed.
set -euo pipefail

APP_NAME=Secretarybird
LOCAL_BUNDLE_ID=local.secretarybird
DEV_BUNDLE_ID=local.secretarybird.dev
DEFAULT_SIGN_IDENTITY="Secretarybird Local"
ADHOC_IDENTITY=-
INSTALL_DIR="$HOME/Applications"
LOCAL_LOG="$HOME/Library/Logs/Secretarybird/secretarybird.log"
DEV_LOG_NAME=secretarybird.log
DEFAULT_PYTHON_ARGS=(-P -s -m secretarybird app)  # -P keeps the repo root off sys.path and -s skips the user site.
MIN_MACOS=14.0
PYTHON_DYLIB=.pixi/envs/default/lib/libpython3.12.dylib  # Must match PYTHON in the launcher.
EX_USAGE=64  # Exit codes from sysexits.h.
EX_CONFIG=78

here=$(cd "$(dirname "$0")" && pwd -P)
repo=$(cd "$here/.." && pwd -P)
APP_WORKTREE="$(dirname "$repo")/secretarybird-app"

fail() {
    echo "build_app.sh: $1" >&2
    exit "${2:-1}"
}

dev=false
custom=false  # Set when --repo-path or python args are given.
out_dir=
repo_path=$repo
python_args=("${DEFAULT_PYTHON_ARGS[@]}")
while [[ $# -gt 0 ]]; do
    case $1 in
        --dev)
            [[ $# -ge 2 ]] || fail "--dev needs an output folder" "$EX_USAGE"
            dev=true
            out_dir=$2
            shift 2
            ;;
        --repo-path)
            [[ $# -ge 2 ]] || fail "--repo-path needs a path" "$EX_USAGE"
            repo_path=$2
            custom=true
            shift 2
            ;;
        --)
            shift
            python_args=("$@")
            [[ ${#python_args[@]} -gt 0 ]] || fail "-- needs at least one python arg" "$EX_USAGE"
            custom=true
            break
            ;;
        *) fail "unknown argument: $1" "$EX_USAGE" ;;
    esac
done

if $dev; then
    mkdir -p "$out_dir"
    out_dir=$(cd "$out_dir" && pwd -P)
    for refused in "$INSTALL_DIR" /Applications; do
        [[ $out_dir != "$(cd "$refused" 2>/dev/null && pwd -P)" ]] || fail "a dev build never goes to $refused"
    done
    bundle_id=$DEV_BUNDLE_ID
    identity=$ADHOC_IDENTITY
    log_path="$out_dir/$DEV_LOG_NAME"
    ui_element=true
    no_alert=true
else
    ! $custom || fail "--repo-path and python args are for --dev builds only" "$EX_USAGE"
    app_worktree=$(cd "$APP_WORKTREE" 2>/dev/null && pwd -P) || fail "no app worktree at $APP_WORKTREE" "$EX_CONFIG"
    [[ $repo == "$app_worktree" ]] || fail "the local build runs only from $APP_WORKTREE, not $repo" "$EX_CONFIG"
    [[ -f "$repo/$PYTHON_DYLIB" ]] || fail "no $PYTHON_DYLIB in $repo: run pixi install there" "$EX_CONFIG"
    bundle_id=$LOCAL_BUNDLE_ID
    identity=${SECRETARYBIRD_SIGN_IDENTITY:-$DEFAULT_SIGN_IDENTITY}
    log_path=$LOCAL_LOG
    ui_element=false
    no_alert=false
fi

icon_svg="$repo/packaging/icon/master.svg"
[[ -f $icon_svg ]] || icon_svg="$repo/tests/fixtures/icon.svg"
version=$(sed -n 's/^version = "\(.*\)"$/\1/p' "$repo/pyproject.toml" | head -n 1)
[[ -n $version ]] || fail "no version in pyproject.toml"

stage=$(mktemp -d "${TMPDIR:-/tmp}/secretarybird-build.XXXXXX")
trap 'rm -rf "$stage"' EXIT
app="$stage/$APP_NAME.app"
mkdir -p "$app/Contents/MacOS" "$app/Contents/Resources"

/usr/bin/swiftc -O -target "arm64-apple-macos$MIN_MACOS" -o "$app/Contents/MacOS/$APP_NAME" "$here/launcher.swift"
"$here/make_icns.sh" "$icon_svg" "$app/Contents/Resources/AppIcon.icns"

plist="$app/Contents/Info.plist"
cp "$here/Info.plist.in" "$plist"
/usr/bin/plutil -replace CFBundleIdentifier -string "$bundle_id" "$plist"
/usr/bin/plutil -replace CFBundleShortVersionString -string "$version" "$plist"
/usr/bin/plutil -replace CFBundleVersion -string "$version" "$plist"
/usr/bin/plutil -replace LSMinimumSystemVersion -string "$MIN_MACOS" "$plist"
/usr/bin/plutil -replace LSUIElement -bool "$ui_element" "$plist"
/usr/bin/plutil -replace SBRepoPath -string "$repo_path" "$plist"
/usr/bin/plutil -replace SBLogPath -string "$log_path" "$plist"
/usr/bin/plutil -replace SBNoAlert -bool "$no_alert" "$plist"
/usr/bin/plutil -replace SBPythonArgs -array "$plist"
for arg in "${python_args[@]}"; do
    /usr/bin/plutil -insert SBPythonArgs -string "$arg" -append "$plist"
done
/usr/bin/plutil -lint -s "$plist"
! /usr/bin/grep -q '@[A-Z_]*@' "$plist" || fail "a placeholder is left in Info.plist"

# Sign without the hardened runtime, because the launcher loads the env's libpython, which someone else signed.
/usr/bin/xattr -cr "$app"
/usr/bin/codesign --force --sign "$identity" "$app"
/usr/bin/codesign --verify --strict "$app"

if $dev; then
    dest="$out_dir/$APP_NAME.app"
else
    mkdir -p "$INSTALL_DIR"
    dest="$INSTALL_DIR/$APP_NAME.app"
fi
rm -rf "$dest"
mv "$app" "$dest"
echo "built $dest ($bundle_id, signed by $identity)"
