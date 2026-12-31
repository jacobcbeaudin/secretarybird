# Contributing

## Setup

```sh
pixi install --locked
pixi run prek install --hook-type pre-commit --hook-type commit-msg
```

Keep the checkout path to 236 characters or fewer. With a longer path, `pixi install` fails with "target prefix
cannot be longer than the placeholder prefix". See [docs/BUILDING.md](docs/BUILDING.md).

The git hooks call `pixi`, so `~/.pixi/bin` must be on the `PATH` that git sees.

## Checks

```sh
pixi run lint
pixi run typecheck
pixi run test   # doesn't need the model, a microphone or the Keychain
```

CI runs these three checks on macOS 26 and macOS 15, both on Apple silicon. The tests that need macOS 26 (the
glass backdrop and the button tint prominence) are skipped on older systems. CI doesn't cover macOS 14.

## Rules

- Keep each pull request to one change.
- Add a test for any behaviour you change.
- Write comments and docstrings as plain sentences. Explain why when the code would surprise a reader, and
  don't restate what the code already says.
- Don't put dates or times in commit messages. The commit-msg hook checks for them.
- Keep ARCHITECTURE.md accurate, especially its failure rules.
- After changing any `uses:` line in `.github/workflows/`, run `gh actions-lock` to regenerate `actions.lock`
  (install it with `gh extension install github/gh-actions-lock`). Don't edit the lockfile by hand. CI fails if it
  is out of date. Renovate updates it in its own action-update PRs.
- To add a setting, add a Field in `settings.py` and a row in `docs/SETTINGS.md`, then run `pixi run schema`. If
  the Settings page edits it, also add it to `SETTINGS_EDITED` in `ui/settings.py`. If the dictation loop reads it
  when it starts, add it to `AFTER_START` as well.

## Pull requests

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/images/review-dark.png">
  <img src="docs/images/review.png" width="720" alt="A pull request goes to CI (lint, types, tests) and to cubic (five review rules); the maintainer then reads it and runs the app before it is merged to main">
</picture>

CI checks each pull request. cubic reviews it once it is marked ready, using the rules in `cubic.yaml`. It skips
drafts and Renovate branches, and it reviews a pull request from a fork only when the maintainer asks. The
maintainer reads the change and runs the app before merging.

- Start the description with why someone using the app, or the maintainer, wants the change.
- Name any new setting or dependency in the description.
- For a change between releasing the key and the paste, put a measurement in the description.
- If anything now leaves the Mac, update the README and docs/PRIVACY.md in the same pull request.
- Open the pull request as a draft and mark it ready when it's finished, so cubic reviews it once.
- Fix what cubic reports, or say in the description why not. Leave replies and reactions on its comments to
  the maintainer, because cubic learns from them.

## Release checks

- [ ] After a lockfile change, run `pixi reinstall --locked`, then `pixi run check`.
- [ ] Run `pixi run test-model`. It runs Parakeet v2 on the bundled clip and fails if the model at the pinned
  revision isn't on this Mac. CI doesn't run it.
- [ ] Run `SECRETARYBIRD_BUNDLE_TESTS=1 pixi run test -k smoke` to confirm `secretarybird check` passes inside a
  built bundle.

## Manual key checks

Do these before a release with real key presses. On macOS 26, a simulated key chord doesn't trigger a Carbon hot
key, so these can't be automated.

- [ ] In TextEdit, hold Right Option, speak and release. The text is pasted.
- [ ] With `stray_keys` at `"paste"`, hold Right Option in TextEdit, speak, press a letter after about a second and
  keep speaking. The recording continues, and the text is pasted at the release.
- [ ] Do the same with `"copy"`. The recording continues, and the text is copied, not pasted.
- [ ] Do the same with `"cancel"`. The recording ends at the letter, the Cancelled card shows once, nothing is
  pasted or copied, and the text is in History.
- [ ] With `stray_keys` at `"paste"` and `pause_media` on, play media and hold Right Option. While the pill says it is
  waiting for audio to stop, press Cmd-Tab to go to another app, then speak and release. The text is copied, not
  pasted.
- [ ] With each value, press Esc after about a second instead. The Cancelled card shows once, nothing is pasted or
  copied, and the text is in History.
- [ ] With each value, press a letter within 0.3 s of Right Option. No card shows and nothing is saved in History.
- [ ] From another app, press Ctrl-Opt-V, then Ctrl-Opt-X. The last dictation is pasted, then copied.
- [ ] With the menu bar menu open, press Ctrl-Opt-V. It's fine if nothing happens, as long as the menu shows
  Paste Last Dictation.
- [ ] In a Safari password field (Secure Input is on), hold Right Option and press both hot keys. The menu bar
  status is correct.
- [ ] Sleep and wake the Mac, then hold Right Option.
- [ ] Switch to another user and back, then hold Right Option.
- [ ] Hold Left Option, then hold and release Right Option. The recording ends when Right Option is released.
