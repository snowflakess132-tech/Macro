"""
hotkey_manager.py — Global hotkey registration and management.

Uses the `keyboard` library to register system-wide hotkeys for
controlling recording, playback, and pause/resume.

PATCHED:
  - Removed dead/duplicated code in start_capture (the unused
    on_key_event inner function).
  - cancel_capture now discards the callback so a late read_hotkey
    result can't fire a stale callback.
  - IMPORTANT (fixed in app.py): hotkey callbacks run on the keyboard
    library's low-level hook thread.  They must NEVER call tkinter
    directly — on Windows a blocked WH_KEYBOARD_LL hook stalls ALL
    keyboard input system-wide.  app.py now wraps every callback in
    widget.after(0, ...) before passing it here.
"""

import json
import os
import threading
from typing import Callable, Dict, Optional

try:
    import keyboard as kb
    HAS_KEYBOARD = True
except ImportError:
    HAS_KEYBOARD = False


# Actions that can have hotkeys bound
HOTKEY_ACTIONS = [
    "start_stop_recording",
    "start_stop_playback",
    "pause_resume_playback",
]

CONFIG_FILENAME = "hotkeys.json"


class HotkeyManager:
    """
    Manages global hotkey registration for the Macro Recorder.

    Each action (recording, playback, pause) can have one hotkey assigned.
    Hotkeys are persisted to a JSON config file so they survive restarts.
    """

    def __init__(self, config_dir: Optional[str] = None):
        """
        Args:
            config_dir: Directory to store the hotkey config file.
                        Defaults to the current working directory.
        """
        self._config_dir = config_dir or os.getcwd()
        self._hotkeys: Dict[str, str] = {}         # action -> key combo string
        self._callbacks: Dict[str, Callable] = {}   # action -> callback function
        self._registered: Dict[str, object] = {}    # action -> keyboard hook handle
        self._capturing: bool = False
        self._capture_callback: Optional[Callable[[str], None]] = None
        self._lock = threading.Lock()

        self.load_config()

    # ── Public API ──────────────────────────────────────────

    def set_callback(self, action: str, callback: Callable) -> None:
        """
        Set the callback function for a hotkey action.

        WARNING: the callback is invoked on the keyboard hook thread.
        It must be fast and must not touch tkinter — marshal to the GUI
        thread with widget.after(0, ...) inside the callback.

        Args:
            action:   One of HOTKEY_ACTIONS.
            callback: Function to call when the hotkey is triggered.
        """
        if action not in HOTKEY_ACTIONS:
            raise ValueError(f"Unknown action: {action}")
        self._callbacks[action] = callback

    def set_hotkey(self, action: str, key_combo: str) -> None:
        """
        Register a global hotkey for an action.

        Args:
            action:    One of HOTKEY_ACTIONS.
            key_combo: Key combination string (e.g. "ctrl+shift+r").
        """
        if action not in HOTKEY_ACTIONS:
            raise ValueError(f"Unknown action: {action}")

        # Unregister previous hotkey for this action
        self.clear_hotkey(action)

        self._hotkeys[action] = key_combo

        if HAS_KEYBOARD and action in self._callbacks:
            try:
                handle = kb.add_hotkey(key_combo, self._callbacks[action])
                self._registered[action] = handle
            except Exception:
                pass  # May fail without admin privileges

        self.save_config()

    def clear_hotkey(self, action: str) -> None:
        """Remove the hotkey for an action."""
        if action in self._registered and HAS_KEYBOARD:
            try:
                kb.remove_hotkey(self._registered[action])
            except Exception:
                pass
            del self._registered[action]

        if action in self._hotkeys:
            del self._hotkeys[action]
            self.save_config()

    def get_hotkey(self, action: str) -> Optional[str]:
        """Get the current hotkey string for an action, or None."""
        return self._hotkeys.get(action)

    def register_all(self) -> None:
        """Re-register all hotkeys (e.g. after loading config)."""
        if not HAS_KEYBOARD:
            return
        for action, combo in list(self._hotkeys.items()):
            if action in self._callbacks:
                try:
                    if action in self._registered:
                        kb.remove_hotkey(self._registered[action])
                    handle = kb.add_hotkey(combo, self._callbacks[action])
                    self._registered[action] = handle
                except Exception:
                    pass

    def unregister_all(self) -> None:
        """Unregister all global hotkeys."""
        if not HAS_KEYBOARD:
            return
        for action in list(self._registered.keys()):
            try:
                kb.remove_hotkey(self._registered[action])
            except Exception:
                pass
        self._registered.clear()

    # ── Key capture (for the "Save" button) ─────────────────

    def start_capture(self, callback: Callable[[str], None]) -> None:
        """
        Start capturing the next key combination.

        When the user presses a key combo, `callback(key_combo_string)` is
        called (from a background thread) and capture mode ends.
        The caller must marshal any GUI work back to the main thread.
        """
        if not HAS_KEYBOARD:
            callback("None")
            return

        self._capturing = True
        self._capture_callback = callback

        def capture_thread():
            try:
                combo = kb.read_hotkey(suppress=False)
                cb = self._capture_callback
                if self._capturing and cb:
                    cb(combo)
            except Exception:
                cb = self._capture_callback
                if cb:
                    cb("None")
            finally:
                self._capturing = False
                self._capture_callback = None

        t = threading.Thread(target=capture_thread, daemon=True)
        t.start()

    def cancel_capture(self) -> None:
        """Cancel ongoing key capture (a stale result will be discarded)."""
        self._capturing = False
        self._capture_callback = None

    # ── Persistence ─────────────────────────────────────────

    def save_config(self) -> None:
        """Save hotkey configuration to disk."""
        filepath = os.path.join(self._config_dir, CONFIG_FILENAME)
        try:
            with open(filepath, "w", encoding="utf-8") as f:
                json.dump(self._hotkeys, f, indent=2)
        except Exception:
            pass

    def load_config(self) -> None:
        """Load hotkey configuration from disk."""
        filepath = os.path.join(self._config_dir, CONFIG_FILENAME)
        try:
            with open(filepath, "r", encoding="utf-8") as f:
                self._hotkeys = json.load(f)
        except (FileNotFoundError, json.JSONDecodeError):
            self._hotkeys = {}
