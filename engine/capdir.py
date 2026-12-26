"""A pano's capture folder, whatever its id ends with (2026-11-21).

The capture driver (player/scripts/sv_capture.mjs) writes a pano's raw views to data/captures/<slug>/<panoId>/. Some
contributors' photosphere ids end in "." (CAoSFkNJSE0wb2dLRUlDQWdJQ0Uzc1NYV3c.), and the driver keeps the dot in the
folder's name; Windows' ordinary paths drop a trailing "." or " " from a name, so Python looking up cap / pid found
nothing (the Kardamyli gap photospheres, captured and counted but at first not stitched). Every reader of a capture
folder goes through capture_dir, which reaches such a folder with Windows' \\\\?\\ prefix (a path taken as written).
"""
from __future__ import annotations

import os
from pathlib import Path

LONG_PREFIX = "\\\\?\\"  # \\?\


def needs_prefix(pid: str) -> bool:
    """Windows drops this id's last character from a folder name unless the path is taken as written."""
    return os.name == "nt" and bool(pid) and pid[-1] in ". "


def capture_dir(cap: Path, pid: str) -> Path:
    """cap / pid, reachable on Windows when pid ends in "." or " " (the \\\\?\\ prefix on cap's absolute path)."""
    cap = Path(cap)
    if needs_prefix(pid):
        base = str(cap.resolve())
        return Path(base if base.startswith(LONG_PREFIX) else LONG_PREFIX + base) / pid
    return cap / pid
