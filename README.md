<p align="center"><img src="packaging/icon/master.svg" width="128" alt="Secretarybird icon"></p>

<h1 align="center">Secretarybird</h1>

<p align="center">Push-to-talk dictation for your Mac that runs entirely on your Mac. Hold a key, speak, release: your words are pasted.</p>

<p align="center"><a href="https://jacobbeaudin.com/blog/secretarybird/"><img src="docs/images/demo.png" width="720" alt="Demo: dictating into Zed with Wi-Fi off. The first try writes Jake Bowden; after adding Beaudin to the dictionary, the next try writes Jake Beaudin."></a><br>
<sub><a href="https://jacobbeaudin.com/blog/secretarybird/">Watch the 38-second demo</a>, recorded with Wi-Fi off. Sound on.</sub></p>

<p align="center">
  <a href="https://github.com/jacobcbeaudin/secretarybird/actions/workflows/ci.yml"><img src="https://github.com/jacobcbeaudin/secretarybird/actions/workflows/ci.yml/badge.svg?branch=main" alt="CI"></a>
  <a href="LICENSE"><img src="https://img.shields.io/badge/licence-Apache--2.0-blue" alt="Licence: Apache-2.0"></a>
  <img src="https://img.shields.io/badge/macOS-14%2B%20%C2%B7%20Apple%20silicon-black" alt="macOS 14 or later on Apple silicon">
  <img src="https://img.shields.io/badge/python-3.12-blue" alt="Python 3.12">
  <a href="https://github.com/jacobcbeaudin/secretarybird/releases/latest"><img src="https://img.shields.io/github/v/release/jacobcbeaudin/secretarybird" alt="Latest release"></a>
</p>

## Install

```sh
brew install --cask jacobcbeaudin/tap/secretarybird
```

Update with `brew upgrade --cask secretarybird`. Remove it with `brew uninstall --cask secretarybird`; add `--zap` to also delete your settings, dictionary, history and the speech model.

