"""
Live calibration engine, runs on the Pi.

Started by POST /api/calibration/start (the neopixel worker runs this file in
place of the current script). Two processes:

- driver (this process): plays the blink protocol (see protocol.py) on a fixed
  schedule. In the data slots, an LED's "on" color is its calibration status:
  red = never decoded, orange = decoded but not placed, yellow = placed from
  few/narrow views, green = good. The tree itself shows where to point the phone.
- solver (child process): consumes views posted by the phone through RabbitMQ
  (queue 'calibration'), runs the incremental reconstruction (sfm.py), updates
  the shared status array and writes data/calibration_state.json for the API.

Commands on the same queue: finish (export data/coordinates.json and play a
sweep along the new coordinates), resume (back to capture), reset, and
groups (sparse blinking, see run_driver).
"""

import json
import multiprocessing as mp
import os
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)
sys.path.insert(0, HERE)

from config import NLED  # NOQA: E402
import protocol  # NOQA: E402

DATA_DIR = os.path.join(ROOT, 'data')
STATE_FILE = os.path.join(DATA_DIR, 'calibration_state.json')
SESSION_FILE = os.path.join(DATA_DIR, 'calibration_session.json')
REQUEST_FILE = os.path.join(DATA_DIR, 'calibration_request.json')
COORD_FILE = os.path.join(DATA_DIR, 'coordinates.json')
QUEUE = 'calibration'

BRIGHTNESS = 0.25
OFF = (0, 0, 0)
STATUS_COLORS = [(255, 0, 0), (255, 60, 0), (255, 170, 0), (0, 255, 0)]

MODE_CAPTURE = 0
MODE_PREVIEW = 1
MODE_NAMES = {MODE_CAPTURE: 'capture', MODE_PREVIEW: 'preview'}


class Strip:

    def __init__(self, n):
        self.n = n
        self.np = None
        try:
            import board
            import neopixel
            self.np = neopixel.NeoPixel(board.D18, n, brightness=BRIGHTNESS,
                                        pixel_order=neopixel.RGB, auto_write=False)
        except Exception as e:
            print('[calibration] no neopixel available ({}), dry run'.format(e))

    def show(self, colors):
        if self.np is not None:
            self.np[0:self.n] = colors
            self.np.show()


def write_json(path, data):
    """Atomic write; keep ownership consistent with the data dir so the
    web app (running as another user) can overwrite the files later."""
    tmp = path + '.tmp'
    with open(tmp, 'w') as f:
        json.dump(data, f)
    try:
        st = os.stat(DATA_DIR)
        os.chown(tmp, st.st_uid, st.st_gid)
    except (PermissionError, AttributeError):
        pass
    os.replace(tmp, path)


# ---------------------------------------------------------------- driver

