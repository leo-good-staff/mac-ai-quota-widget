"""Scheduling intervals, ±25% jitter, auto-refresh toggle, and macOS screen-lock detection."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
import random
from dataclasses import dataclass
import sys

from .credentials import atomic_write_json, read_json_dict
from .store import auto_refresh_path

FAST_INTERVAL_SEC = 300.0
SLOW_INTERVAL_SEC = 600.0
JITTER_RATIO = 0.25


def compute_next_interval(base_seconds: float, *, rng: random.Random | None = None) -> float:
    """Compute next poll delay in seconds with ±25% uniform jitter."""
    if base_seconds <= 0:
        raise ValueError("base_seconds must be positive")
    return float(base_seconds) * sample_jitter_factor(rng)


def sample_jitter_factor(rng: random.Random | None = None) -> float:
    generator = rng if rng is not None else random
    return generator.uniform(1.0 - JITTER_RATIO, 1.0 + JITTER_RATIO)


@dataclass
class LaneState:
    interval_sec: float
    last_at: float | None = None
    jitter_factor: float = 1.0
    retry_at: float = 0.0

    @property
    def next_due(self) -> float:
        # Changing the interval never redraws the current cycle's jitter.
        due = 0.0 if self.last_at is None else self.last_at + self.interval_sec * self.jitter_factor
        return max(due, self.retry_at)

    def schedule(self, base: float, rng: random.Random | None):
        self.last_at = base
        self.jitter_factor = sample_jitter_factor(rng)
        self.retry_at = 0.0


def is_screen_locked() -> bool:
    """Detect macOS lock screen using CoreGraphics CGSessionCopyCurrentDictionary.

    Pure in-process ctypes call with zero subprocesses or TCC prompts.
    Safely returns False on non-macOS platforms or any unexpected error.
    """
    if sys.platform != "darwin":
        return False
    try:
        import ctypes
        import ctypes.util

        cg = ctypes.CDLL(
            ctypes.util.find_library("CoreGraphics")
            or "/System/Library/Frameworks/CoreGraphics.framework/CoreGraphics"
        )
        cf = ctypes.CDLL(
            ctypes.util.find_library("CoreFoundation")
            or "/System/Library/Frameworks/CoreFoundation.framework/CoreFoundation"
        )
        cg.CGSessionCopyCurrentDictionary.restype = ctypes.c_void_p
        cg.CGSessionCopyCurrentDictionary.argtypes = []
        cf.CFStringCreateWithCString.restype = ctypes.c_void_p
        cf.CFStringCreateWithCString.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_uint32]
        cf.CFDictionaryGetValue.restype = ctypes.c_void_p
        cf.CFDictionaryGetValue.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
        cf.CFBooleanGetValue.restype = ctypes.c_bool
        cf.CFBooleanGetValue.argtypes = [ctypes.c_void_p]
        cf.CFRelease.restype = None
        cf.CFRelease.argtypes = [ctypes.c_void_p]

        session = cg.CGSessionCopyCurrentDictionary()
        if not session:
            return False
        try:
            key = cf.CFStringCreateWithCString(None, b"CGSSessionScreenIsLocked", 0x08000100)
            if not key:
                return False
            try:
                val = cf.CFDictionaryGetValue(session, key)
                if not val:
                    return False
                return bool(cf.CFBooleanGetValue(val))
            finally:
                cf.CFRelease(key)
        finally:
            cf.CFRelease(session)
    except Exception:
        return False


def is_auto_refresh_enabled(home: Path | None = None) -> bool:
    data = read_json_dict(auto_refresh_path(home))
    if not data:
        return True
    val = data.get("enabled")
    if isinstance(val, bool):
        return val
    return True


def set_auto_refresh_enabled(home: Path | None = None, enabled: bool = True) -> dict[str, bool]:
    payload = {"enabled": bool(enabled)}
    atomic_write_json(auto_refresh_path(home), payload, mode=0o600)
    return payload


def should_run_scheduled_poll(
    home: Path | None = None,
    *,
    lock_checker: Callable[[], bool] | None = None,
) -> tuple[bool, str, bool]:
    """Check whether periodic polling should run right now.

    Returns (allowed, reason, screen_locked).
    """
    enabled = is_auto_refresh_enabled(home)
    locked = bool(lock_checker()) if lock_checker is not None else is_screen_locked()
    if not enabled:
        return False, "auto_refresh_disabled", locked
    if locked:
        return False, "screen_locked", True
    return True, "ok", False