Or download the DMG from [Releases](https://github.com/jacobcbeaudin/secretarybird/releases) and drag Secretarybird to Applications.

Open it and turn on Microphone, Accessibility and Input Monitoring when setup asks. Setup downloads the speech model once, about 2.5 GB, when you click Download.

| Action | Keys |
|---|---|
| Dictate | hold Right Option, speak, release |
| Paste last dictation | ⌃⌥V |
| Copy last dictation | ⌃⌥X |

## Why Secretarybird?

- **Local.** Speech is turned into text on your Mac's GPU. After the model download it works with Wi-Fi off.
- **Private.** No account and no server. Your history is encrypted with a key kept in your Keychain.
- **Quick to use.** One held key in any app. If you switch apps while it transcribes, the text is copied instead of pasted into the wrong place.
- **Open.** Apache-2.0, with every rule the code must keep written down in [ARCHITECTURE.md](ARCHITECTURE.md#failure-rules).

## How it works

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/images/dictation-flow-dark.png">
  <img src="docs/images/dictation-flow.png" width="560" alt="Hold Right Option, the mic records, Parakeet transcribes on the GPU, the text is pasted and saved encrypted">
</picture>

1. You hold Right Option. The microphone opens and Secretarybird notes which app is in front.
2. It records until you release the key.
3. Parakeet TDT 0.6B v2 transcribes the audio on the GPU through MLX, and your [dictionary](docs/SETTINGS.md#dictionary) fixes words the model gets wrong.
4. The text is pasted into the app that was in front, and your earlier clipboard is put back.
5. The text and its audio are saved to your encrypted history.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/images/data-on-your-mac-dark.png">
  <img src="docs/images/data-on-your-mac.png" width="560" alt="On your Mac: the Keychain holds the history's key, the encrypted history, the speech model, and settings, dictionary, state and log in plain text; the model comes from Hugging Face once">
</picture>

Everything stays on your Mac. The history is SQLCipher-encrypted with a key in your Keychain, and the only network use is the model download, once, from Hugging Face, with each file checked against a pinned SHA-256. The log holds app names and times, never your words. [PRIVACY.md](docs/PRIVACY.md) lists every file and where it lives.

## How it compares

<!-- Check me: every statement below about another product. Confirm each against its current site before publishing. -->

- **Wispr Flow** <!-- check: cloud transcription, subscription --> sends audio to its servers for transcription. Secretarybird never sends audio anywhere and needs no account.
- **Superwhisper** <!-- check: offers local and cloud models, paid tiers --> is a paid app with both local and cloud models. Secretarybird is free, open source, and local only.
- **macOS Dictation** is built in and needs no download. Secretarybird adds a searchable, encrypted history, a dictionary of your own fixes, and hot keys to paste or copy the last dictation again. <!-- check: whether macOS Dictation now offers any of these -->
- **Handy** <!-- check: open source, cross-platform, offers Whisper and Parakeet models --> is the closest: also open source and local. Secretarybird is Mac-only and built around one model on MLX, and it keeps an encrypted history of each dictation with its audio.

## When not to use it

- Your Mac has an Intel chip. Secretarybird needs Apple silicon and macOS 14 or later.
- You dictate in a language other than English. Parakeet TDT 0.6B v2 is an English model. <!-- check: English-only comes from the model card, not from this repo's docs -->
- You can't spare the disk or memory: about 3 GB of disk for the app and model, and about 3 GB of memory while it runs.
- You don't want a history. Every dictation, its text and its audio, is kept, encrypted and with no limit, and no setting turns that off yet.
- Your keyboard layout isn't US. The paste posts the V key's position on a US layout, and on many other layouts Right Option types characters, so pick another key in [Settings](docs/SETTINGS.md).
- You start speaking the instant you press the key on a Bluetooth microphone. It can take a second or more to open and clip your first word.

The full list is in [USING.md](docs/USING.md#known-limits).

## Trust

**Permissions.** Each is asked for only when you click a button on a setup screen or the Permissions page.

| Permission | Why |
|---|---|
| Microphone | open while the key is held, and a moment after |
| Input Monitoring | to see the key go down and up; the key tap only listens and cannot block or change a key |
| Accessibility | to post ⌘V; without it the text is copied and not pasted |

**Signing.** Release builds are signed with the hardened runtime, and the release script can notarize and staple the app and DMG with a Developer ID. A Developer ID build and notarization are not tested yet. <!-- check: say here whether the current release is Developer ID signed and notarized, and what Gatekeeper shows on first open if not -->

**Where to get it.** Only from this repository's [Releases](https://github.com/jacobcbeaudin/secretarybird/releases) page or the `jacobcbeaudin/tap` Homebrew tap.

**Uninstall and delete your history.** With Homebrew, `brew uninstall --zap --cask secretarybird`. Otherwise quit Secretarybird and move these to the Trash:

- Secretarybird in Applications
- `~/Library/Application Support/Secretarybird` (your history and the speech model)
- `~/.config/secretarybird` (your settings and dictionary)
- `~/Library/Logs/Secretarybird`

Then delete every "Secretarybird encryption key" item in Keychain Access, and remove Secretarybird from Login Items and from Microphone, Accessibility and Input Monitoring in System Settings. To delete one dictation, select it in History and press Delete. To keep the app but clear the whole history, quit it and move `secretarybird.db`, `-wal` and `-shm` out of the data folder.

Report a vulnerability privately as described in [SECURITY.md](SECURITY.md).

## How it fails safely

When something goes wrong, the text is copied rather than pasted into the wrong place. Each dictation is saved with its audio in one transaction, and kept in memory and retried if the disk can't take it yet. A sleep or a lost microphone fails the dictation but keeps its audio, the microphone is never left open, and your clipboard always ends as it was or holding the text. Each of these is a rule enforced at a named place in the code and tested; see [Failure rules](ARCHITECTURE.md#failure-rules).

## FAQ

**Nothing was pasted. Why?** The text is copied instead when the front app or window changed since you pressed the key, Accessibility is off, Secretarybird is in front, or the text was ready more than 10 s after you released. Press ⌘V. A tap under 0.3 s or the key held with another key does nothing. The log's `outcome` and `reason` say which; see [USING.md](docs/USING.md#nothing-was-pasted).

**How do I paste something I said earlier?** ⌃⌥V pastes the newest dictation if it is under 10 minutes old; ⌃⌥X copies it. For older ones use Paste Recent in the menu bar, or Copy in History.

**Can I use a different key?** Yes. Set `dictation_key` in [Settings](docs/SETTINGS.md): Fn, or any Control, Shift, Command or Option key.

**It keeps getting a name wrong.** Add it to the [Dictionary](docs/SETTINGS.md#dictionary), or use Add to Dictionary on that dictation in History.

**Does it work without the app, from a terminal?** Yes. The terminal tool, `pixi run dictate` from a checkout, runs the same loop as the app; only one of the two can run at a time. See [BUILDING.md](docs/BUILDING.md).

## Motivation

<!-- To write in your own words: about 5 sentences on why you built Secretarybird and what bothered you about the alternatives. -->

## Build from source

```sh
pixi install --locked
pixi run check
pixi run dictate
```

Needs Apple silicon, macOS 14 or later, and [pixi](https://pixi.sh). [BUILDING.md](docs/BUILDING.md) covers the local app and releases.

## Docs

- [Using](docs/USING.md): permissions, the app, the terminal tool, [known limits](docs/USING.md#known-limits)
- [Settings](docs/SETTINGS.md): every setting and the dictionary
- [Privacy](docs/PRIVACY.md): what is stored, where, and the speech model
- [Building](docs/BUILDING.md): the local app, releases, Developer ID signing
- [ARCHITECTURE.md](ARCHITECTURE.md), [CONTRIBUTING.md](CONTRIBUTING.md), [SECURITY.md](SECURITY.md)

## Licence

Apache-2.0. The Parakeet model and the test clip are CC BY 4.0; the SCOWL word list has its own licence. See [NOTICE](NOTICE).
