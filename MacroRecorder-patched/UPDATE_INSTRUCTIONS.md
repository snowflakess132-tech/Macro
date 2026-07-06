# How to update your MacroRecorder repo

Five files are patched (`recorder.py`, `player.py`, `events.py`, `hotkey_manager.py`, `app.py`) plus a new `.gitignore`. `main.py`, `macro_file.py`, and everything under `ui/` are unchanged.

## 1. Get a local copy of your repo (skip if you already have one)

```bash
git clone https://github.com/albertR-Y/MacroRecorder.git
cd MacroRecorder
```

## 2. Copy the patched files in

Copy these from the `MacroRecorder-patched` folder over the top of your repo files:

- `recorder.py`
- `player.py`
- `events.py`
- `hotkey_manager.py`
- `app.py`
- `.gitignore` (new file)

On Windows (PowerShell), from inside your repo folder:

```powershell
Copy-Item -Path "path\to\MacroRecorder-patched\*" -Destination . -Force
```

Delete `UPDATE_INSTRUCTIONS.md` from the repo copy if it came along — it's just this note.

## 3. Remove build artifacts from git tracking

These shouldn't be in the repo (`.gitignore` now excludes them going forward):

```bash
git rm -r --cached __pycache__ ui/__pycache__
git rm --cached dist/MacroRecorder.exe hotkeys.json
```

(Ignore errors for any that aren't tracked. The files stay on your disk — they just stop being committed.)

## 4. Test before committing

```bash
python main.py
```

Check these specifically:

1. Record mouse + keyboard, stop with your hotkey → play back → confirm you can still type normally afterwards (the stuck-modifier fix).
2. Start a long playback, press Escape while another window is focused → playback stops (Escape is now global).
3. Record for a few minutes → event count grows steadily, UI stays responsive, no system-wide input lag.
4. Task Manager during playback → Python CPU use should be far lower than before.

If keys ever feel stuck again, tap Ctrl, Shift and Alt once each — that clears any modifier the OS thinks is held.

## 5. Commit and push

```bash
git add -A
git commit -m "Fix keyboard lock-up: thread-safe hotkeys, release stuck keys, throttle events, reduce busy-wait"
git push origin main
```

## 6. Rebuild the exe (if you distribute it)

```bash
build.bat
```

Don't commit the new `dist/MacroRecorder.exe` — attach it to a GitHub Release instead (repo → Releases → Draft a new release → attach the exe).

## Note on old macro files

Existing saved `.json` macros still load fine. But if a macro was recorded with the old version and ends with the stop-hotkey key presses, playback of that old file can still stick modifiers once (the new player releases them when playback ends, so it self-recovers). Re-recording macros with the new version avoids it entirely.

## What changed and why (summary)

| File | Change |
|---|---|
| `app.py` | Hotkey callbacks marshalled to the tk main thread via `after(0, ...)` — the old direct calls could deadlock the Windows keyboard hook and freeze all keyboard input. Event counter now polls every 100 ms instead of one `after()` per event. Escape emergency stop is now global (pynput listener during playback). |
| `player.py` | Tracks every key/button it presses and releases them all in `finally` — no more stuck Ctrl/Shift after stopping playback. Busy-wait window cut 5 ms → 1 ms (much lower CPU). `stop()` no-ops when idle. Ctrl+letter events replay via virtual key code. |
| `recorder.py` | Mouse moves sampled at ~60 Hz (bounded memory, no hook lag); click positions still exact. `stop()` joins listeners and returns a copy. Strips unmatched key presses/releases (e.g. the stop-recording hotkey) so they can't be replayed. Records virtual key codes. |
| `events.py` | `key_press`/`key_release` factories accept optional `vk`. |
| `hotkey_manager.py` | Removed dead capture code; stale capture results discarded; thread-safety warnings documented. |
| `.gitignore` | New — excludes `__pycache__`, `dist/`, `build/`, `hotkeys.json`. |
