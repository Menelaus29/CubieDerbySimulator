"""
tracks.py — Track definitions for CubieDerbySimulator.

A Track is a frozen dataclass (immutable by construction).
To add a new track, create another entry in TRACKS below.
No game logic lives here — this is pure data.
"""

from dataclasses import dataclass


@dataclass(frozen=True)
class Track:
    """Immutable description of a single race circuit."""
    name:         str
    length:       int            # number of pads in the loop (e.g. 32)
    win_progress: int            # linear progress value that constitutes a win (e.g. 33)
    pad_types:    dict           # pad_number (int) → type string


# ── Track registry ────────────────────────────────────────────────────────────

TRACKS: dict[str, Track] = {
    "Grand Circuit": Track(
        name="Grand Circuit",
        length=32,
        win_progress=33,
        pad_types={
             1: 'blank',    2: 'blank',    3: 'blank',    4: 'blank',    5: 'blank',
             6: 'thruster', 7: 'blank',    8: 'rift',      9: 'blank',   10: 'blank',
            11: 'blank',   12: 'thruster', 13: 'blank',   14: 'blank',   15: 'blank',
            16: 'rift',    17: 'blank',   18: 'blocker',  19: 'blank',   20: 'blank',
            21: 'blank',   22: 'thruster', 23: 'blank',   24: 'blank',   25: 'rift',
            26: 'blank',   27: 'blank',   28: 'blocker',  29: 'blank',   30: 'blank',
            31: 'blank',   32: 'blocker',
        },
    ),
    # ── Add future tracks here ────────────────────────────────────────────────
}

TRACK_NAMES: list[str] = list(TRACKS.keys())
DEFAULT_TRACK_NAME: str = TRACK_NAMES[0]
