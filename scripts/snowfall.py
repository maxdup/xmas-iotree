# Snowflakes drift down through a cold blue night and settle at the base.
import random
import time

import numpy as np

from _runtime import Runtime, NLED, COORDS

rt = Runtime()

P = np.array(COORDS, dtype=float)
FLAKES = 22
RADIUS = 0.2        # how big a flake looks
NIGHT = np.array([0, 4, 22])
SNOW = np.array([255, 255, 255])

lo, hi = P.min(axis=0), P.max(axis=0)


def new_flake(top=True):
    z = hi[2] + random.uniform(0, 0.4) if top else random.uniform(lo[2], hi[2])
    return [random.uniform(lo[0], hi[0]), random.uniform(lo[1], hi[1]), z,
            random.uniform(0.15, 0.35)]  # x, y, z, fall speed


flakes = [new_flake(top=False) for _ in range(FLAKES)]
settled = np.zeros(NLED)  # snow piling up at the bottom, slowly melting

last = time.time()
while True:
    now = time.time()
    dt = min(now - last, 0.1)
    last = now

    glow = np.zeros(NLED)
    for f in flakes:
        f[2] -= f[3] * dt
        f[0] += random.uniform(-0.05, 0.05) * dt   # a little sideways drift
        d = np.linalg.norm(P - f[:3], axis=1)
        glow = np.maximum(glow, np.clip(1 - d / RADIUS, 0, 1))
        if f[2] < lo[2] - RADIUS:
            near = np.argsort(np.abs(P[:, 2] - lo[2]) + np.hypot(P[:, 0] - f[0], P[:, 1] - f[1]))[:3]
            settled[near] = 1
            f[:] = new_flake()

    settled *= 0.99
    level = np.maximum(glow, settled * 0.35)[:, None]
    cols = (NIGHT * (1 - level) + SNOW * level).astype(int).tolist()
    for i in range(NLED):
        rt[i] = tuple(cols[i])
    rt.show()
    time.sleep(0.02)
