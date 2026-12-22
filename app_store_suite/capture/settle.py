"""Waits until a screen stops changing before its screenshot is kept: network
images, map tiles and late data land at different times on every device, so a
fixed delay is either too short somewhere or wasted everywhere else."""

from __future__ import annotations

import time
from pathlib import Path
from typing import Callable

from PIL import Image, ImageChops, ImageStat

# Mean per-channel difference (0-255) of two downscaled frames below which the
# screen counts as settled: a blinking caret or clock stays under it, an image
# or a map tile popping in does not.
STILL = 1.5
_SIZE = (96, 192)


def _small(path: Path) -> Image.Image:
    with Image.open(path) as im:
        return im.convert("RGB").resize(_SIZE)


def difference(a: Path, b: Path) -> float:
    return sum(ImageStat.Stat(ImageChops.difference(_small(a), _small(b))).mean) / 3


def capture_settled(
    take_screenshot: Callable[[Path], None],
    dest: Path,
    timeout: float,
    interval: float = 2.0,
) -> bool:
    """Screenshots into `dest` until two frames `interval` apart match, for up to
    `timeout` seconds. Returns False when it never settled (the last frame is kept:
    an endless animation, e.g. falling snow, is fine to keep)."""
    take_screenshot(dest)
    if timeout <= 0:
        return True
    probe = dest.with_name(f".{dest.stem}.probe.png")
    deadline = time.time() + timeout
    try:
        while time.time() < deadline:
            time.sleep(interval)
            take_screenshot(probe)
            settled = difference(dest, probe) < STILL
            probe.replace(dest)
            if settled:
                return True
        return False
    finally:
        probe.unlink(missing_ok=True)
