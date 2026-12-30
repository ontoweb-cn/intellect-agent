"""Time-related validation helpers for cron job fields.

Currently this holds ``jitter_seconds`` validation. The value is the longest
late start a job may ask for; the actual per-slot delay is computed
deterministically in :mod:`cron.occurrences`.
"""

from __future__ import annotations

from typing import Any, Optional

# Longest late start a job may ask for (one hour).
MAX_JITTER_SECONDS = 3600


def normalize_jitter_seconds(value: Any) -> Optional[int]:
    """Validate a job's ``jitter_seconds``: the longest late start for a cron slot.

    ``None`` / ``""`` / ``0`` mean no jitter and are stored as an ABSENT key, so
    a job without jitter is byte-identical to one created before the field
    existed. Whole seconds only, in ``0..3600``.
    """
    if value is None:
        return None
    if isinstance(value, bool):
        raise ValueError("jitter_seconds must be a whole number of seconds, not a boolean.")
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return None
        if not text.isdigit():
            raise ValueError(
                f"jitter_seconds must be a whole number of seconds, not {value!r}."
            )
        seconds = int(text)
    elif isinstance(value, int):
        seconds = value
    elif isinstance(value, float):
        if not value.is_integer():
            raise ValueError(
                f"jitter_seconds must be a whole number of seconds, not {value!r}."
            )
        seconds = int(value)
    else:
        raise ValueError(
            f"jitter_seconds must be a whole number of seconds, not {value!r}."
        )
    if not 0 <= seconds <= MAX_JITTER_SECONDS:
        raise ValueError(
            f"jitter_seconds must be between 0 and {MAX_JITTER_SECONDS} "
            f"(0 = no jitter), got {seconds}."
        )
    return seconds or None
