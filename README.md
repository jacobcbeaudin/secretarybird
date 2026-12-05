<p align="center"><img src="packaging/icon/master.svg" width="128" alt="Secretarybird icon"></p>

<h1 align="center">Secretarybird</h1>

<p align="center">Local dictation for your Mac. Hold a key, speak, release: your words are pasted.</p>

<p align="center">
  <a href="https://github.com/jacobcbeaudin/secretarybird/actions/workflows/ci.yml"><img src="https://github.com/jacobcbeaudin/secretarybird/actions/workflows/ci.yml/badge.svg?branch=main" alt="CI"></a>
  <a href="LICENSE"><img src="https://img.shields.io/badge/licence-Apache--2.0-blue" alt="Licence: Apache-2.0"></a>
  <img src="https://img.shields.io/badge/macOS-14%2B%20%C2%B7%20Apple%20silicon-black" alt="macOS 14 or later on Apple silicon">
  <img src="https://img.shields.io/badge/python-3.12-blue" alt="Python 3.12">
  <a href="https://github.com/jacobcbeaudin/secretarybird/releases/latest"><img src="https://img.shields.io/github/v/release/jacobcbeaudin/secretarybird" alt="Latest release"></a>
</p>

<p align="center"><a href="https://jacobbeaudin.com/blog/secretarybird/"><img src="docs/images/demo.png" width="720" alt="Demo: dictating into Zed with Wi-Fi off. The first try writes Jake Bowden; after adding Beaudin to the dictionary, the next try writes Jake Beaudin."></a><br>
<sub><a href="https://jacobbeaudin.com/blog/secretarybird/">Watch the 38-second demo</a>, recorded with Wi-Fi off. Sound on.</sub></p>

## Install

```sh
brew install --cask jacobcbeaudin/tap/secretarybird
```

Update with `brew upgrade --cask secretarybird`. Remove it with `brew uninstall --cask secretarybird`; add `--zap` to also delete your settings, dictionary, history and the speech model.

Or download the DMG from [Releases](https://github.com/jacobcbeaudin/secretarybird/releases) and drag Secretarybird to Applications.

Open it and turn on Microphone, Accessibility and Input Monitoring when setup asks.

Setup downloads the speech model once, about 2.5 GB, when you click Download.

## Use

| Action | Keys |
|---|---|
| Dictate | hold Right Option, speak, release |
| Paste last dictation | ⌃⌥V |
| Copy last dictation | ⌃⌥X |

## Private by design

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/images/data-on-your-mac-dark.png">
  <img src="docs/images/data-on-your-mac.png" width="560" alt="On your Mac: the Keychain holds the history's key, the encrypted history, the speech model, and settings, dictionary, state and log in plain text; the model comes from Hugging Face once">
</picture>

No account, no server: the history is SQLCipher-encrypted with a key in your Keychain, and the only download is the model, once.

## How it works

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/images/dictation-flow-dark.png">
  <img src="docs/images/dictation-flow.png" width="560" alt="Hold Right Option, the mic records, Parakeet transcribes on the GPU, the text is pasted and saved encrypted">
</picture>

Parakeet TDT 0.6B v2 transcribes on the GPU through MLX.

## Build from source

```sh
pixi install --locked
pixi run check
pixi run dictate
```

## Docs

- [Using](docs/USING.md): permissions, the app, the terminal tool, [known limits](docs/USING.md#known-limits)
- [Settings](docs/SETTINGS.md): every setting and the dictionary
- [Privacy](docs/PRIVACY.md): what is stored, where, and the speech model
- [Building](docs/BUILDING.md): the local app, releases, Developer ID signing
- [ARCHITECTURE.md](ARCHITECTURE.md), [CONTRIBUTING.md](CONTRIBUTING.md), [SECURITY.md](SECURITY.md)

## Licence

Apache-2.0. The Parakeet model and the test clip are CC BY 4.0; the SCOWL word list has its own licence. See [NOTICE](NOTICE).
