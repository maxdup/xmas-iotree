"""The runtime every tree script imports.

    from _runtime import Runtime, NLED, COORDS, BOUNDING_BOX

    rt = Runtime()
    rt[0] = (255, 0, 0)     # set light 0 to red (r, g, b), each 0-255
    rt.show()               # send the frame

The same script runs in three places, picked with the TREE_BACKEND
environment variable (`python tree.py sim|live|send` sets it for you):

    pi    on the tree itself, driving the LED strip (default on the Pi)
    sim   a 3D simulator in your browser (default everywhere else)
    live  on your computer, streaming every frame to the real tree
    none  no output, for `tree.py check`

COORDS[i] is the (x, y, z) position of light i, scaled to fit -1..1, with
z pointing up. Run `python tree.py pull` to fetch them from your tree.
"""
import os
import sys
import json
import math
import time
import atexit
import signal

HERE = os.path.dirname(os.path.abspath(__file__))
DATA_DIR = os.path.join(HERE, '..', 'data')
COORDS_FILE = os.path.join(DATA_DIR, 'coordinates.json')

isPI = os.uname()[4][:3] in ('arm', 'aar')
BACKEND = os.environ.get('TREE_BACKEND') or ('pi' if isPI else 'sim')


def _demo_tree(n=499):
    # A made-up cone so scripts can run before you have a calibrated tree.
    pts = []
    for i in range(n):
        t = i / max(1, n - 1)
        z = -1 + 2 * t
        r = 0.55 * (1 - t) + 0.02
        a = i * 2.39996  # golden angle spreads the lights evenly
        pts.append([round(r * math.cos(a), 5), round(r * math.sin(a), 5), round(z, 5)])
    return pts


COORDS = []
BOUNDING_BOX = {'min': [-1, -1, -1], 'max': [1, 1, 1]}
DEMO = False

try:
    with open(COORDS_FILE, 'r') as f:
        _data = json.load(f)
    COORDS = _data['coords']
    BOUNDING_BOX = _data.get('bounding_box', BOUNDING_BOX)
except (OSError, ValueError, KeyError):
    if BACKEND == 'pi':
        print('[!] No data/coordinates.json on the tree: calibrate it first (/calibrate).')
    else:
        print('[i] No data/coordinates.json yet, using a demo tree.\n'
              '    Run `python tree.py pull` to use your real tree\'s layout.')
    COORDS = _demo_tree()
    DEMO = True

NLED = len(COORDS)

STOPPED = False

if BACKEND in ('sim', 'live', 'none'):
    # Ctrl+C stops the script quietly instead of printing a traceback.
    def _stop(*_):
        global STOPPED
        STOPPED = True
        sys.exit(0)
    signal.signal(signal.SIGINT, _stop)


class Runtime:
    """A strip of NLED lights. Set colours with rt[i] = (r, g, b), then rt.show()."""

    def __init__(self):
        self._arr = [(0, 0, 0)] * NLED
        self._lastTime = time.time()
        self._out = _make_output()

    def show(self):
        """Send the current colours to the lights."""
        self._out.show(self._arr)

    def time_delta(self):
        """Seconds since the last call (use it to keep animations smooth)."""
        now = time.time()
        delta = now - self._lastTime
        self._lastTime = now
        return delta

    def fill(self, color):
        """Set every light to the same colour."""
        self._arr = [_clean(color)] * NLED

    def __len__(self):
        return NLED

    def __getitem__(self, key):
        return self._arr[key]

    def __setitem__(self, key, value):
        if isinstance(key, int) and 0 <= key < NLED:
            self._arr[key] = _clean(value)


def _clean(c):
    r, g, b = c
    return (min(255, max(0, int(r))), min(255, max(0, int(g))), min(255, max(0, int(b))))


# ---- outputs ---------------------------------------------------------------

class _PiOutput:
    def __init__(self):
        import board
        import neopixel
        self._np = neopixel.NeoPixel(board.D18, NLED, brightness=0.25,
                                     pixel_order=neopixel.RGB, auto_write=False)

    def show(self, arr):
        try:
            self._np[:] = arr
        except (TypeError, ValueError):
            for i, c in enumerate(arr):
                self._np[i] = c
        self._np.show()


class _LiveOutput:
    """Streams frames to the tree's /api/leds/ endpoint."""

    def __init__(self):
        import http.client
        from urllib.parse import urlsplit
        url = os.environ.get('TREE_URL') or _saved_url()
        if not url:
            sys.exit('[!] No tree address. Run `python tree.py pull <tree-address>` first.')
        u = urlsplit(url if '://' in url else 'http://' + url)
        self._connect = lambda: http.client.HTTPConnection(u.hostname, u.port or 80, timeout=5)
        self._conn = self._connect()
        self._last = 0
        self._sent = None
        print('[i] Streaming to the tree at {}'.format(u.hostname))
        atexit.register(self._blank)

    def _post(self, arr):
        body = json.dumps({'array': arr})
        try:
            self._conn.request('POST', '/api/leds/', body, {'Content-Type': 'application/json'})
            self._conn.getresponse().read()
        except Exception:
            self._conn.close()  # reconnect on the next frame
            raise

    def show(self, arr):
        # The tree takes roughly 15-20 frames a second over Wi-Fi; drop the rest.
        now = time.time()
        if now - self._last < 0.05:
            return
        self._last = now
        try:
            self._post(arr)
            self._sent = True
        except Exception as e:
            if self._sent is None:
                sys.exit("[!] Couldn't reach the tree: {}".format(e))

    def _blank(self):
        # The old connection may be mid-request if we were interrupted.
        self._conn.close()
        self._conn = self._connect()
        try:
            self._post([(0, 0, 0)] * NLED)
            print('[i] Stopped: lights off.')
        except Exception:
            pass


class _NullOutput:
    """Shows nothing; counts frames for `tree.py check`."""

    def __init__(self):
        self.frames = 0
        self._start = time.time()
        report = os.environ.get('TREE_CHECK_FILE')
        if report:
            atexit.register(self._report, report)

    def show(self, arr):
        self.frames += 1

    def _report(self, path):
        with open(path, 'w') as f:
            json.dump({'frames': self.frames, 'seconds': time.time() - self._start}, f)


def _saved_url():
    try:
        with open(os.path.join(DATA_DIR, 'tree.json')) as f:
            return json.load(f).get('url')
    except (OSError, ValueError):
        return None


def _make_output():
    if BACKEND == 'pi':
        return _PiOutput()
    if BACKEND == 'live':
        return _LiveOutput()
    if BACKEND == 'sim':
        from _sim import SimOutput
        return SimOutput(COORDS, demo=DEMO)
    if BACKEND == 'none':
        return _NullOutput()
    sys.exit('[!] Unknown TREE_BACKEND {!r}: use pi, sim or live'.format(BACKEND))
