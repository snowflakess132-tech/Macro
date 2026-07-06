"""
app.py — Main application window for the Macro Recorder.

Assembles all UI panels, wires them to the core engine, and manages
the application lifecycle (menu bar, file operations, recording/playback).

PATCHED:
  - Global hotkey callbacks are marshalled onto the tkinter main thread
    with self.after(0, ...).  Previously they ran tkinter code (dialogs,
    widget updates) directly on the keyboard hook thread — tkinter is
    not thread-safe, and on Windows a blocked low-level keyboard hook
    stalls ALL keyboard input system-wide.  This was the main cause of
    "can't press any keys after running for a while".
  - The event counter is updated by a 100 ms polling loop instead of
    scheduling an after() callback for EVERY recorded event (mouse
    moves fire hundreds of times per second and flooded the Tk queue).
  - Hotkey-capture results are marshalled to the main thread too.
  - Escape is now a genuine GLOBAL emergency stop during playback
    (pynput listener), matching what the About dialog promises — the
    old bind_all only worked while the app window had focus, which it
    never has during playback.
"""

import os
import tkinter as tk
from tkinter import ttk, messagebox, filedialog
from typing import List, Optional

from pynput import keyboard as pynput_keyboard

from events import MacroEvent, MacroSettings
from recorder import MacroRecorder
from player import MacroPlayer, PlaybackState
from hotkey_manager import HotkeyManager
from macro_file import save_macro, load_macro, get_file_filter

from ui.toolbar import Toolbar
from ui.recording_panel import RecordingPanel
from ui.playback_panel import PlaybackPanel
from ui.speed_panel import SpeedPanel
from ui.deviation_panel import DeviationPanel
from ui.delay_panel import DelayPanel
from ui.shortcut_panel import ShortcutPanel
from ui.statusbar import StatusBar


# How often (ms) the GUI polls the recorder for the event count.
COUNTER_POLL_MS = 100


