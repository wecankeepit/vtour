"""Where each system keeps a plain font. Windows keeps the choice every module already makes (Arial, Segoe UI)."""
from __future__ import annotations

import sys
from pathlib import Path

PLACES = {
    "darwin": (("/System/Library/Fonts/Supplemental/Arial.ttf", "/System/Library/Fonts/Supplemental/Arial Bold.ttf"),
               ("/Library/Fonts/Arial.ttf", "/Library/Fonts/Arial Bold.ttf")),
    "linux": (("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf", "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"),
              ("/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf",
               "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf"),
              ("/usr/share/fonts/dejavu-sans-fonts/DejaVuSans.ttf", "/usr/share/fonts/dejavu-sans-fonts/DejaVuSans-Bold.ttf"),
              ("/usr/share/fonts/TTF/DejaVuSans.ttf", "/usr/share/fonts/TTF/DejaVuSans-Bold.ttf")),
}


def path(bold: bool = False) -> str | None:
    """A font file on macOS or Linux, else None (also on Windows)."""
    for pair in PLACES.get(sys.platform, ()):
        if Path(pair[bold]).is_file():
            return pair[bold]
    return None


def load(size: int, bold: bool = False):
    """Arial as Windows has it, else this system's plain font, else Pillow's own at that size."""
    from PIL import ImageFont
    for name in ("arialbd.ttf" if bold else "arial.ttf", path(bold), "DejaVuSans.ttf"):
        if name:
            try:
                return ImageFont.truetype(name, size)
            except OSError:
                continue
    return ImageFont.load_default(size)
