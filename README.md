<p align="center"><img src="packaging/icon/master.svg" width="128" alt="Secretarybird icon"></p>

<h1 align="center">Secretarybird</h1>

<p align="center">Push-to-talk dictation that runs entirely on your Mac. Hold a key, speak, and let go, and your words are pasted where you're typing.</p>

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

Update with `brew upgrade --cask secretarybird`. Remove it with `brew uninstall --cask secretarybird`. Add `--zap` to also delete your settings, dictionary, history and the speech model.

Or download the DMG from [Releases](https://github.com/jacobcbeaudin/secretarybird/releases) and drag Secretarybird to Applications.

Open it and turn on Microphone, Accessibility and Input Monitoring when setup asks. Setup then downloads the speech model (about 2.5 GB) once, when you click Download.

| Action | Keys |
|---|---|
| Dictate | hold Right Option, speak, release |
| Paste last dictation | ⌃⌥V |
| Copy last dictation | ⌃⌥X |

## Why Secretarybird?

- **Local.** Speech is turned into text on your Mac's GPU. After the model download it works with Wi-Fi off.
- **Private.** No account and no server. Your history is encrypted with a key kept in your Keychain.
- **Quick to use.** Hold one key in any app. If you switch apps while it transcribes, the text is copied instead of pasted into the wrong place.
- **Open.** Apache-2.0. The safety rules the code follows are listed in [ARCHITECTURE.md](ARCHITECTURE.md#failure-rules).

## How it works

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/images/dictation-flow-dark.png">
  <img src="docs/images/dictation-flow.png" width="560" alt="Hold Right Option, the mic records, Parakeet transcribes on the GPU, the text is pasted and saved encrypted">
</picture>

1. You hold Right Option. The microphone opens and Secretarybird notes which app is in front.
2. It records until you release the key.
3. Parakeet TDT 0.6B v2 transcribes the audio on the GPU using MLX. Your [dictionary](docs/SETTINGS.md#dictionary) then fixes words the model gets wrong.
4. The text is pasted into the app that was in front, and your previous clipboard is restored.
5. The text and its audio are saved to your encrypted history.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/images/data-on-your-mac-dark.png">
  <img src="docs/images/data-on-your-mac.png" width="560" alt="On your Mac: the Keychain holds the history's key, the encrypted history, the speech model, and settings, dictionary, state and log in plain text; the model comes from Hugging Face once">
</picture>

Everything stays on your Mac. The history is encrypted with SQLCipher using a key stored in your Keychain. The only network request is the one-time model download from Hugging Face, and each file is checked against a pinned SHA-256 hash. The log records app names and times, never your words. [PRIVACY.md](docs/PRIVACY.md) lists every file and where it's stored.

## How it compares

<!-- Check me: every statement below about another product. Confirm each against its current site before publishing. -->

- **Wispr Flow** <!-- check: cloud transcription, subscription --> sends audio to its servers for transcription. Secretarybird never sends audio anywhere and needs no account.
- **Superwhisper** <!-- check: offers local and cloud models, paid tiers --> is a paid app with both local and cloud models. Secretarybird is free, open source, and local only.
- **macOS Dictation** is built in and needs no download. Secretarybird adds a searchable, encrypted history, a dictionary of your own fixes, and hot keys to paste or copy the last dictation again. <!-- check: whether macOS Dictation now offers any of these -->
- **Handy** <!-- check: open source, cross-platform, offers Whisper and Parakeet models --> is the closest: also open source and local. Secretarybird is Mac-only, uses one model on MLX, and keeps an encrypted history of each dictation with its audio.

## When not to use it

- Your Mac has an Intel chip. Secretarybird needs Apple silicon and macOS 14 or later.
- You dictate in a language other than English. Parakeet TDT 0.6B v2 is an English model. <!-- check: English-only comes from the model card, not from this repo's docs -->
- You're short on disk or memory. The app and model take about 3 GB of disk, and it uses about 3 GB of memory while running.
- You don't want a history. Every dictation is saved with its audio. The history is encrypted and has no size limit, and there's no setting to turn it off yet.
- Your keyboard layout isn't US and you rely on Right Option or on the hot keys' letters. On many layouts Right Option types characters, so choose another dictation key in [Settings](docs/SETTINGS.md). The ⌃⌥V and ⌃⌥X hot keys are set by key position, so on a layout such as Dvorak they are the keys where V and X sit on a US keyboard. Pasting itself follows your layout.
- You use a Bluetooth microphone and start talking the moment you press the key. Bluetooth mics can take a second or more to start, which cuts off your first word.

The full list is in [USING.md](docs/USING.md#known-limits).

## Trust

**Permissions.** The app only asks for a permission when you click a button on a setup screen or the Permissions page.

| Permission | Why |
|---|---|
| Microphone | Records while the key is held, plus a moment after release. |
| Input Monitoring | Detects when the dictation key goes down and up. It only listens and can't block or change keystrokes. |
| Accessibility | Sends ⌘V to paste. Without it, the text is copied instead. |

**Signing.** Release builds are signed with the hardened runtime. The release script can also notarize and staple the app and DMG with a Developer ID, but that path hasn't been tested yet. <!-- check: say here whether the current release is Developer ID signed and notarized, and what Gatekeeper shows on first open if not -->

**Where to get it.** Only download it from this repository's [Releases](https://github.com/jacobcbeaudin/secretarybird/releases) page or the `jacobcbeaudin/tap` Homebrew tap.

**Uninstall and delete your history.** With Homebrew, `brew uninstall --zap --cask secretarybird`. Otherwise, quit Secretarybird and move these to the Trash:

- Secretarybird in Applications
- `~/Library/Application Support/Secretarybird` (your history and the speech model)
- `~/.config/secretarybird` (your settings and dictionary)
- `~/Library/Logs/Secretarybird`

Then delete every "Secretarybird encryption key" item in Keychain Access, and remove Secretarybird from Login Items and from Microphone, Accessibility and Input Monitoring in System Settings. To delete one dictation, select it in History and press Delete. To keep the app but clear the whole history, quit it and move `secretarybird.db`, `secretarybird.db-wal` and `secretarybird.db-shm` out of the data folder. If you ever chose Start Over when the app asked for your recovery key, the data folder also has folders named "set aside" followed by a time. Each one holds an older history, so move those out as well.

Report a vulnerability privately as described in [SECURITY.md](SECURITY.md).

## How it fails safely

If anything changes while it transcribes, the text is copied instead of pasted into the wrong place. Each dictation is saved together with its audio in a single transaction. If the disk can't be written, the dictation is kept in memory and retried. If your Mac sleeps or the microphone disconnects, the dictation fails but its audio is kept. The microphone is never left open. Your clipboard ends up with its earlier contents, the dictated text, or whatever you copied in the meantime. In the rare case that the text can't be written and the earlier contents can't be put back either, the clipboard is left empty and the log says so. Each of these rules is enforced in a specific place in the code and covered by tests. See [Failure rules](ARCHITECTURE.md#failure-rules).

## FAQ

**Nothing was pasted. Why?** The text is copied instead of pasted if the front app or window changed after you pressed the key, Accessibility is off, Secretarybird is in front, or the text was ready more than 10 s after the recording ended. Press ⌘V to paste it. A tap shorter than 0.3 s, or the key pressed together with another key, does nothing. The dictation key also does nothing while Secretarybird's Settings page is in front, and in that case nothing is recorded or copied. The `outcome` and `reason` fields in the log show which case happened. See [USING.md](docs/USING.md#nothing-was-pasted).

**How do I paste something I said earlier?** ⌃⌥V pastes the newest dictation if it's less than 10 minutes old, and ⌃⌥X copies it. For older ones, use Paste Recent in the menu bar or Copy in History.

**Can I use a different key?** Yes. Set `dictation_key` in [Settings](docs/SETTINGS.md) to Fn or any Control, Shift, Command or Option key.

**It keeps getting a name wrong.** Add it to the [Dictionary](docs/SETTINGS.md#dictionary), or use Add to Dictionary on that dictation in History.

**Does it work from a terminal without the app?** Yes. Running `pixi run dictate` from a checkout uses the same code as the app. Only one of the two can run at a time. See [BUILDING.md](docs/BUILDING.md).

## Motivation

I'm a machine learning engineer, and most of my work is building and evaluating models. After building [DeckTalk](https://github.com/jacobcbeaudin/decktalk), which turns a script and slides into a narrated video, I wanted to go deeper into voice AI, this time on the listening side. Around then my Wispr Flow subscription ran out.

Several speech models now run well on a laptop, so before building the app I measured them. I compared Parakeet v2 with Fluid Speech Pro, Qwen3-ASR and Granite Speech on 550 short clips from LibriSpeech and AMI, with paired confidence intervals over speakers, and timed each on my Mac. On those clips no model was more accurate than Parakeet by a margin the intervals could separate. Parakeet transcribed a short clip in about 45 ms. Qwen and Granite took six to ten times longer, and both wrote words when given silence. For hold-a-key dictation, that settled it. These are public clips of read speech and meetings, not dictation, and the timings are from one Mac.

The rest was working through what a subscription hides: running the model on the Mac's GPU, getting text into whatever app is in front, and keeping every recording private. It saves me the subscription, and I use it every day.

## Build from source

```sh
pixi install --locked
pixi run check
pixi run dictate
```

Requires Apple silicon, macOS 14 or later, and [pixi](https://pixi.sh). [BUILDING.md](docs/BUILDING.md) covers building the app and releases.

## Docs

- [Using](docs/USING.md): permissions, the app, the terminal tool, [known limits](docs/USING.md#known-limits)
- [Settings](docs/SETTINGS.md): every setting and the dictionary
- [Privacy](docs/PRIVACY.md): what is stored, where, and the speech model
- [Building](docs/BUILDING.md): the local app, releases, Developer ID signing
- [ARCHITECTURE.md](ARCHITECTURE.md), [CONTRIBUTING.md](CONTRIBUTING.md), [SECURITY.md](SECURITY.md)

## Licence

Apache-2.0. The Parakeet model and the test clip are CC BY 4.0, and the SCOWL word list has its own licence. See [NOTICE](NOTICE).