class MacroRecorderApp(tk.Tk):
    """
    Main application window — the root tkinter widget.

    Lays out all panels matching the reference screenshot, and
    connects UI events to the Recorder, Player, and HotkeyManager.
    """

    def __init__(self):
        super().__init__()

        self.title("Macro Recorder - Untitled")
        self.resizable(True, True)
        self.minsize(470, 520)

        # Current file path (None = untitled)
        self._current_file: Optional[str] = None
        self._unsaved_changes: bool = False

        # Core engines.
        # NOTE: no per-event callback — the counter is polled every 100 ms
        # instead, so recording mouse moves can't flood the Tk event queue.
        self._recorder = MacroRecorder(on_event=None)
        self._player = MacroPlayer(
            on_status=self._on_playback_status,
            on_complete=self._on_playback_complete,
        )
        self._hotkey_manager = HotkeyManager(config_dir=os.getcwd())

        # Recorded events
        self._events: List[MacroEvent] = []

        # Global Escape listener, active only during playback
        self._esc_listener: Optional[pynput_keyboard.Listener] = None

        # Build the GUI
        self._build_menu()
        self._build_ui()
        self._setup_hotkeys()
        self._bind_shortcuts()

        # Center on screen
        self.update_idletasks()
        w = self.winfo_width()
        h = self.winfo_height()
        x = (self.winfo_screenwidth() // 2) - (w // 2)
        y = (self.winfo_screenheight() // 2) - (h // 2)
        self.geometry(f"+{x}+{y}")

        # Handle window close
        self.protocol("WM_DELETE_WINDOW", self._on_close)

    # ── Menu Bar ────────────────────────────────────────────

    def _build_menu(self) -> None:
        menubar = tk.Menu(self)

        # File menu
        file_menu = tk.Menu(menubar, tearoff=0)
        file_menu.add_command(label="New", command=self._file_new, accelerator="Ctrl+N")
        file_menu.add_command(label="Open...", command=self._file_open, accelerator="Ctrl+O")
        file_menu.add_separator()
        file_menu.add_command(label="Save", command=self._file_save, accelerator="Ctrl+S")
        file_menu.add_command(label="Save As...", command=self._file_save_as)
        file_menu.add_separator()
        file_menu.add_command(label="Exit", command=self._on_close)
        menubar.add_cascade(label="File", menu=file_menu)

        # View menu
        view_menu = tk.Menu(menubar, tearoff=0)
        view_menu.add_command(label="Reset Settings", command=self._reset_settings)
        menubar.add_cascade(label="View", menu=view_menu)

        # Help menu
        help_menu = tk.Menu(menubar, tearoff=0)
        help_menu.add_command(label="About", command=self._show_about)
        help_menu.add_command(label="Keyboard Shortcuts", command=self._show_shortcuts_help)
        menubar.add_cascade(label="Help", menu=help_menu)

        self.config(menu=menubar)

    # ── UI Layout ───────────────────────────────────────────

    def _build_ui(self) -> None:
        # Toolbar
        self._toolbar = Toolbar(
            self,
            on_new=self._file_new,
            on_open=self._file_open,
            on_save=self._file_save,
            on_help=self._show_about,
        )
        self._toolbar.pack(fill=tk.X)

        # Main content frame
        content = ttk.Frame(self)
        content.pack(fill=tk.BOTH, expand=True, padx=5, pady=5)

        # Recording panel
        self._recording_panel = RecordingPanel(
            content,
            on_start=self._start_recording,
            on_stop=self._stop_recording,
        )
        self._recording_panel.pack(fill=tk.X, pady=(0, 5))

        # Playback panel
        self._playback_panel = PlaybackPanel(
            content,
            on_play=self._toggle_playback,
        )
        self._playback_panel.pack(fill=tk.X, pady=(0, 5))

        # Speed panel
        self._speed_panel = SpeedPanel(content)
        self._speed_panel.pack(fill=tk.X, pady=(0, 5))

        # Deviation panel
        self._deviation_panel = DeviationPanel(content)
        self._deviation_panel.pack(fill=tk.X, pady=(0, 5))

        # Delay panel
        self._delay_panel = DelayPanel(content)
        self._delay_panel.pack(fill=tk.X, pady=(0, 5))

        # Shortcut panel
        self._shortcut_panel = ShortcutPanel(
            content,
            on_save_hotkey=self._save_hotkey,
            on_clear_hotkey=self._clear_hotkey,
        )
        self._shortcut_panel.pack(fill=tk.X, pady=(0, 5))

        # Status bar
        self._statusbar = StatusBar(self)
        self._statusbar.pack(fill=tk.X, side=tk.BOTTOM)

    # ── Keyboard shortcuts ──────────────────────────────────

    def _bind_shortcuts(self) -> None:
        self.bind_all("<Control-n>", lambda e: self._file_new())
        self.bind_all("<Control-o>", lambda e: self._file_open())
        self.bind_all("<Control-s>", lambda e: self._file_save())

    # ── Global hotkey setup ─────────────────────────────────

    def _setup_hotkeys(self) -> None:
        """
        Set up hotkey callbacks and register existing hotkeys.

        CRITICAL: hotkey callbacks fire on the keyboard hook thread.
        Tkinter is not thread-safe, and blocking a Windows low-level
        keyboard hook freezes keyboard input for the entire system.
        Every callback therefore only schedules work on the main thread
        via self.after(0, ...) and returns immediately.
        """
        self._hotkey_manager.set_callback(
            "start_stop_recording",
            lambda: self.after(0, self._toggle_recording),
        )
        self._hotkey_manager.set_callback(
            "start_stop_playback",
            lambda: self.after(0, self._toggle_playback),
        )
        self._hotkey_manager.set_callback(
            "pause_resume_playback",
            lambda: self.after(0, self._toggle_pause),
        )
        self._hotkey_manager.register_all()

        # Update shortcut panel display
        for action in ["start_stop_recording", "start_stop_playback", "pause_resume_playback"]:
            combo = self._hotkey_manager.get_hotkey(action)
            if combo:
                self._shortcut_panel.update_hotkey_display(action, combo)

    def _save_hotkey(self, action: str) -> None:
        """Handle Save button in shortcut panel — capture next key combo."""
        messagebox.showinfo(
            "Capture Hotkey",
            f"Press the desired key combination now.\n"
            f"The next key you press will be assigned as the hotkey.",
        )
        # Capture callback arrives on a background thread — marshal it.
        self._hotkey_manager.start_capture(
            lambda combo: self.after(0, self._on_hotkey_captured, action, combo)
        )

    def _on_hotkey_captured(self, action: str, combo: str) -> None:
        """Called (on the main thread) when a hotkey has been captured."""
        self._hotkey_manager.set_hotkey(action, combo)
        self._shortcut_panel.update_hotkey_display(action, combo)

    def _clear_hotkey(self, action: str) -> None:
        """Handle Clr button in shortcut panel."""
        self._hotkey_manager.clear_hotkey(action)

    # ── Recording controls ──────────────────────────────────

    def _toggle_recording(self) -> None:
        """Toggle recording on/off (used by global hotkey)."""
        if self._recorder.is_recording:
            self._stop_recording()
        else:
            self._start_recording()

    def _start_recording(self) -> None:
        """Start recording mouse/keyboard events."""
        if self._recorder.is_recording:
            return
        if self._player.is_playing:
            messagebox.showwarning("Warning", "Cannot record while playback is active.")
            return

        record_mouse = self._playback_panel.record_mouse.get()
        record_keyboard = self._playback_panel.record_keyboard.get()

        if not record_mouse and not record_keyboard:
            messagebox.showwarning(
                "Warning",
                "Please select at least one of 'Record Mouse' or 'Record Keyboard'.",
            )
            return

        self._recording_panel.reset_count()
        self._recorder.start(
            record_mouse=record_mouse,
            record_keyboard=record_keyboard,
        )
        self._recording_panel.set_recording(True)
        self._unsaved_changes = True
        self._update_title()
        self._poll_event_count()

    def _poll_event_count(self) -> None:
        """
        Update the event counter every COUNTER_POLL_MS while recording.
        Replaces the old per-event after(0) calls that flooded the Tk
        queue (mouse moves arrive hundreds of times per second).
        """
        if not self._recorder.is_recording:
            return
        self._recording_panel.update_count(self._recorder.event_count)
        self.after(COUNTER_POLL_MS, self._poll_event_count)

    def _stop_recording(self) -> None:
        """Stop recording and store the events."""
        if not self._recorder.is_recording:
            return

        self._events = self._recorder.stop()
        self._recording_panel.set_recording(False)
        self._recording_panel.update_count(len(self._events))

    # ── Playback controls ───────────────────────────────────

    def _toggle_playback(self) -> None:
        """Toggle playback on/off."""
        if self._player.is_playing:
            self._player.stop()
            return

        self._start_playback()

    def _start_playback(self) -> None:
        """Start playing back recorded events."""
        if self._recorder.is_recording:
            messagebox.showwarning("Warning", "Cannot play while recording is active.")
            return

        if not self._events:
            messagebox.showinfo("Info", "No events recorded. Record a macro first.")
            return

        settings = self._gather_settings()
        self._playback_panel.set_playing(True)
        self._start_escape_listener()
        self._player.play(self._events, settings)

    def _start_escape_listener(self) -> None:
        """Start a global Escape listener so emergency stop works even
        when the app window is not focused (it never is during playback)."""
        self._stop_escape_listener()

        def on_press(key):
            if key == pynput_keyboard.Key.esc:
                self._player.stop()

        self._esc_listener = pynput_keyboard.Listener(on_press=on_press)
        self._esc_listener.start()

    def _stop_escape_listener(self) -> None:
        if self._esc_listener is not None:
            self._esc_listener.stop()
            self._esc_listener = None

    def _toggle_pause(self) -> None:
        """Toggle pause/resume during playback."""
        self._player.toggle_pause()

    def _on_playback_status(
        self, state: PlaybackState, current: int, total: int
    ) -> None:
        """Called from the player thread on status changes."""
        pass  # Could update a label showing "Playing 2/5" etc.

    def _on_playback_complete(self) -> None:
        """Called (from the playback thread) when playback finishes."""
        self.after(0, self._playback_panel.set_playing, False)
        self.after(0, self._stop_escape_listener)

    # ── Settings gathering ──────────────────────────────────

    def _gather_settings(self) -> MacroSettings:
        """Read all UI controls and build a MacroSettings object."""
        return MacroSettings(
            repeat_count=max(1, self._playback_panel.repeat_count.get()),
            speed_min=self._speed_panel.speed_min.get(),
            speed_max=self._speed_panel.speed_max.get(),
            h_deviation_min=self._deviation_panel.h_dev_min.get(),
            h_deviation_max=self._deviation_panel.h_dev_max.get(),
            v_deviation_min=self._deviation_panel.v_dev_min.get(),
            v_deviation_max=self._deviation_panel.v_dev_max.get(),
            h_deviation_whole=self._deviation_panel.h_whole.get(),
            v_deviation_whole=self._deviation_panel.v_whole.get(),
            delay_min=self._delay_panel.delay_min.get(),
            delay_max=self._delay_panel.delay_max.get(),
            record_mouse=self._playback_panel.record_mouse.get(),
            record_keyboard=self._playback_panel.record_keyboard.get(),
        )

    def _reset_settings(self) -> None:
        """Reset all settings to defaults."""
        defaults = MacroSettings()
        self._playback_panel.repeat_count.set(defaults.repeat_count)
        self._playback_panel.record_mouse.set(defaults.record_mouse)
        self._playback_panel.record_keyboard.set(defaults.record_keyboard)
        self._speed_panel.speed_min.set(defaults.speed_min)
        self._speed_panel.speed_max.set(defaults.speed_max)
        self._deviation_panel.h_dev_min.set(defaults.h_deviation_min)
        self._deviation_panel.h_dev_max.set(defaults.h_deviation_max)
        self._deviation_panel.v_dev_min.set(defaults.v_deviation_min)
        self._deviation_panel.v_dev_max.set(defaults.v_deviation_max)
        self._deviation_panel.h_whole.set(defaults.h_deviation_whole)
        self._deviation_panel.v_whole.set(defaults.v_deviation_whole)
        self._delay_panel.delay_min.set(defaults.delay_min)
        self._delay_panel.delay_max.set(defaults.delay_max)

    # ── File operations ─────────────────────────────────────

    def _update_title(self) -> None:
        """Update the window title with current filename and unsaved indicator."""
        name = os.path.basename(self._current_file) if self._current_file else "Untitled"
        modified = " *" if self._unsaved_changes else ""
        self.title(f"Macro Recorder - {name}{modified}")

    def _file_new(self) -> None:
        """Create a new (empty) macro."""
        if self._unsaved_changes:
            result = messagebox.askyesnocancel(
                "Unsaved Changes",
                "You have unsaved changes. Save before creating a new macro?",
            )
            if result is None:  # Cancel
                return
            if result:  # Yes
                self._file_save()

        self._events = []
        self._current_file = None
        self._unsaved_changes = False
        self._recording_panel.reset_count()
        self._reset_settings()
        self._update_title()

    def _file_open(self) -> None:
        """Open a macro file."""
        filepath = filedialog.askopenfilename(
            title="Open Macro",
            filetypes=get_file_filter(),
            defaultextension=".json",
        )
        if not filepath:
            return

        try:
            events, settings = load_macro(filepath)
            self._events = events
            self._current_file = filepath
            self._unsaved_changes = False

            # Apply loaded settings to UI
            self._apply_settings(settings)
            self._recording_panel.update_count(len(events))
            self._update_title()
        except Exception as e:
            messagebox.showerror("Error", f"Failed to open file:\n{e}")

    def _file_save(self) -> None:
        """Save the current macro."""
        if self._current_file:
            self._save_to_file(self._current_file)
        else:
            self._file_save_as()

    def _file_save_as(self) -> None:
        """Save the current macro to a new file."""
        filepath = filedialog.asksaveasfilename(
            title="Save Macro As",
            filetypes=get_file_filter(),
            defaultextension=".json",
        )
        if not filepath:
            return
        self._save_to_file(filepath)

    def _save_to_file(self, filepath: str) -> None:
        """Write the macro to the given file path."""
        try:
            settings = self._gather_settings()
            save_macro(filepath, self._events, settings)
            self._current_file = filepath
            self._unsaved_changes = False
            self._update_title()
        except Exception as e:
            messagebox.showerror("Error", f"Failed to save file:\n{e}")

    def _apply_settings(self, settings: MacroSettings) -> None:
        """Apply a MacroSettings object to all UI controls."""
        self._playback_panel.repeat_count.set(settings.repeat_count)
        self._playback_panel.record_mouse.set(settings.record_mouse)
        self._playback_panel.record_keyboard.set(settings.record_keyboard)
        self._speed_panel.speed_min.set(settings.speed_min)
        self._speed_panel.speed_max.set(settings.speed_max)
        self._deviation_panel.h_dev_min.set(settings.h_deviation_min)
        self._deviation_panel.h_dev_max.set(settings.h_deviation_max)
        self._deviation_panel.v_dev_min.set(settings.v_deviation_min)
        self._deviation_panel.v_dev_max.set(settings.v_deviation_max)
        self._deviation_panel.h_whole.set(settings.h_deviation_whole)
        self._deviation_panel.v_whole.set(settings.v_deviation_whole)
        self._delay_panel.delay_min.set(settings.delay_min)
        self._delay_panel.delay_max.set(settings.delay_max)

    # ── Help dialogs ────────────────────────────────────────

    def _show_about(self) -> None:
        messagebox.showinfo(
            "About Macro Recorder",
            "Macro Recorder v1.1\n\n"
            "Record and playback mouse and keyboard actions.\n\n"
            "Features:\n"
            "• Record mouse movements, clicks, and scrolls\n"
            "• Record keyboard input\n"
            "• Adjustable playback speed\n"
            "• Mouse movement deviation\n"
            "• Configurable global hotkeys\n"
            "• Save/load macros to file\n\n"
            "Press Escape during playback to emergency stop.",
        )

    def _show_shortcuts_help(self) -> None:
        messagebox.showinfo(
            "Keyboard Shortcuts",
            "Application Shortcuts:\n"
            "  Ctrl+N    New macro\n"
            "  Ctrl+O    Open macro\n"
            "  Ctrl+S    Save macro\n\n"
            "Global Hotkeys:\n"
            "  Configure in the Shortcut Keys panel.\n"
            "  These work even when the app is not focused.\n\n"
            "Safety:\n"
            "  Press Escape to immediately stop playback\n"
            "  (works even when the app is not focused).",
        )

    # ── Window lifecycle ────────────────────────────────────

    def _on_close(self) -> None:
        """Handle window close — prompt to save if needed."""
        if self._recorder.is_recording:
            self._stop_recording()

        if self._player.is_playing:
            self._player.stop()

        if self._unsaved_changes:
            result = messagebox.askyesnocancel(
                "Unsaved Changes",
                "You have unsaved changes. Save before closing?",
            )
            if result is None:
                return
            if result:
                self._file_save()

        self._stop_escape_listener()
        self._hotkey_manager.unregister_all()
        self.destroy()
