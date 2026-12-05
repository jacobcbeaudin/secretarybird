# Contributing

## Setup

```sh
pixi install --locked
pixi run prek install --hook-type pre-commit --hook-type commit-msg
```

Keep the checkout path to 236 characters or fewer. With a longer path, `pixi install` fails with "target prefix
cannot be longer than the placeholder prefix". See [docs/BUILDING.md](docs/BUILDING.md).

The hooks call `pixi`, so `~/.pixi/bin` must be on `PATH` where git runs.

## Checks

```sh
pixi run lint
pixi run typecheck
pixi run test   # no model, microphone or Keychain needed
```

## Rules

- One change per pull request.
- A test for any behaviour you change.
- Comments and docstrings: a few words of what; a why only where the code would surprise a reader.
- No dates or times in commit messages; the commit-msg hook checks.
- Keep ARCHITECTURE.md true, its failure rules most of all.
- After changing any `uses:` line in `.github/workflows/`, run `gh actions-lock` to regenerate `actions.lock`
  (install it with `gh extension install github/gh-actions-lock`). Don't edit the lockfile by hand. CI fails if it
  is out of date. Renovate updates it in its own action-update PRs.
- Add a setting: one Field in `settings.py`, one row in `docs/SETTINGS.md`, then `pixi run schema`. If the
  Settings page edits it, add it to `SETTINGS_EDITED` in `ui/settings.py`, and to `AFTER_START` when the loop
  reads it at its start.

## Release checks

- [ ] After a lockfile change: `pixi reinstall --locked`, then `pixi run check`.
- [ ] `SECRETARYBIRD_BUNDLE_TESTS=1 pixi run test -k smoke`: `secretarybird check` passes inside a built bundle.

## Manual key checks

Before a release, with real key presses. A posted chord does not trigger a Carbon hot key on macOS 26.

- [ ] Hold Right Option in TextEdit, speak, release: the text is pasted.
- [ ] Ctrl-Opt-V, then Ctrl-Opt-X, from another app: the last dictation is pasted, then copied.
- [ ] Menu bar menu open, Ctrl-Opt-V: a miss is accepted; the menu has Paste Last Dictation.
- [ ] Safari password field (Secure Input): hold Right Option, press both chords. The menu bar line is true.
- [ ] Sleep, wake, hold Right Option.
- [ ] Switch user and back, hold Right Option.
- [ ] Hold Left Option, hold and release Right Option: the recording ends at the release.
