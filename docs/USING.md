# Using

Secretarybird runs as the app or as the terminal tool (see [BUILDING.md](BUILDING.md)). Both use the same
settings. Only one can run at a time.

## Permissions

| Permission | For |
|---|---|
| Microphone | open while the key is held, and a moment after |
| Input Monitoring | the key going down and up; listen-only. Takes effect after a relaunch |
| Accessibility | posting ⌘V; without it the text is copied and not pasted |

The app asks only when you click a button on a setup screen or the Permissions page.

## App

- Setup screens: recovery key, missing permissions, relaunch, model download, practice dictation.
- Window pages: Home (words, time saved, top apps), History (search, Copy, Add to Dictionary, Delete),
  Dictionary, Settings, Permissions.
- Menu bar: status, Paste Last Dictation, Copy Last Dictation, Paste Recent (last five), Show All in History,
  Microphone, Pause Dictation, Open Secretarybird, Settings, Quit.
- History's Delete (the Delete key, or right-click a row) asks first, then removes the dictation's text and
  audio; Paste Last Dictation, Copy Last Dictation and Paste Recent never give it back.
- The pill shows Recording, Transcribing, Copied, or an error card. It never takes focus.
- While it records and transcribes, a small tag above the pill names the microphone in use. The name is never logged.
- A failed start-up step opens the page that fixes it. A hung model or microphone relaunches the app,
  at most 3 times in 10 minutes.
- Log: `~/Library/Logs/Secretarybird/secretarybird.log`, JSON lines.

## Hot keys

They work in any app.

| Keys | Does |
|---|---|
| ⌃⌥V | pastes the newest dictation, then puts your clipboard back; refuses one older than 10 minutes |
| ⌃⌥X | copies the newest dictation, for ⌘V |

For an older dictation, use Copy in History or Paste Recent in the menu bar.

## Paste rules

- A tap under 0.3 s, or the key held with another key, does nothing.
- The text is copied, not pasted, when the front app or its front window changed since the key-down, the
  front app cannot be read, Secretarybird is in front, Accessibility is off, or the text was ready more than
  10 s after the release.
- After a paste the earlier clipboard is put back after `restore_delay_s`.

## Nothing was pasted

Each dictation's line in the log has an `outcome` (`pasted`, `copied`, `empty`, `failed` or `ignored`) and
a `reason`. A tap or a chord is `ignored`: it shows no card and is not in History. A hold under 1 s with
nothing heard is `empty` and shows no card.

## Known limits

- The microphone opens at the key-down, and takes a second or more on Bluetooth. Speaking at once can clip the
  first word.
- The paste posts the V key's position on a US layout.
- Sleep, a changed input device or a stopped stream during a recording fails the dictation. The audio is
  saved and nothing is pasted.
- Notarization and a Developer ID build are not tested yet.
