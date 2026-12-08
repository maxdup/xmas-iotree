# A warm beam sweeps around the tree like a lighthouse, leaving a
# fading trail. The top of the tree glows like the lamp.
import math
import time

import numpy as np

from _runtime import Runtime, NLED, COORDS

rt = Runtime()

P = np.array(COORDS, dtype=float)
angle = np.arctan2(P[:, 1], P[:, 0])
z = P[:, 2]

PERIOD = 4.0        # seconds per turn
BEAM = np.array([255, 190, 90])
SEA = np.array([0, 8, 30])
lamp = np.clip((z - 0.75) / 0.25, 0, 1)

t0 = time.time()
while True:
    t = time.time() - t0
    heading = (t / PERIOD) * 2 * math.pi
    # How far each light is behind the beam, 0..2pi.
    behind = (heading - angle) % (2 * math.pi)
    beam = np.exp(-behind / 0.5) + np.exp(-(2 * math.pi - behind) / 0.08)
    level = np.clip(np.maximum(beam, lamp * (0.7 + 0.3 * math.sin(t * 3))), 0, 1)[:, None]
    cols = (SEA * (1 - level) + BEAM * level).astype(int).tolist()
    for i in range(NLED):
        rt[i] = tuple(cols[i])
    rt.show()
    time.sleep(0.02)
