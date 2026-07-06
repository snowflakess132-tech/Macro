"""
events.py — Event data classes for the Macro Recorder.

Defines the structured event types that are recorded and played back,
including mouse movements, clicks, scrolls, and keyboard actions.

PATCHED:
  - key_press / key_release factories accept an optional virtual key
    code (vk) so Ctrl+letter combos can be replayed correctly.
"""

from dataclasses import dataclass, field, asdict
from enum import Enum
from typing import Any, Optional


class EventType(Enum):
    """Types of recordable macro events."""
    MOUSE_MOVE = "mouse_move"
    MOUSE_CLICK = "mouse_click"
    MOUSE_SCROLL = "mouse_scroll"
    KEY_PRESS = "key_press"
    KEY_RELEASE = "key_release"


@dataclass
class MacroEvent:
    """
    A single recorded macro event.

    Attributes:
        event_type: The type of event (mouse move, click, key press, etc.)
        timestamp: Time in seconds since recording started (float, high precision)
        data: Dictionary of event-specific data
    """
    event_type: EventType
    timestamp: float
    data: dict = field(default_factory=dict)

    def to_dict(self) -> dict:
        """Serialize the event to a JSON-compatible dictionary."""
        return {
            "event_type": self.event_type.value,
            "timestamp": self.timestamp,
            "data": self.data,
        }

    @classmethod
    def from_dict(cls, d: dict) -> "MacroEvent":
        """Deserialize an event from a dictionary."""
        return cls(
            event_type=EventType(d["event_type"]),
            timestamp=d["timestamp"],
            data=d.get("data", {}),
        )

    # ── Factory methods for creating specific event types ──

    @classmethod
    def mouse_move(cls, timestamp: float, x: int, y: int) -> "MacroEvent":
        """Create a mouse movement event."""
        return cls(
            event_type=EventType.MOUSE_MOVE,
            timestamp=timestamp,
            data={"x": x, "y": y},
        )

    @classmethod
    def mouse_click(
        cls, timestamp: float, x: int, y: int, button: str, pressed: bool
    ) -> "MacroEvent":
        """Create a mouse click (press or release) event."""
        return cls(
            event_type=EventType.MOUSE_CLICK,
            timestamp=timestamp,
            data={"x": x, "y": y, "button": button, "pressed": pressed},
        )

    @classmethod
    def mouse_scroll(
        cls, timestamp: float, x: int, y: int, dx: int, dy: int
    ) -> "MacroEvent":
        """Create a mouse scroll event."""
        return cls(
            event_type=EventType.MOUSE_SCROLL,
            timestamp=timestamp,
            data={"x": x, "y": y, "dx": dx, "dy": dy},
        )

    @classmethod
    def key_press(
        cls,
        timestamp: float,
        key: str,
        key_char: Optional[str] = None,
        is_special: bool = False,
        vk: Optional[int] = None,
    ) -> "MacroEvent":
        """Create a key press event."""
        return cls(
            event_type=EventType.KEY_PRESS,
            timestamp=timestamp,
            data={"key": key, "key_char": key_char, "is_special": is_special, "vk": vk},
        )

    @classmethod
    def key_release(
        cls,
        timestamp: float,
        key: str,
        key_char: Optional[str] = None,
        is_special: bool = False,
        vk: Optional[int] = None,
    ) -> "MacroEvent":
        """Create a key release event."""
        return cls(
            event_type=EventType.KEY_RELEASE,
            timestamp=timestamp,
            data={"key": key, "key_char": key_char, "is_special": is_special, "vk": vk},
        )


@dataclass
class MacroSettings:
    """
    Playback settings associated with a macro recording.

    Attributes:
        repeat_count:        Number of times to replay the macro.
        speed_min:           Minimum random playback speed (percentage, e.g. 100).
        speed_max:           Maximum random playback speed (percentage, e.g. 100).
        h_deviation_min:     Horizontal mouse deviation minimum (pixels).
        h_deviation_max:     Horizontal mouse deviation maximum (pixels).
        v_deviation_min:     Vertical mouse deviation minimum (pixels).
        v_deviation_max:     Vertical mouse deviation maximum (pixels).
        h_deviation_whole:   Apply horizontal deviation to whole playback (vs. per-event).
        v_deviation_whole:   Apply vertical deviation to whole playback (vs. per-event).
        delay_min:           Minimum random delay between playbacks (minutes).
        delay_max:           Maximum random delay between playbacks (minutes).
        record_mouse:        Whether mouse events were recorded.
        record_keyboard:     Whether keyboard events were recorded.
    """
    repeat_count: int = 1
    speed_min: float = 100.0
    speed_max: float = 100.0
    h_deviation_min: float = 0.0
    h_deviation_max: float = 0.0
    v_deviation_min: float = 0.0
    v_deviation_max: float = 0.0
    h_deviation_whole: bool = True
    v_deviation_whole: bool = True
    delay_min: float = 0.0
    delay_max: float = 0.0
    record_mouse: bool = True
    record_keyboard: bool = False

    def to_dict(self) -> dict:
        """Serialize settings to a JSON-compatible dictionary."""
        return asdict(self)

    @classmethod
    def from_dict(cls, d: dict) -> "MacroSettings":
        """Deserialize settings from a dictionary."""
        return cls(**{k: v for k, v in d.items() if k in cls.__dataclass_fields__})
