# Architecture

One loop on one thread runs every dictation. It reaches macOS, the microphone and the model only through
`dictation.Outside`, so tests and `secretarybird check` run the same loop on the stand-ins in `standins.py`.
The loop runs in the terminal tool (`cli.py`) or the app (`app.py`); a lock in the data folder allows one.

## Parts

In `src/secretarybird/`. Core modules import none of `macos/`, `pill/` or `ui/` (`tests/test_imports.py`).

| Module | Job |
|---|---|
| `loop.py` | wait for a key-down, run a dictation; Paste last and Copy last |
| `dictation.py` | the steps of one dictation; `Outside`; the warm-up and close threads |
| `microphone.py` | open the input, collect audio blocks, report a broken stream |
| `engine.py`, `model_files.py` | Parakeet on MLX; the pinned model download |
| `saving.py` | resample to 16 kHz, FLAC in memory, the data folder lock |
| `paste.py` | paste through the clipboard, or copy |
| `dictionary.py` | load and apply `dictionary.toml` |
| `store.py`, `history.py`, `dbkey.py` | the SQLCipher history and its key |
| `settings.py`, `tomlfile.py`, `state.py` | the settings model (pydantic) and `SettingsFile`; the file writer; state.json |
| `logs.py`, `interrupts.py` | output and scrubbing; Ctrl-C, signals, the watchdog |
| `startup.py`, `cli.py`, `app.py` | start-up, the command line, the app |
| `requests.py`, `keys.py`, `indicator.py`, `sounds.py`, `audio_devices.py`, `check.py`, `stamp.py`, `private.py` | small parts; each file's first line says its job |
| `macos/` | key tap, hot keys, Keychain, grants, run loop |
| `pill/`, `ui/` | the pill and the windows |

`packaging/launcher.swift` is the executable of both the dev and the release app. It loads libpython
in-process, so the process has the app's bundle id and holds its grants. A dev build loads the repo's pixi
env (`SBRepoPath`); a release build loads its own copy in `Contents/Resources/python`.

## One dictation

1. The key tap classifies each key event and queues it. The loop takes a key-down.
2. Open the microphone, start the warm-up, note the frontmost app.
3. Record until the key-up, a chord, a broken stream, a sleep or the length limit. The stream closes on
   its own thread.
4. Resample to 16 kHz and encode FLAC in memory. The model gets the samples read back from the FLAC.
5. Wait for the warm-up, call the model under the watchdog, apply the dictionary.
6. Paste into the app frontmost at the key-down. Copy instead if that app or window changed, Accessibility
   is off, the text is over 10 s late, or Secretarybird is in front.
7. Save the text, record and FLAC in one transaction, log the `dictation` line.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/images/architecture-states-dark.png">
  <img src="docs/images/architecture-states.png" alt="Pill states: Rest, then Starting and Recording while the key is held, Transcribing, then Rest, Copied or Trouble; a tap or chord returns to Rest, a failure goes to Trouble" width="576">
</picture>

The pill's states for one dictation; Copied and Trouble return to Rest by themselves.

## Threads

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/images/architecture-threads-dark.png">
  <img src="docs/images/architecture-threads.png" alt="Threads: main, writer, dictation, PortAudio, warm-up, mic close and watchdog, with their hand-offs" width="576">
</picture>

The dictation thread runs the model call, the save and the key poll; the others feed it or work beside it.

`dictation.finish` waits for the warm-up and close threads. The writer (`tomlfile.Writer`) writes settings.toml,
dictionary.toml and state.json and runs History's deletes. A watchdog thread writes every thread's stack to the
log before a hang exits. Not drawn: `setup`, background jobs (`runloop.background`) and the audio device watcher.

## Storage

| What | Where |
|---|---|
| Settings | `~/.config/secretarybird/settings.toml`; an unknown setting stops the start |
| Dictionary | `~/.config/secretarybird/dictionary.toml`, read at each key-down |
| History | `secretarybird.db` in the data folder: SQLCipher, WAL, `synchronous=FULL`, `fullfsync` |
| Encryption key | 32 random bytes in the login Keychain, not synchronizable; only the app writes it |
| Data folder | `~/Library/Application Support/Secretarybird/` (0700, files 0600): history, state.json, lock, relaunches, model |

## Decisions

| Decision | Why |
|---|---|
| Listen-only key tap | it cannot block or change a key event |
| Carbon hot keys through ctypes | PyObjC does not wrap Carbon's hot key API |
| Warm-up only while the key is held, every 5 s | macOS can page the model out after 10 to 20 s idle |
| Model downloaded once, pinned revision and SHA-256 | the download is the only network access |
| librosa, numba and llvmlite never load | the hardened runtime kills llvmlite's JIT |

