"""Read local widget snapshots without waiting indefinitely for macOS TCC."""

from __future__ import annotations

import json
import pathlib
import threading
from typing import Any

NATIVE_SNAPSHOT_TIMEOUT_SEC = 2.0


def read_widget_snapshot(
    path: pathlib.Path, *, timeout: float | None = None
) -> dict[str, Any] | None:
    def read() -> dict[str, Any] | None:
        try:
            root = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        return root if isinstance(root, dict) else None

    if timeout is None:
        return read()

    result = None
    finished = threading.Event()

    def read_native() -> None:
        nonlocal result
        try:
            result = read()
        finally:
            finished.set()

    threading.Thread(target=read_native, name="widget-snapshot-read", daemon=True).start()
    return result if finished.wait(timeout) else None
