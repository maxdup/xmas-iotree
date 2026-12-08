# Red and white stripes spiral around the tree and climb upward,
# like a barber pole wrapped around the cone.
import math
import time

import numpy as np

from _runtime import Runtime, NLED, COORDS

rt = Runtime()

P = np.array(COORDS, dtype=float)
angle = np.arctan2(P[:, 1], P[:, 0])
height = P[:, 2]

TWISTS = 2          # stripes wrap around this many times bottom to top
STRIPES = 2         # red stripes around the tree
SPEED = 0.6         # turns per second

RED = np.array([255, 0, 0])
WHITE = np.array([200, 200, 200])

t0 = time.time()
while True:
    t = time.time() - t0
    phase = STRIPES * angle + TWISTS * math.pi * height - SPEED * 2 * math.pi * t
    # Soft-edged stripes: 0 = white, 1 = red.
    s = np.clip(np.sin(phase) * 3, -1, 1) * 0.5 + 0.5
    cols = (np.outer(s, RED) + np.outer(1 - s, WHITE)).astype(int).tolist()
    for i in range(NLED):
        rt[i] = tuple(cols[i])
    rt.show()
    time.sleep(0.02)
