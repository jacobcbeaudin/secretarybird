# Building

Needs Apple silicon, macOS 14 or later, and [pixi](https://pixi.sh). Pixi installs Python 3.12 and the
locked dependencies.

Clone to a path of at most 236 characters. Conda's Python is built with a 255-character install prefix,
and the environment lives at `<checkout>/.pixi/envs/default`; from a longer path `pixi install` fails with
"target prefix cannot be longer than the placeholder prefix". Check from the checkout:

```sh
[ ${#PWD} -le 236 ] && echo "path OK" || echo "checkout path too long for conda's Python: clone to a shorter path"
```

```sh
pixi install --locked
pixi run check      # one line per check, then CHECK PASS or CHECK FAIL
pixi run dictate    # the terminal tool; Ctrl-C stops it
pixi run test       # unit tests, no model
pixi run pill-demo  # the pill in every state, no microphone, model or key
pixi run demo       # one page of the main window on stand-ins
```

`scripts/` holds the report, the dictionary gate and the cue tools; each file's first lines say how to run it.

The terminal tool uses the terminal app's grants. It does not download the model: it uses the app's
copy, or a Hugging Face cache at the pinned revision
(`hf download mlx-community/parakeet-tdt-0.6b-v2 --revision <revision>`, revision in
`src/secretarybird/assets/model.toml`). It reads the encryption key but does not make it: open the app once first.
macOS asks whether python3.12 may read the encryption key. Click Allow, never Always Allow: Always Allow lets
every script that Python runs read it.

## Local app

The local app runs the Python in a worktree named `secretarybird-app` beside the main checkout. A code
change there needs no rebuild.

```sh
git worktree add --detach ../secretarybird-app main
cd ../secretarybird-app && pixi install --locked
pixi run build-app    # only from the app worktree; installs ~/Applications/Secretarybird.app
pixi run update-app   # quit the app first; rebuilds only when pixi.lock, pyproject.toml or packaging/ changed
```

Before the first build, make a code-signing certificate so the grants survive rebuilds: Keychain Access >
Certificate Assistant > Create a Certificate, name `Secretarybird Local`, Self Signed Root, Code Signing.

Anyone who can write the app worktree runs code with the app's grants and key. Keep it writable only by you.

## Release

```sh
pixi run build-release -- --identity <name or -> --out <dir> [--keychain <path>] [--notarize-profile <profile>]
```

Makes a self-contained, signed `Secretarybird.app` and `Secretarybird-<version>.dmg` for macOS 14 or
later, from `src/secretarybird` at `HEAD`; it refuses a tree with uncommitted changes. With a Developer ID and `--notarize-profile` it also notarizes
and staples.

- `--out` must not be in an iCloud-synced folder such as Desktop or Documents: iCloud adds extended
  attributes that codesign rejects.
- `--identity -` is an ad-hoc build, for testing only.
- Grants are keyed on `RELEASE_BUNDLE_ID` in `build_release.sh`. Set it before the first release and never change it.
- `SECRETARYBIRD_BUNDLE_TESTS=1 pixi run pytest tests/test_release_build.py` builds and checks a test bundle.
- Before a release, run `SECRETARYBIRD_BUNDLE_TESTS=1 pixi run test -k smoke`. It builds an ad-hoc test bundle and
  runs `secretarybird check` through its launcher, with a throwaway HOME: the model, a dictation on stand-ins
  and an encrypted history. The microphone and permissions steps are not run. It skips if the pinned model is
  not in the Hugging Face cache. `build-release` does not run it.
- Test a release on a second Mac or a new user account: it shares the local build's data, settings and log.

## Developer ID signing

Keep the Developer ID key and notary password in their own keychain, not the login keychain.

```sh
K=~/Library/Keychains/secretarybird-signing.keychain-db
ID="Developer ID Application: <Name> (<TEAMID>)"

security create-keychain "$K"
security set-keychain-settings -lut 3600 "$K"   # lock after an hour idle and at sleep

# developer-id.p12: the certificate and key, exported from Keychain Access
security import developer-id.p12 -k "$K" -T /usr/bin/codesign
security set-key-partition-list -S apple-tool:,apple:,codesign: -s "$K"
# then delete the .p12 and the copy in the login keychain
security find-identity -v -p codesigning "$K"

# app-specific password from account.apple.com
xcrun notarytool store-credentials secretarybird-notary --apple-id <apple id> --team-id <TEAMID> --keychain "$K"

pixi run build-release -- --identity "$ID" --keychain "$K" --out <dir> --notarize-profile secretarybird-notary
```

The build unlocks the keychain at the start and locks it at the end. An Invalid submission prints the
notary log.
