# Slow curtains of green, teal and violet ripple across the tree,
# like northern lights.
import math
import time

import numpy as np

from _runtime import Runtime, NLED, COORDS

rt = Runtime()

P = np.array(COORDS, dtype=float)
x, y, z = P[:, 0], P[:, 1], P[:, 2]
angle = np.arctan2(y, x)

# Colour stops the hue wanders between.
STOPS = np.array([[0, 255, 90], [0, 200, 180], [40, 90, 255], [150, 40, 255]], dtype=float)


def palette(v):
    v = np.clip(v, 0, 0.999) * (len(STOPS) - 1)
    i = v.astype(int)
    f = (v - i)[:, None]
    return STOPS[i] * (1 - f) + STOPS[i + 1] * f


t0 = time.time()
while True:
    t = time.time() - t0
    # Layered waves give the curtains their folds.
    hue = (np.sin(angle * 2 + t * 0.30 + z * 1.5) +
           np.sin(x * 3.1 - t * 0.21) +
           np.sin(y * 2.7 + z * 2 + t * 0.17)) / 6 + 0.5
    curtain = (np.sin(angle * 3 - t * 0.5 + np.sin(z * 3 + t * 0.4) * 1.5) + 1) / 2
    bright = 0.08 + 0.92 * curtain ** 3
    cols = (palette(hue) * bright[:, None]).astype(int).tolist()
    for i in range(NLED):
        rt[i] = tuple(cols[i])
    rt.show()
    time.sleep(0.02)
