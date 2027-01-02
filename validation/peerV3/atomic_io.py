"""Bounded retries for Windows readers briefly holding atomic output targets."""
from __future__ import annotations

import os
import time


def atomic_replace(source, destination, *, timeout_seconds=5.0):
    """Replace once, retrying only transient Windows sharing/access failures.

    The original destination and completed temporary file remain available if
    replacement ultimately fails. No unlink, truncation or alternate write is
    performed. This changes reporting I/O only, never solver behavior.
    """
    if timeout_seconds < 0:
        raise ValueError("Replacement timeout must be nonnegative")
    deadline = time.monotonic() + timeout_seconds
    delay = 0.025
    while True:
        try:
            os.replace(source, destination)
            return
        except PermissionError as exc:
            if getattr(exc, "winerror", None) not in (5, 32, 33):
                raise
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise
            time.sleep(min(delay, remaining))
            delay = min(delay * 2, 0.5)
