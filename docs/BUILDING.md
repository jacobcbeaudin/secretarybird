# Building

Building requires Apple silicon, macOS 14 or later, and [pixi](https://pixi.sh). Pixi installs Python 3.12 and
the locked dependencies.

Keep the checkout path to 236 characters or fewer. Conda's Python is built with a 255-character install
prefix, and the environment is created at `<checkout>/.pixi/envs/default`, so a longer path makes
`pixi install` fail with "target prefix cannot be longer than the placeholder prefix". To check, run this
in the checkout:

```sh
[ ${#PWD} -le 236 ] && echo "path OK" || echo "path too long: clone to a shorter path"
```

```sh
pixi install --locked
pixi run check      # prints one line per check, then CHECK PASS or CHECK FAIL
pixi run dictate    # runs the terminal tool; press Ctrl-C to stop
pixi run test       # unit tests; doesn't load the model
pixi run pill-demo  # shows the pill in every state, without a microphone, model or key
pixi run demo       # shows one page of the main window with fake data
```

`scripts/` contains the report, dictionary gate and sound cue tools. The first lines of each file explain how to
run it.

The terminal tool uses your terminal app's permissions. It doesn't download the model. Instead it uses the app's
copy, or a Hugging Face cache at the pinned revision
(`hf download mlx-community/parakeet-tdt-0.6b-v2 --revision <revision>`, with the revision from
`src/secretarybird/assets/model.toml`). It reads the encryption key but can't create it, so open the app once
first. When macOS asks whether python3.12 may read the encryption key, click Allow, not Always Allow. Always
Allow would let every Python script read it.

## Local app

The local app runs the Python code from a worktree named `secretarybird-app` next to the main checkout. Code
changes there take effect without a rebuild.

```sh
git worktree add --detach ../secretarybird-app main
cd ../secretarybird-app && pixi install --locked
pixi run build-app    # run only from the app worktree; installs ~/Applications/Secretarybird.app
pixi run update-app   # quit the app first
```

`update-app` checks the worktree out at `main`. It reinstalls the environment (`pixi reinstall --locked`) only if
`pixi.lock` changed, and it rebuilds the app only if `pyproject.toml` or a file under `packaging/` changed. If a
step fails, it checks the worktree out at the old commit again. If the environment had already been reinstalled
by then, it also reinstalls the environment from the old `pixi.lock`. If that reinstall fails as well, it prints
"The env no longer matches the checked-out code. Run update-app again before opening Secretarybird."

Before the first build, create a code-signing certificate so macOS keeps the app's permissions across rebuilds.
In Keychain Access, choose Certificate Assistant > Create a Certificate, name it `Secretarybird Local`, and
choose Self Signed Root and Code Signing.

Anyone who can write to the app worktree can run code with the app's permissions and encryption key, so keep it
writable only by you.

## Release

```sh
pixi run build-release -- --identity <name or -> --out <dir> [--keychain <path>] [--notarize-profile <profile>]
```

This builds a self-contained, signed `Secretarybird.app` and `Secretarybird-<version>.dmg` for macOS 14 or later
from `src/secretarybird` at `HEAD`. It refuses to run if there are uncommitted changes. With a Developer ID and
`--notarize-profile`, it also notarizes and staples.

- Don't put `--out` in an iCloud-synced folder such as Desktop or Documents. iCloud adds extended attributes that
  codesign rejects.
- `--identity -` makes an ad-hoc build, for testing only.
- macOS ties permissions to `RELEASE_BUNDLE_ID` in `build_release.sh`. Set it before the first release and never
  change it.
- `SECRETARYBIRD_BUNDLE_TESTS=1 pixi run pytest tests/test_release_build.py` builds a test bundle and checks it.
- Before a release, run `SECRETARYBIRD_BUNDLE_TESTS=1 pixi run test -k smoke`. It builds an ad-hoc test bundle
  and runs `secretarybird check` through its launcher with a temporary HOME, covering the model, a dictation with
  fake inputs and an encrypted history. It doesn't test the microphone or permissions, and it's skipped if the
  pinned model isn't in the Hugging Face cache. `build-release` doesn't run it.
- Test a release on a second Mac or in a new user account, because it shares the local build's data, settings
  and log.

## Developer ID signing

Keep the Developer ID key and notary password in a separate keychain, not the login keychain.

```sh
K=~/Library/Keychains/secretarybird-signing.keychain-db
ID="Developer ID Application: <Name> (<TEAMID>)"

security create-keychain "$K"
security set-keychain-settings -lut 3600 "$K"   # lock after an hour idle and on sleep

# developer-id.p12 is the certificate and key, exported from Keychain Access
security import developer-id.p12 -k "$K" -T /usr/bin/codesign
security set-key-partition-list -S apple-tool:,apple:,codesign: -s "$K"
# afterwards, delete the .p12 and the copy in the login keychain
security find-identity -v -p codesigning "$K"

# use an app-specific password from account.apple.com
xcrun notarytool store-credentials secretarybird-notary --apple-id <apple id> --team-id <TEAMID> --keychain "$K"

pixi run build-release -- --identity "$ID" --keychain "$K" --out <dir> --notarize-profile secretarybird-notary
```

The build unlocks the keychain when it starts and locks it when it finishes. If notarization returns Invalid,
the build prints the notary log.
