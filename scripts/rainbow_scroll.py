# A full rainbow scrolls up the tree, bottom to top, forever.
# Colours follow each light's real height, so the bands stay level
# all the way around the cone.
import time

import numpy as np

from _runtime import Runtime, NLED, COORDS

rt = Runtime()

P = np.array(COORDS, dtype=float)
height = (P[:, 2] + 1) / 2      # 0 at the bottom, 1 at the top

BANDS = 1.5         # how many full rainbows fit top to bottom
SPEED = 0.25        # rainbows per second scrolling upward
BRIGHTNESS = 1.0


def hsv_to_rgb(h):
    """Vectorised fully-saturated hue (0..1) -> RGB array (0..255)."""
    h6 = (h % 1.0) * 6
    r = np.clip(np.abs(h6 - 3) - 1, 0, 1)
    g = np.clip(2 - np.abs(h6 - 2), 0, 1)
    b = np.clip(2 - np.abs(h6 - 4), 0, 1)
    return np.stack([r, g, b], axis=1) * 255 * BRIGHTNESS


t0 = time.time()
while True:
    t = time.time() - t0
    cols = hsv_to_rgb(BANDS * height - SPEED * t).astype(int).tolist()
    for i in range(NLED):
        rt[i] = tuple(cols[i])
    rt.show()
    time.sleep(0.02)
