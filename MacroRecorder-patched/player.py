"""
player.py — Playback engine for the Macro Recorder.

Replays recorded macro events using pynput controllers, with support for
repeat count, random speed variation, mouse deviation, and inter-playback
delays.  Runs in a background thread with pause/resume/stop controls.

PATCHED:
  - Tracks every key and mouse button it presses, and releases them ALL
    in a finally block.  Previously, stopping playback mid-run (or a
    macro containing an unmatched key press) left modifiers like Ctrl or
    Shift held down system-wide — making the keyboard appear dead.
  - _precision_sleep busy-wait window reduced from 5 ms to 1 ms.  Mouse
    move gaps are typically <20 ms, so the old version spent much of a
    long playback spinning a CPU core.
  - stop() only acts while playback is active.
  - Control-character key data (Ctrl+letter recordings) replays via
    virtual key code instead of typing garbage.
"""

import time
import random
import threading
from enum import Enum
from typing import Callable, List, Optional

from pynput.mouse import Controller as MouseController, Button
from pynput.keyboard import Controller as KeyboardController, Key, KeyCode

from events import MacroEvent, MacroSettings, EventType


class PlaybackState(Enum):
    IDLE = "idle"
    PLAYING = "playing"
    PAUSED = "paused"
    STOPPING = "stopping"


