"""Browser simulator for tree scripts (TREE_BACKEND=sim).

Starts a small local web server, opens a page that draws the tree in 3D,
and streams every frame to it. Drag to rotate, scroll to zoom.
No extra packages needed.
"""
import os
import json
import time
import base64
import atexit
import threading
import webbrowser
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler

PORT = int(os.environ.get('TREE_SIM_PORT', 8765))


class SimOutput:
    def __init__(self, coords, demo=False):
        self._coords = coords
        self._demo = demo
        self._frame = b'\0' * (3 * len(coords))
        self._seq = 0
        self._cond = threading.Condition()
        self._start()
        atexit.register(self._linger)

    def _linger(self):
        # Keep the page up after a script that ends on its own.
        import _runtime
        if _runtime.STOPPED:
            return
        print('[i] Script finished: still showing its last frame. Ctrl+C to close.')
        try:
            while True:
                time.sleep(1)
        except KeyboardInterrupt:
            pass

    def show(self, arr):
        data = bytes(v for c in arr for v in c)
        with self._cond:
            self._frame = data
            self._seq += 1
            self._cond.notify_all()

    # -- server --

    def _start(self):
        sim = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_GET(self):
                if self.path == '/':
                    body = PAGE.replace('__SETUP__', json.dumps({
                        'coords': sim._coords, 'demo': sim._demo,
                        'script': os.path.basename(os.environ.get('TREE_SCRIPT', '')),
                    })).encode()
                    self.send_response(200)
                    self.send_header('Content-Type', 'text/html; charset=utf-8')
                    self.send_header('Content-Length', str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                elif self.path == '/frames':
                    self.send_response(200)
                    self.send_header('Content-Type', 'text/event-stream')
                    self.send_header('Cache-Control', 'no-cache')
                    self.end_headers()
                    seen = -1
                    try:
                        while True:
                            with sim._cond:
                                sim._cond.wait_for(lambda: sim._seq != seen, timeout=15)
                                seen, frame = sim._seq, sim._frame
                            msg = 'data: ' + base64.b64encode(frame).decode() + '\n\n'
                            self.wfile.write(msg.encode())
                            self.wfile.flush()
                            time.sleep(1 / 40)  # cap at ~40 fps
                    except (BrokenPipeError, ConnectionResetError):
                        pass
                else:
                    self.send_error(404)

        port = PORT
        for port in range(PORT, PORT + 20):
            try:
                server = ThreadingHTTPServer(('127.0.0.1', port), Handler)
                break
            except OSError:
                continue
        server.daemon_threads = True
        threading.Thread(target=server.serve_forever, daemon=True).start()
        url = 'http://127.0.0.1:{}/'.format(port)
        print('[i] Simulator running at {}  (Ctrl+C to stop)'.format(url))
        if os.environ.get('TREE_SIM_OPEN', '1') == '1':
            webbrowser.open(url)


PAGE = r'''<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Tree simulator</title>
<style>
  html, body { margin: 0; height: 100%; background: #07090c; color: #ccc;
               font: 13px system-ui, sans-serif; overflow: hidden; }
  canvas { display: block; width: 100%; height: 100%; cursor: grab; }
  #info { position: fixed; left: 12px; top: 10px; line-height: 1.5; pointer-events: none; }
  #info b { color: #fff; font-size: 15px; }
  #state { color: #888; }
  .warn { color: #ffb340; }
</style>
</head>
<body>
<canvas id="c"></canvas>
<div id="info"><b id="name"></b><br><span id="state">Waiting for the first frame…</span><br>
<span id="demo" class="warn" hidden>Demo tree: run <code>python tree.py pull</code> for your real layout</span></div>
<script>
const SETUP = __SETUP__;
const P = SETUP.coords, N = P.length;
const cv = document.getElementById('c'), ctx = cv.getContext('2d');
document.getElementById('name').textContent = SETUP.script || 'Tree simulator';
document.getElementById('demo').hidden = !SETUP.demo;
const state = document.getElementById('state');

let frame = new Uint8Array(N * 3), yaw = 0.6, pitch = 0.15, zoom = 1, spin = true;
let frames = 0, fps = 0, lastFpsT = performance.now(), lastFrameT = 0;

const es = new EventSource('/frames');
es.onmessage = (e) => {
  const s = atob(e.data);
  for (let i = 0; i < s.length && i < frame.length; i++) frame[i] = s.charCodeAt(i);
  frames++; lastFrameT = performance.now();
};
es.onerror = () => { state.textContent = 'Script stopped. Run it again to reconnect.'; };

let drag = null;
cv.addEventListener('pointerdown', (e) => { drag = [e.clientX, e.clientY]; spin = false; cv.setPointerCapture(e.pointerId); });
cv.addEventListener('pointermove', (e) => {
  if (!drag) return;
  yaw += (e.clientX - drag[0]) * 0.01;
  pitch = Math.max(-1.2, Math.min(1.2, pitch + (e.clientY - drag[1]) * 0.01));
  drag = [e.clientX, e.clientY];
});
cv.addEventListener('pointerup', () => { drag = null; });
cv.addEventListener('dblclick', () => { spin = !spin; });
cv.addEventListener('wheel', (e) => { e.preventDefault(); zoom = Math.max(0.4, Math.min(3, zoom * Math.exp(-e.deltaY * 0.001))); }, { passive: false });

function draw(t) {
  const dpr = devicePixelRatio || 1, w = cv.clientWidth, h = cv.clientHeight;
  if (cv.width !== w * dpr) { cv.width = w * dpr; cv.height = h * dpr; }
  ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
  ctx.globalCompositeOperation = 'source-over';
  ctx.fillStyle = '#07090c'; ctx.fillRect(0, 0, w, h);
  if (spin) yaw += 0.004;

  const s = Math.min(w, h) * 0.42 * zoom, cy = Math.cos(yaw), sy = Math.sin(yaw), cp = Math.cos(pitch), sp = Math.sin(pitch);
  const pts = [];
  for (let i = 0; i < N; i++) {
    const [x, y, z] = P[i];
    const x1 = x * cy - y * sy, y1 = x * sy + y * cy;          // spin around the trunk
    const z2 = z * cp - y1 * sp, d = y1 * cp + z * sp;          // tilt
    const persp = 3 / (3 + d);
    pts.push([w / 2 + x1 * s * persp, h / 2 - z2 * s * persp, d, i, persp]);
  }
  pts.sort((a, b) => b[2] - a[2]);                              // far to near

  ctx.globalCompositeOperation = 'lighter';
  const r = Math.max(2, s * 0.012);
  for (const [px, py, d, i, persp] of pts) {
    const R = frame[i * 3], G = frame[i * 3 + 1], B = frame[i * 3 + 2];
    const lum = Math.max(R, G, B);
    if (lum < 3) { ctx.fillStyle = '#1a1d22'; ctx.fillRect(px - 1, py - 1, 2, 2); continue; }
    const k = r * persp;
    const g = ctx.createRadialGradient(px, py, 0, px, py, k * 4);
    g.addColorStop(0, `rgba(${R},${G},${B},0.9)`);
    g.addColorStop(0.25, `rgba(${R},${G},${B},0.35)`);
    g.addColorStop(1, `rgba(${R},${G},${B},0)`);
    ctx.fillStyle = g;
    ctx.fillRect(px - k * 4, py - k * 4, k * 8, k * 8);
  }

  if (t - lastFpsT > 1000) {
    fps = frames * 1000 / (t - lastFpsT); frames = 0; lastFpsT = t;
    if (lastFrameT) state.textContent = `${N} lights · ${fps.toFixed(0)} fps · drag to rotate, double-click to spin`;
  }
  requestAnimationFrame(draw);
}
requestAnimationFrame(draw);
</script>
</body>
</html>
'''