## Failure rules

Each rule is enforced at the code named, and tested.

| Must hold | Where |
|---|---|
| A dictation is saved with its audio in one transaction; one the file cannot write now (a full disk, a lock, an I/O error) stays in memory, at most 20, and is retried; one it can never take is dropped and logged | `dictation.finish`, `store.Saver`, `store.add_dictation` |
| A deleted dictation is never pasted or copied again, nor written back by a retry; its freed bytes are zeroed | `ui.history.delete_dictation`, `history.Recent.forget`, `store.Saver.forget`, `store.delete_dictation` |
| No dictated text or audio is in a plaintext file, except the words of a fix the user adds to the Dictionary; the history is private (0700 and 0600) | `store.connect`, `store.create`, `private.private_opener` |
| No new key is ever made over a history; a probe never changes it; only the app writes the Keychain | `dbkey.start`, `store.connect(write=False)` |
| A crash during any key step (create, restore, or promoting a pending key left by 0.1.0) leaves a Keychain key that opens the history | `dbkey.start`, `dbkey.promoted`, `dbkey.restore` |
| `dbkey.start` never raises. If it hits a bug, the history stays closed and the error type and stack are logged | `dbkey.start` |
| No form of the key reaches a log line, an exception or any file but the Keychain; state.json holds only a 4-byte hash prefix | `dbkey.Key`, `dbkey.KeychainError`, `dbkey.fingerprint` |
| No log line holds the dictated text or the earlier clipboard; an error logs its type, never its message | `logs.scrub`, `logs.type_name`, `dictation.described` |
| Microphone names are never logged, only their kind | `audio_devices.py` |
| The clipboard ends with its earlier contents or the dictated text on every path. The one exception: if macOS refuses both the write and the restore, the clipboard is left empty and `clipboard.left_empty` is logged | `paste.Clipboard.paste`, `paste.Stage`, `Interrupts.shield` |
| A sleep, a lost device or a stream error fails the dictation with its audio saved, never pasted; late text is copied | `dictation.hold`, `microphone.Recording.problem`, `LATE_TEXT_S` |
| The microphone is never left open, and is closed before the next dictation and before shutdown | `dictation.close_behind`, `dictation.ensure_closed` |
| Every wait is bounded; Ctrl-C stops promptly; a hung model or microphone says so and exits | `interrupts.watchdog`, `dictation.hung` |
| A missed key-up cannot hold the microphone; a recording has a maximum length; the key poll ends one only after it read the key down | `dictation.hold` |
| One press of a hot key is one request; a held key's repeats are ignored | `macos.hotkeys.HotKeys._request`, `REPEAT_GAP_S` |
| The key tap only listens; posted events are ignored; a tap, a chord or silence pastes nothing | `macos.desktop.KeyTap`, `keys.classify`, `dictation.hold` |
| The key tap is rebuilt after a wake or a user switch. If macOS refuses it, it is retried 4 times over about a minute using run loop timers (no polling). If every retry fails, the menu, window and pill show that the key is not heard until the next wake | `macos.desktop.KeyTap._rebuild`, `Session.key_heard` |
| The warm-up never delays the recording, never runs beside the model call, and its text goes nowhere | `dictation.Warming`, `dictation.transcribe` |
| The dictionary never stops a dictation | `dictionary.Current.read`, `dictation.apply_dictionary` |
| The pill cannot break a dictation: its first error turns it off for the run | `indicator.Guarded` |
| A log call never raises | `logs.never_raises`, `logs.Lines` |
| Only the model download reaches the network, and only when the user asks | `model_files.py` |
| A grant is asked for only from a button | `ui.permissions.GrantModel.click`, `ui.onboarding.Flow.primary` |
| Only one of the terminal tool and the app runs | `startup.take_lock` |
| A failed start-up step shows in the window and the app stays up | `Session.prepare`, `Session.fail` |
| A quit waits at most 10 s for the dictation in flight and saves it; every cleanup step has its own limit | `Session.should_terminate`, `macos.runloop.quit_later` |
| A hang relaunches the app at most 3 times in 10 minutes | `Session.hang_exit`, `macos.runloop.relaunch` |
| A dictation while Secretarybird is in front is copied, never pasted into itself | `paste.why_not_paste` |
| librosa, numba and llvmlite never load | `tests/test_imports.py` |
