"""The drivers on this car: the guided-calibration profiles (drifts/guided.py).

    Raspberry/profiles/<name>.json        guided-calibration profile

Who is driving is set in the phone app (Profile -> Profile Name); the LCD no longer
asks for a name at start-up.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Optional

from drifts.guided import PROFILE_DIR

GUEST = "Guest"

def _profiles() -> Path:
    import drifts.drivers as me                     # looked up each call, so tests can move it
    return me.PROFILE_DIR


def clean_name(name: str) -> str:
    """Profile names are file names: letters, digits, - and _ only."""
    return re.sub(r"[^A-Za-z0-9_-]", "", name or "")[:24]


def display(name: str) -> str:
    return name[:1].upper() + name[1:] if name else name


def list_drivers(directory: Optional[Path] = None) -> list:
    """Driver names with a saved profile, A-Z (Guest not included)."""
    directory = Path(directory) if directory is not None else _profiles()
    if not directory.exists():
        return []
    return sorted((p.stem for p in directory.glob("*.json") if not p.name.startswith(("_", "."))), key=str.lower)
