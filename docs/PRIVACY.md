# Privacy

The only network request is the speech model download, which happens when you click Download.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="images/data-on-your-mac-dark.png">
  <img src="images/data-on-your-mac.png" width="560" alt="Everything is stored on your Mac. The Keychain holds only the key to the encrypted history. The history, the speech model, and the settings, dictionary, state and log (which are plain text) are files on disk. The model is downloaded from Hugging Face once. Secretarybird sends nothing you say off your Mac.">
</picture>

| What | Where |
|---|---|
| History: the text, 16 kHz FLAC audio and details of every dictation, with no size limit | `~/Library/Application Support/Secretarybird/secretarybird.db`, encrypted with SQLCipher (AES-256, each page authenticated with HMAC-SHA512) |
| Dictionary: terms you add, including the misheard words from a fix you make in History | `~/.config/secretarybird/dictionary.toml`, plain TOML |
| Settings | `~/.config/secretarybird/settings.toml`, plain TOML |
| Encryption key: 32 random bytes | Login Keychain, as "Secretarybird encryption key", not synced to iCloud |
| Speech model | `~/Library/Application Support/Secretarybird/models/` |
| Log: app names and times, never dictated text | `~/Library/Logs/Secretarybird/secretarybird.log`. When the app launches and the log has reached 5 MB, it is renamed to `.log.1` and a new log is started. The log isn't rotated while the app runs. |

- The data and settings folders have permissions 0700, and every file in them 0600.
- To delete one dictation, select it in History and press Delete. Its text, audio and corrections are removed
  and the freed space in the database is overwritten with zeros. A term you added to the Dictionary from it
  stays there. Backups such as Time Machine keep their own copies.
- A dictation you cancel keeps its text and audio in History until you delete it, like any other.
- To delete the whole history, quit the app and move `secretarybird.db`, `secretarybird.db-wal` and
  `secretarybird.db-shm` out of the folder. Any folders there named "set aside" followed by a time were left by
  Start Over (see below). They hold older histories, so move them out as well.
- The recovery key is the encryption key written in base32: 14 groups of four characters, the last group being
  a checksum. It's shown before the first dictation is saved. Settings > Security shows it again after Touch ID
  or your login password. The key in that window can't be selected, so the Copy button is the only way to copy
  it. That copy is marked as concealed, stays on this Mac, and is cleared from the clipboard after 90 s unless
  you've copied something else since. After you click I Saved It, the app asks you to type or paste the whole
  recovery key from your saved copy before it records the key as saved.
- If the Keychain loses the key, the app asks you to enter the recovery key. If you don't have it, the Start
  Over button in that window moves the history, unopened and not deleted, into a folder named "set aside"
  followed by the time, inside `~/Library/Application Support/Secretarybird/`. The app then starts an empty
  history. A set-aside history opens again only with its own recovery key.
- Dictated text, audio, keys and your previous clipboard are never logged or stored in plain text. The one
  exception is the words of a fix you add to the Dictionary.
- With `pause_media` on, a Core Audio tap measures the loudness of other apps' sound for about 0.1 to 3 s around
  each key press, to tell whether something is playing. No samples are kept, stored or sent. The log records the
  bundle IDs of the apps that had audio output open (for example `com.apple.Music`), and the loudness figures.
- Microphone names are never logged. `state.json`, in `~/Library/Application Support/Secretarybird/`, stores the
  name of the microphone you chose, so the menu can still show it while it's unplugged. Window titles and screen content are never read.

## Speech model

The model is NVIDIA's Parakeet TDT 0.6B v2 (CC BY 4.0), in mlx-community's MLX conversion. It's about 2.5 GB
and downloads from Hugging Face. Each file's SHA-256 hash is pinned in `src/secretarybird/assets/model.toml`
and checked during the download. It is an English model, so Secretarybird transcribes English only.

## Uninstall

With Homebrew, run `brew uninstall --zap --cask secretarybird`. It removes the app, your settings, dictionary,
history, the speech model and the log.

Without Homebrew, quit Secretarybird and move these to the Trash:

- Secretarybird in Applications
- `~/Library/Application Support/Secretarybird` (your history and the speech model)
- `~/.config/secretarybird` (your settings and dictionary)
- `~/Library/Logs/Secretarybird`
- `~/Library/Preferences/com.jacobbeaudin.secretarybird.plist`

Either way, delete every "Secretarybird encryption key" item in Keychain Access. Homebrew does not remove them.
In System Settings, remove Secretarybird from General > Login Items and from Privacy & Security > Microphone,
Accessibility, Input Monitoring and System Audio Recording.
