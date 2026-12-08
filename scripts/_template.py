# A rising rainbow: a good starting point for your own sequence.
#
# Try it:     python tree.py sim scripts/NAME.py     (3D preview in your browser)
#             python tree.py live scripts/NAME.py    (runs here, shows on the real tree)
#             python tree.py send scripts/NAME.py    (uploads it to the tree and plays it)
import time
import colorsys

from _runtime import Runtime, NLED, COORDS

rt = Runtime()

start = time.time()

while True:
    t = time.time() - start          # seconds since the script started

    for i in range(NLED):
        x, y, z = COORDS[i]          # where light i is; z goes from -1 (bottom) to 1 (top)
        hue = (z * 0.5 - t * 0.2) % 1
        r, g, b = colorsys.hsv_to_rgb(hue, 1, 1)
        rt[i] = (r * 255, g * 255, b * 255)

    rt.show()                        # send this frame to the lights
    time.sleep(0.03)                 # about 30 frames a second
