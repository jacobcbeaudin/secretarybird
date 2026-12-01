# Privacy

The only network use is the speech model download, when you click Download.

| What | Where |
|---|---|
| History: text, 16 kHz FLAC audio, record of each dictation, no limit | `~/Library/Application Support/Secretarybird/secretarybird.db`, SQLCipher: AES-256, each page checked by HMAC-SHA512 |
| Dictionary: terms you add, and the heard words of a fix made in History | `~/.config/secretarybird/dictionary.toml`, plain TOML |
| Encryption key: 32 random bytes | login Keychain, "Secretarybird encryption key", not synced to iCloud |
| Speech model | `~/Library/Application Support/Secretarybird/models/` |
| Log: app names and times, no dictated text | `~/Library/Logs/Secretarybird/secretarybird.log`, and `.log.1` after 5 MB |

- The data and settings folders are 0700; every file is 0600.
- To delete one dictation, select it in History and press Delete. Its text, audio and corrections are
  removed and their freed space is zeroed. A term added to the Dictionary from it stays there. Backups such as
  Time Machine keep their copies.
- To remove the whole history, quit the app and move `secretarybird.db`, `-wal` and `-shm` out of the folder.
- The recovery key is the encryption key in base32, 14 groups of four characters, the last a check group,
  shown before the first dictation is saved. Settings > Security shows it again, after Touch ID or your
  login password, or makes a new key. If the Keychain loses the key, the app asks for it. A copied recovery key is cleared from the clipboard after 90 s unless something
  else was copied since.
- Never logged or stored in plain text: dictated text, audio, keys, the earlier clipboard. The one exception
  is the words of a fix you add to the Dictionary.
- Microphone names are never logged; `state.json` keeps the chosen one's name so the menu can name it while it
  is unplugged. Window titles and screen content are not read.

## Speech model

Parakeet TDT 0.6B v2 by NVIDIA (CC BY 4.0), mlx-community's MLX conversion, about 2.5 GB from Hugging
Face. Each file's SHA-256 is pinned in `src/secretarybird/assets/model.toml` and checked as it downloads.
