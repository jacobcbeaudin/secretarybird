# Privacy

The only network request is the speech model download, which happens when you click Download.

| What | Where |
|---|---|
| History: the text, 16 kHz FLAC audio and details of every dictation, with no size limit | `~/Library/Application Support/Secretarybird/secretarybird.db`, encrypted with SQLCipher (AES-256, each page authenticated with HMAC-SHA512) |
| Dictionary: terms you add, including the misheard words from a fix you make in History | `~/.config/secretarybird/dictionary.toml`, plain TOML |
| Encryption key: 32 random bytes | Login Keychain, as "Secretarybird encryption key", not synced to iCloud |
| Speech model | `~/Library/Application Support/Secretarybird/models/` |
| Log: app names and times, never dictated text | `~/Library/Logs/Secretarybird/secretarybird.log`, rotated to `.log.1` at 5 MB |

- The data and settings folders have permissions 0700, and every file in them 0600.
- To delete one dictation, select it in History and press Delete. Its text, audio and corrections are removed
  and the freed space in the database is overwritten with zeros. A term you added to the Dictionary from it
  stays there. Backups such as Time Machine keep their own copies.
- To delete the whole history, quit the app and move `secretarybird.db`, `secretarybird.db-wal` and
  `secretarybird.db-shm` out of the folder.
- The recovery key is the encryption key written in base32: 14 groups of four characters, the last group being
  a checksum. It's shown before the first dictation is saved. Settings > Security shows it again after Touch ID
  or your login password. If the Keychain loses the key, the app asks you to enter it. When you copy the
  recovery key, it's cleared from the clipboard after 90 s unless you've copied something else since.
- Dictated text, audio, keys and your previous clipboard are never logged or stored in plain text. The one
  exception is the words of a fix you add to the Dictionary.
- Microphone names are never logged. `state.json` stores the name of the microphone you chose, so the menu can
  still show it while it's unplugged. Window titles and screen content are never read.

## Speech model

The model is NVIDIA's Parakeet TDT 0.6B v2 (CC BY 4.0), in mlx-community's MLX conversion. It's about 2.5 GB
and downloads from Hugging Face. Each file's SHA-256 hash is pinned in `src/secretarybird/assets/model.toml`
and checked during the download.