class MacroPlayer:
    """
    Replays a list of MacroEvent objects with configurable speed,
    deviation, repeat, and delay settings.
    """

    def __init__(
        self,
        on_status: Optional[Callable[[PlaybackState, int, int], None]] = None,
        on_complete: Optional[Callable[[], None]] = None,
    ):
        """
        Args:
            on_status:   Callback(state, current_repeat, total_repeats) for UI updates.
            on_complete: Callback when all playback iterations finish.
                         NOTE: called from the playback thread — must not
                         touch tkinter directly (use widget.after()).
        """
        self._on_status = on_status
        self._on_complete = on_complete
        self._mouse = MouseController()
        self._keyboard = KeyboardController()
        self._state = PlaybackState.IDLE
        self._thread: Optional[threading.Thread] = None
        self._pause_event = threading.Event()
        self._pause_event.set()  # Not paused initially
        self._lock = threading.Lock()
        # Everything currently held down by playback — released on exit.
        self._pressed_keys: set = set()
        self._pressed_buttons: set = set()

    # ── Public API ──────────────────────────────────────────

    @property
    def state(self) -> PlaybackState:
        return self._state

    @property
    def is_playing(self) -> bool:
        return self._state in (PlaybackState.PLAYING, PlaybackState.PAUSED)

    def play(self, events: List[MacroEvent], settings: MacroSettings) -> None:
        """Start playback in a background thread."""
        if self.is_playing:
            return
        if not events:
            return

        # Don't let a previous thread that is still winding down overlap.
        if self._thread is not None and self._thread.is_alive():
            self._thread.join(timeout=2.0)

        self._state = PlaybackState.PLAYING
        self._pause_event.set()
        self._thread = threading.Thread(
            target=self._playback_loop,
            args=(list(events), settings),  # copy — caller may mutate its list
            daemon=True,
        )
        self._thread.start()

    def stop(self) -> None:
        """Request immediate stop of playback."""
        if not self.is_playing:
            return
        self._state = PlaybackState.STOPPING
        self._pause_event.set()  # Unblock if paused

    def pause(self) -> None:
        """Pause playback."""
        if self._state == PlaybackState.PLAYING:
            self._state = PlaybackState.PAUSED
            self._pause_event.clear()
            self._notify_status()

    def resume(self) -> None:
        """Resume paused playback."""
        if self._state == PlaybackState.PAUSED:
            self._state = PlaybackState.PLAYING
            self._pause_event.set()
            self._notify_status()

    def toggle_pause(self) -> None:
        """Toggle between paused and playing states."""
        if self._state == PlaybackState.PLAYING:
            self.pause()
        elif self._state == PlaybackState.PAUSED:
            self.resume()

    # ── Internal playback logic ─────────────────────────────

    def _notify_status(self, current_repeat: int = 0, total_repeats: int = 0) -> None:
        if self._on_status:
            try:
                self._on_status(self._state, current_repeat, total_repeats)
            except Exception:
                pass

    def _playback_loop(self, events: List[MacroEvent], settings: MacroSettings) -> None:
        """Main playback loop — runs in a background thread."""
        total = settings.repeat_count

        try:
            for iteration in range(1, total + 1):
                if self._state == PlaybackState.STOPPING:
                    break

                self._notify_status(iteration, total)

                # Calculate speed multiplier for this iteration
                speed_pct = random.uniform(settings.speed_min, settings.speed_max)
                speed_multiplier = 100.0 / max(speed_pct, 1.0)

                # Calculate deviation offsets
                h_offset = 0.0
                v_offset = 0.0
                if settings.h_deviation_whole:
                    h_offset = random.uniform(settings.h_deviation_min, settings.h_deviation_max)
                    if random.random() < 0.5:
                        h_offset = -h_offset
                if settings.v_deviation_whole:
                    v_offset = random.uniform(settings.v_deviation_min, settings.v_deviation_max)
                    if random.random() < 0.5:
                        v_offset = -v_offset

                # Replay each event
                for i, event in enumerate(events):
                    if self._state == PlaybackState.STOPPING:
                        break

                    # Wait for pause to be released
                    self._pause_event.wait()
                    if self._state == PlaybackState.STOPPING:
                        break

                    # Calculate delay to this event
                    if i > 0:
                        delay = (event.timestamp - events[i - 1].timestamp) * speed_multiplier
                        if delay > 0:
                            self._precision_sleep(delay)

                    if self._state == PlaybackState.STOPPING:
                        break

                    # Per-event deviation (if not whole-playback)
                    evt_h_offset = h_offset
                    evt_v_offset = v_offset
                    if not settings.h_deviation_whole and (settings.h_deviation_min != 0 or settings.h_deviation_max != 0):
                        evt_h_offset = random.uniform(settings.h_deviation_min, settings.h_deviation_max)
                        if random.random() < 0.5:
                            evt_h_offset = -evt_h_offset
                    if not settings.v_deviation_whole and (settings.v_deviation_min != 0 or settings.v_deviation_max != 0):
                        evt_v_offset = random.uniform(settings.v_deviation_min, settings.v_deviation_max)
                        if random.random() < 0.5:
                            evt_v_offset = -evt_v_offset

                    self._execute_event(event, evt_h_offset, evt_v_offset)

                # Release anything still held at the end of an iteration —
                # each repeat must start from a clean slate.
                self._release_all()

                # Inter-playback delay (not after the last iteration)
                if iteration < total and self._state != PlaybackState.STOPPING:
                    if settings.delay_min > 0 or settings.delay_max > 0:
                        delay_minutes = random.uniform(settings.delay_min, settings.delay_max)
                        delay_seconds = delay_minutes * 60.0
                        self._precision_sleep(delay_seconds)

        finally:
            # CRITICAL: never exit playback with keys or buttons held down.
            self._release_all()
            self._state = PlaybackState.IDLE
            self._notify_status(0, 0)
            if self._on_complete:
                try:
                    self._on_complete()
                except Exception:
                    pass

    def _release_all(self) -> None:
        """Release every key and mouse button playback is holding."""
        for key in list(self._pressed_keys):
            try:
                self._keyboard.release(key)
            except Exception:
                pass
        self._pressed_keys.clear()

        for button in list(self._pressed_buttons):
            try:
                self._mouse.release(button)
            except Exception:
                pass
        self._pressed_buttons.clear()

    def _execute_event(self, event: MacroEvent, h_offset: float, v_offset: float) -> None:
        """Execute a single macro event."""
        data = event.data

        if event.event_type == EventType.MOUSE_MOVE:
            x = int(data["x"] + h_offset)
            y = int(data["y"] + v_offset)
            self._mouse.position = (x, y)

        elif event.event_type == EventType.MOUSE_CLICK:
            x = int(data["x"] + h_offset)
            y = int(data["y"] + v_offset)
            self._mouse.position = (x, y)
            button = self._get_mouse_button(data["button"])
            if data["pressed"]:
                self._mouse.press(button)
                self._pressed_buttons.add(button)
            else:
                self._mouse.release(button)
                self._pressed_buttons.discard(button)

        elif event.event_type == EventType.MOUSE_SCROLL:
            x = int(data["x"] + h_offset)
            y = int(data["y"] + v_offset)
            self._mouse.position = (x, y)
            self._mouse.scroll(data["dx"], data["dy"])

        elif event.event_type == EventType.KEY_PRESS:
            key = self._get_key(data)
            if key is not None:
                self._keyboard.press(key)
                self._pressed_keys.add(key)

        elif event.event_type == EventType.KEY_RELEASE:
            key = self._get_key(data)
            if key is not None:
                self._keyboard.release(key)
                self._pressed_keys.discard(key)

    def _get_mouse_button(self, button_name: str) -> Button:
        """Convert a button name string back to a pynput Button."""
        button_map = {
            "left": Button.left,
            "right": Button.right,
            "middle": Button.middle,
        }
        return button_map.get(button_name, Button.left)

    def _get_key(self, data: dict):
        """Convert key data back to a pynput Key, KeyCode, or character."""
        if data.get("is_special"):
            try:
                return Key[data["key"]]
            except (KeyError, ValueError):
                return None

        key_char = data.get("key_char")
        vk = data.get("vk")

        # When Ctrl was held during recording, pynput stores the char as a
        # control character (e.g. '\x01' for Ctrl+A).  Replaying that types
        # garbage — use the virtual key code instead.
        if key_char and (len(key_char) != 1 or ord(key_char) >= 32):
            return key_char
        if vk is not None:
            return KeyCode.from_vk(vk)
        if key_char:
            return key_char
        return data.get("key")

    def _precision_sleep(self, duration: float) -> None:
        """
        High-precision sleep that checks for stop requests.
        Uses a short busy-wait only for the final ~1 ms.
        """
        if duration <= 0:
            return

        end_time = time.perf_counter() + duration

        # Coarse sleep (interruptible) for the bulk of the delay
        while True:
            if self._state == PlaybackState.STOPPING:
                return
            remaining = end_time - time.perf_counter()
            if remaining <= 0.001:
                break
            # Sleep in small chunks so we can respond to stop requests
            time.sleep(min(remaining - 0.001, 0.05))

        # Busy-wait for the last millisecond only
        while time.perf_counter() < end_time:
            if self._state == PlaybackState.STOPPING:
                return
