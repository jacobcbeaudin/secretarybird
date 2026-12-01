# Settings

File: `~/.config/secretarybird/settings.toml`, or `--config PATH`. An unknown setting or a bad value stops
the start and names it. The Settings page edits the file in place and keeps comments.

| Setting | Default | Values | |
|---|---|---|---|
| `dictation_key` | `"right_option"` | `"fn"`, `"left_control"`, `"left_shift"`, `"right_shift"`, `"left_command"`, `"right_command"`, `"left_option"`, `"right_option"`, `"right_control"` | the key held to dictate |
| `release_tail_s` | `0.3` | 0 to 10 | seconds of audio kept after the release |
| `restore_delay_s` | `1` | 0 to 10 | seconds before the earlier clipboard is put back |
| `mic_start_warning_s` | `0.2` | 0 to 10 | warn when the microphone takes longer to start |
| `max_recording_s` | `300` | 1 to 3600 | longest recording; a longer hold is ended and transcribed |
| `precision` | `"float32"` | `"float32"`, `"bfloat16"` | model weights; bfloat16 takes less memory |
| `pill` | `true` | `true` or `false` | the pill at the bottom of the screen |
| `sounds` | `false` | `true` or `false` | start and stop cues (app only) |
| `menu_previews` | `false` | `true` or `false` | text in Paste Recent (app only) |
| `microphone` | `""` | text | Core Audio UID; empty is the system default (app only) |
| `typing_wpm` | `40` | 5 to 250 | typing speed for Home's time saved (app only) |

For completion and checks in an editor with Taplo (Even Better TOML), put
`#:schema <URL of docs/settings.schema.json>` on the file's first line.

## Dictionary

File: `~/.config/secretarybird/dictionary.toml`. It fixes words the model gets wrong.

```toml
version = 1

[[term]]
written = "400 IM"
heard = ["former IM", "four hundred I M"]
```

- Each `heard` form, at most 6 words, becomes `written`.
- Forms made only of common English words ("read me" for `README`) are skipped unless the term sets
  `replace_common = true`. The word list is SCOWL, in `src/secretarybird/assets/wordlist/`.
- The file is read at each key-down. A file that does not load keeps the last good one in use.