def run_driver(status, mode, coords, missing, groups):
    """Sparse blinking: with groups = G > 1, each cycle only LEDs with
    index % G == cycle % G blink, plus every green LED (the phone needs those
    as references to locate itself). Neighbours on the wire are neighbours on
    the tree, so this thins out dense areas where blobs merge; the other LEDs
    stay dark for the cycle."""
    strip = Strip(NLED)
    states = protocol.slot_states(NLED)
    T = protocol.SLOT_MS / 1000.0
    k, t0 = 0, time.monotonic()
    last_mode = MODE_CAPTURE

    while True:
        m = mode.value
        if m != last_mode:
            k, t0, last_mode = 0, time.monotonic(), m

        if m == MODE_PREVIEW:
            # a green plane sweeping up the tree along the new coordinates;
            # LEDs that had to be interpolated stay red
            h = ((time.monotonic() - t0) / 3.0) % 1.0 * 2.4 - 1.2
            colors = []
            for i in range(NLED):
                if missing[i]:
                    colors.append((80, 0, 0))
                elif abs(coords[3 * i + 2] - h) < 0.1:
                    colors.append((0, 255, 0))
                else:
                    colors.append((12, 12, 12))
            strip.show(colors)
            time.sleep(1 / 30.0)
            continue

        slot = k % len(states)
        on = states[slot]
        st = status[:]
        G = max(1, groups.value)
        g = (k // len(states)) % G
        colors = [STATUS_COLORS[st[i]] if on[i] and (G == 1 or st[i] == 3 or i % G == g)
                  else OFF for i in range(NLED)]

        delay = t0 + k * T - time.monotonic()
        if delay > 0:
            time.sleep(delay)
        elif delay < -T and slot == 0:
            # fell behind by more than a slot: restart the schedule at a
            # cycle boundary, the phone re-syncs on the next ON->OFF edge
            k, t0 = 0, time.monotonic()
        strip.show(colors)
        k += 1


# ---------------------------------------------------------------- solver

def run_solver(status, mode, coords, missing, groups, parent_pid):
    import pika
    from sfm import Reconstruction

    rec = Reconstruction(NLED)
    last = {'reason': 'waiting for the first view'}
    exported = None

    try:
        with open(REQUEST_FILE) as f:
            request = json.load(f)
    except Exception:
        request = {}
    if request.get('resume') and os.path.exists(SESSION_FILE):
        with open(SESSION_FILE) as f:
            rec = Reconstruction.from_session(json.load(f))
        last = {'reason': 'resumed {} views'.format(len(rec.views))}

    def publish_state():
        s = rec.status()
        status[:] = [int(v) for v in s]
        write_json(STATE_FILE, {
            'running': True,
            'pid': parent_pid,
            'mode': MODE_NAMES[mode.value],
            'groups': groups.value,
            'protocol': protocol.protocol_dict(NLED),
            'stats': rec.stats(),
            'last': last,
            'points': rec.preview_points(),
            'exported': exported,
            'updated': time.time(),
        })

    publish_state()

    connection = pika.BlockingConnection(pika.ConnectionParameters(host='localhost'))
    channel = connection.channel()
    channel.queue_declare(queue=QUEUE)
    channel.queue_purge(queue=QUEUE)

    while os.getppid() == parent_pid:
        # drain everything pending, then optimize once
        batch = []
        while True:
            method, _, body = channel.basic_get(queue=QUEUE, auto_ack=True)
            if method is None:
                break
            try:
                batch.append(json.loads(body))
            except ValueError:
                pass
        if not batch:
            connection.sleep(0.1)
            continue

        views = [m for m in batch if m.get('type') == 'view']
        for i, msg in enumerate(views):
            last = rec.add_view(msg['obs'], msg['size'], msg.get('up'),
                                optimize=(i == len(views) - 1))
            last['client_id'] = msg.get('client_id')
        if views:
            write_json(SESSION_FILE, rec.to_session())

        for msg in batch:
            cmd = msg.get('type')
            if cmd == 'finish':
                try:
                    rec.optimize()
                    out = rec.export()
                    write_json(COORD_FILE, out)
                    for i, c in enumerate(out['coords']):
                        coords[3 * i:3 * i + 3] = c
                    gone = set(out['missing'])
                    missing[:] = [1 if i in gone else 0 for i in range(NLED)]
                    exported = {'time': time.time(), 'missing': len(gone)}
                    mode.value = MODE_PREVIEW
                    last = {'reason': 'saved coordinates.json ({} of {} LEDs interpolated)'
                            .format(len(gone), NLED)}
                except ValueError as e:
                    last = {'reason': 'cannot finish yet: {}'.format(e)}
            elif cmd == 'groups':
                try:
                    groups.value = min(4, max(1, int(msg.get('groups', 1))))
                except (TypeError, ValueError):
                    pass
            elif cmd == 'resume':
                mode.value = MODE_CAPTURE
                last = {'reason': 'capture resumed'}
            elif cmd == 'reset':
                rec = Reconstruction(NLED)
                exported = None
                mode.value = MODE_CAPTURE
                last = {'reason': 'session reset'}
        publish_state()

    connection.close()


def main():
    os.makedirs(DATA_DIR, exist_ok=True)
    status = mp.RawArray('b', NLED)
    mode = mp.RawValue('b', MODE_CAPTURE)
    coords = mp.RawArray('d', 3 * NLED)
    missing = mp.RawArray('b', NLED)
    groups = mp.RawValue('b', 1)

    solver = mp.Process(target=run_solver, daemon=True,
                        args=(status, mode, coords, missing, groups, os.getpid()))
    solver.start()
    try:
        run_driver(status, mode, coords, missing, groups)
    finally:
        solver.terminate()
        try:
            with open(STATE_FILE) as f:
                state = json.load(f)
            state['running'] = False
            write_json(STATE_FILE, state)
        except Exception:
            pass


if __name__ == '__main__':
    main()
