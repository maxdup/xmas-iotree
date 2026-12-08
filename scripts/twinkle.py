# Classic warm-white lights with gentle, random twinkling and the odd
# cool sparkle. Doesn't need coordinates.
import random
import time

import numpy as np

from _runtime import Runtime, NLED

rt = Runtime()

WARM = np.array([255, 150, 50])
SPARK = np.array([210, 225, 255])

rate = np.random.uniform(0.4, 1.4, NLED)       # each light breathes at its own pace
phase = np.random.uniform(0, 2 * np.pi, NLED)
spark = np.zeros(NLED)

t0 = time.time()
last = t0
while True:
    now = time.time()
    t, dt = now - t0, min(now - last, 0.1)
    last = now

    level = 0.55 + 0.45 * np.sin(phase + rate * t) ** 2
    for _ in range(np.random.poisson(6 * dt * 10)):
        spark[random.randrange(NLED)] = 1.0
    spark *= 0.88

    s = spark[:, None]
    cols = (WARM * level[:, None] * (1 - s) + SPARK * s).astype(int).tolist()
    for i in range(NLED):
        rt[i] = tuple(cols[i])
    rt.show()
    time.sleep(0.02)
