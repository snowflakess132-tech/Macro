"""
recorder.py — Recording engine for the Macro Recorder.

Captures mouse and keyboard events using pynput listeners,
stores them as MacroEvent objects with high-precision timestamps.

PATCHED:
  - Mouse-move events are sampled (max ~60/sec) instead of every pixel,
    preventing unbounded memory growth and event floods.
  - stop() joins listener threads and returns a COPY of the event list
    (previously it returned the internal list, which start() later
    cleared in place, wiping the caller's macro).
  - Unmatched key presses/releases (e.g. the stop-recording hotkey held
    down when recording ends) are stripped on stop(), so playback can
    never leave modifier keys stuck system-wide.
  - Virtual key codes (vk) are recorded so Ctrl+letter combos replay
    correctly (pynput reports key.char as a control character like
    '\\x01' when Ctrl is held).
"""

import time
import threading
from typing import Callable, List, Optional

from pynput import mouse, keyboard

from events import MacroEvent, EventType


# Minimum seconds between recorded mouse-move events (~60 Hz sampling).
MOVE_SAMPLE_INTERVAL = 1.0 / 60.0


class MacroRecorder:
    """
    Records mouse and keyboard actions into a list of MacroEvent objects.

    The recorder runs pynput listeners in background threads so it never
    blocks the GUI.  A callback is invoked on each new event to let the
    UI update its event counter in real time.
    """

    def __init__(self, on_event: Optional[Callable[[MacroEvent], None]] = None):
        """
        Args:
            on_event: Optional callback invoked on each recorded event.
                      NOTE: called from the listener thread — must be cheap
                      and must NOT touch tkinter.
        """
        self._on_event = on_event
        self._events: List[MacroEvent] = []
        self._start_time: float = 0.0
        self._recording: bool = False
        self._record_mouse: bool = True
        self._record_keyboard: bool = False
        self._mouse_listener: Optional[mouse.Listener] = None
        self._keyboard_listener: Optional[keyboard.Listener] = None
        self._last_move_time: float = 0.0
        self._lock = threading.Lock()

    # ── Public API ──────────────────────────────────────────

    @property
    def is_recording(self) -> bool:
        return self._recording

    @property
    def event_count(self) -> int:
        with self._lock:
            return len(self._events)

    def start(self, record_mouse: bool = True, record_keyboard: bool = False) -> None:
        """Start recording events."""
        if self._recording:
            return

        self._record_mouse = record_mouse
        self._record_keyboard = record_keyboard
        with self._lock:
            self._events = []  # new list — never clear a list a caller may hold
        self._last_move_time = 0.0
        self._start_time = time.perf_counter()
        self._recording = True

        if self._record_mouse:
            self._mouse_listener = mouse.Listener(
                on_move=self._on_mouse_move,
                on_click=self._on_mouse_click,
                on_scroll=self._on_mouse_scroll,
            )
            self._mouse_listener.start()

        if self._record_keyboard:
            self._keyboard_listener = keyboard.Listener(
                on_press=self._on_key_press,
                on_release=self._on_key_release,
            )
            self._keyboard_listener.start()

    def stop(self) -> List[MacroEvent]:
        """Stop recording and return a copy of the captured events."""
        if not self._recording:
            with self._lock:
                return list(self._events)

        self._recording = False

        if self._mouse_listener is not None:
            self._mouse_listener.stop()
            self._mouse_listener.join()
            self._mouse_listener = None

        if self._keyboard_listener is not None:
            self._keyboard_listener.stop()
            self._keyboard_listener.join()
            self._keyboard_listener = None

        with self._lock:
            self._strip_unmatched_key_events()
            return list(self._events)

    def get_events(self) -> List[MacroEvent]:
        """Return a copy of the currently recorded events."""
        with self._lock:
            return list(self._events)

    def clear(self) -> None:
        """Clear all recorded events."""
        with self._lock:
            self._events = []

    # ── Internal helpers ────────────────────────────────────

    def _strip_unmatched_key_events(self) -> None:
        """
        Remove key presses that never get released within the recording
        (e.g. the Ctrl/Shift of the stop-recording hotkey) and releases
        that were never pressed (e.g. releasing the start-recording
        hotkey just after recording began).  Replaying such events would
        leave modifier keys stuck system-wide.

        Must be called with self._lock held.
        """
        outstanding: dict = {}   # key string -> list of press indices
        to_remove: set = set()

        for i, ev in enumerate(self._events):
            if ev.event_type == EventType.KEY_PRESS:
                outstanding.setdefault(ev.data.get("key"), []).append(i)
            elif ev.event_type == EventType.KEY_RELEASE:
                stack = outstanding.get(ev.data.get("key"))
                if stack:
                    stack.pop()
                else:
                    to_remove.add(i)  # release with no matching press

        for indices in outstanding.values():
            to_remove.update(indices)  # presses never released

        if to_remove:
            self._events = [
                ev for i, ev in enumerate(self._events) if i not in to_remove
            ]

    def _elapsed(self) -> float:
        """Seconds elapsed since recording started."""
        return time.perf_counter() - self._start_time

    def _add_event(self, event: MacroEvent) -> None:
        """Thread-safe event append + notify callback."""
        with self._lock:
            self._events.append(event)
        if self._on_event:
            try:
                self._on_event(event)
            except Exception:
                pass  # Don't crash the listener thread on callback errors

    # ── Mouse callbacks ─────────────────────────────────────

    def _on_mouse_move(self, x: int, y: int) -> None:
        if not self._recording:
            return
        # Sample moves — recording every 1-px move floods memory and
        # slows the low-level hook (system-wide input lag).
        now = time.perf_counter()
        if now - self._last_move_time < MOVE_SAMPLE_INTERVAL:
            return
        self._last_move_time = now
        self._add_event(MacroEvent.mouse_move(self._elapsed(), x, y))

    def _on_mouse_click(self, x: int, y: int, button, pressed: bool) -> None:
        if not self._recording:
            return
        # Record the exact position of clicks even if the preceding move
        # was dropped by sampling.
        self._add_event(MacroEvent.mouse_move(self._elapsed(), x, y))
        self._add_event(
            MacroEvent.mouse_click(self._elapsed(), x, y, button.name, pressed)
        )

    def _on_mouse_scroll(self, x: int, y: int, dx: int, dy: int) -> None:
        if not self._recording:
            return
        self._add_event(MacroEvent.mouse_scroll(self._elapsed(), x, y, dx, dy))

    # ── Keyboard callbacks ──────────────────────────────────

    def _key_to_str(self, key) -> tuple:
        """
        Convert a pynput key object to (key_string, key_char, is_special, vk).
        """
        try:
            # Regular character key
            char = key.char
            vk = getattr(key, "vk", None)
            if char is None:
                # Dead/unknown key — fall back to vk representation
                return (f"vk_{vk}", None, False, vk)
            return (char, char, False, vk)
        except AttributeError:
            # Special key (Ctrl, Alt, Shift, etc.)
            vk = getattr(getattr(key, "value", None), "vk", None)
            return (key.name, None, True, vk)

    def _on_key_press(self, key) -> None:
        if not self._recording:
            return
        key_str, key_char, is_special, vk = self._key_to_str(key)
        self._add_event(
            MacroEvent.key_press(self._elapsed(), key_str, key_char, is_special, vk)
        )

    def _on_key_release(self, key) -> None:
        if not self._recording:
            return
        key_str, key_char, is_special, vk = self._key_to_str(key)
        self._add_event(
            MacroEvent.key_release(self._elapsed(), key_str, key_char, is_special, vk)
        )
