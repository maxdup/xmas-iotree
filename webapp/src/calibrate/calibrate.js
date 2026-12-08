import './calibrate.scss';
import { DotDetector, CycleDecoder, cameraUp } from './vision.mjs';

const API = ((window.conf && window.conf.deviceUrl) || '') + '/api/calibration';
const PROCESS_MAX = 960;          // longest side of the frame we analyse
const STATUS_CSS = ['#ff3b30', '#ff8a00', '#ffd60a', '#30d158'];
const MIN_OBS = 6;                // must match MIN_VIEW_OBS in calibration/sfm.py
const GROUP_LABELS = { 1: 'Blink all', 2: 'Blink ½', 3: 'Blink ⅓', 4: 'Blink ¼' };

const $ = (id) => document.getElementById(id);
const video = $('video');
const overlay = $('overlay');
const octx = overlay.getContext('2d');

const state = {
  protocol: null,
  decoder: null,
  detector: new DotDetector(),
  contrast: 50,
  size: null,
  timeSource: null,
  lastDots: [],
  flash: null,          // last decoded view, drawn briefly
  server: null,         // last /state payload
  statusById: new Map(),
  gravity: null,
  gravityAt: [],        // [t, up] ring buffer, in decoder time
  posting: false,
  fps: 0,
  lastClientId: undefined, // last view the server reported on
  counts: [],
  messageHold: 0,         // keep important messages up until this time
};

// ------------------------------------------------------------------ api

async function api(path, body) {
  const resp = await fetch(API + path, body === undefined ? {} : {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body),
  });
  if (!resp.ok) throw new Error(`${path}: HTTP ${resp.status}`);
  return resp.json();
}

function applyServerState(s) {
  if (!s) return;
  state.server = s;
  updateCounts((s.stats && s.stats.counts) || []);
  state.statusById = new Map((s.points || []).map((p) => [p[0], p[4]]));
  // report on each view once, when the server has processed it
  const last = s.last || {};
  if (last.client_id !== undefined && last.client_id !== null) {
    if (last.client_id !== state.lastClientId) {
      const first = state.lastClientId === undefined;
      state.lastClientId = last.client_id;
      if (!first) serverVerdict(last);
    }
  } else if (last.reason) {
    setMessage(last.reason);
  }
  if (s.groups && performance.now() - (state.groupsSetAt || 0) > 4000) {
    state.groups = s.groups;
    const b = $('btn-groups');
    b.textContent = GROUP_LABELS[s.groups] || 'Blink all';
    b.classList.toggle('on', s.groups > 1);
  }
  const preview = s.mode === 'preview';
  $('btn-finish').hidden = preview;
  $('btn-resume').hidden = !preview;
  if (s.running === false) setMessage('The tree engine is not running. Start a calibration.');
  if (viewer.open) viewer.update(s.points || []);
}

let pollTimer = null;
function poll() {
  clearTimeout(pollTimer);
  api('/state').then(applyServerState).catch(() => {}).finally(() => {
    pollTimer = setTimeout(poll, 1500);
  });
}

// --------------------------------------------------------------- camera

async function startCamera() {
  const video_ = {
    facingMode: { ideal: 'environment' },
    width: { ideal: 1280 },
    height: { ideal: 720 },
  };
  let stream;
  try {
    // a minimum frame rate stops the camera from using long exposures in the dark
    stream = await navigator.mediaDevices.getUserMedia({
      audio: false, video: { ...video_, frameRate: { min: 20, ideal: 30 } },
    });
  } catch (e) {
    stream = await navigator.mediaDevices.getUserMedia({
      audio: false, video: { ...video_, frameRate: { ideal: 30 } },
    });
  }
  video.srcObject = stream;
  await video.play();
  setupCameraControls(stream.getVideoTracks()[0]);
}

function setupCameraControls(track) {
  const caps = track.getCapabilities ? track.getCapabilities() : {};
  const settings = track.getSettings ? track.getSettings() : {};

  // Start dark: short exposure keeps the frame rate up, keeps LEDs as small
  // separate dots and hides the room. Manual exposure where available,
  // otherwise the lowest exposure compensation.
  const manual = caps.exposureMode && caps.exposureMode.includes('manual') && caps.exposureTime;
  if (manual) {
    // exposureTime is in 100 us units: start at 1/125 s
    const t = Math.min(caps.exposureTime.max, Math.max(caps.exposureTime.min, 80));
    settings.exposureTime = t;
    track.applyConstraints({ advanced: [{ exposureMode: 'manual', exposureTime: t }] })
      .catch(() => {});
  } else if (caps.exposureCompensation && caps.exposureCompensation.min !== undefined) {
    settings.exposureCompensation = caps.exposureCompensation.min;
    track.applyConstraints({ advanced: [{ exposureCompensation: caps.exposureCompensation.min }] })
      .catch(() => {});
  } else {
    state.noExposureControl = true;
  }

  const slider = (wrap, input, label, cap, key, extra) => {
    if (!cap || cap.max === undefined) return;
    $(wrap).hidden = false;
    const el = $(input);
    el.min = cap.min; el.max = cap.max; el.step = cap.step || 1;
    el.value = settings[key] !== undefined ? settings[key] : (cap.min + cap.max) / 2;
    $(label).textContent = el.value;
    el.addEventListener('input', () => {
      $(label).textContent = el.value;
      track.applyConstraints({ advanced: [{ ...extra, [key]: Number(el.value) }] })
        .catch((e) => setMessage('camera: ' + e.message));
    });
  };
  if (manual) {
    slider('exp-wrap', 'exp', 'exp-val', caps.exposureTime, 'exposureTime', { exposureMode: 'manual' });
    slider('iso-wrap', 'iso', 'iso-val', caps.iso, 'iso', { exposureMode: 'manual' });
  } else {
    slider('ev-wrap', 'ev', 'ev-val', caps.exposureCompensation, 'exposureCompensation', {});
  }
  if (caps.focusMode && caps.focusMode.includes('manual')) {
    const btn = $('btn-focus');
    btn.hidden = false;
    btn.addEventListener('click', () => {
      const s = track.getSettings();
      const locked = btn.classList.toggle('on');
      const c = locked
        ? { focusMode: 'manual', ...(s.focusDistance !== undefined ? { focusDistance: s.focusDistance } : {}) }
        : { focusMode: 'continuous' };
      track.applyConstraints({ advanced: [c] }).catch((e) => setMessage('camera: ' + e.message));
      btn.textContent = locked ? 'Focus locked' : 'Lock focus';
    });
  }
}

function listenGravity() {
  window.addEventListener('devicemotion', (e) => {
    const a = e.accelerationIncludingGravity;
    if (!a || a.x === null) return;
    const g = state.gravity;
    const k = 0.15; // low-pass: keep gravity, drop hand jitter
    state.gravity = g
      ? { x: g.x + k * (a.x - g.x), y: g.y + k * (a.y - g.y), z: g.z + k * (a.z - g.z) }
      : { x: a.x, y: a.y, z: a.z };
  });
}

function screenAngle() {
  return (screen.orientation && screen.orientation.angle) || window.orientation || 0;
}

// ----------------------------------------------------------- processing

const proc = document.createElement('canvas');
const pctx = proc.getContext('2d', { willReadFrequently: true });
let frameCount = 0;
let fpsT0 = performance.now();

function frameTime(now, meta) {
  if (!state.timeSource) {
    state.timeSource = meta && meta.captureTime ? 'capture'
      : meta && meta.mediaTime !== undefined ? 'media' : 'now';
  }
  if (state.timeSource === 'capture') return meta.captureTime;
  if (state.timeSource === 'media') return meta.mediaTime * 1000;
  return now;
}

function onFrame(now, meta) {
  const vw = video.videoWidth, vh = video.videoHeight;
  if (vw && vh) {
    const s = Math.min(1, PROCESS_MAX / Math.max(vw, vh));
    const w = Math.round(vw * s), h = Math.round(vh * s);
    if (!state.size || state.size[0] !== w || state.size[1] !== h) {
      state.size = [w, h];
      proc.width = w; proc.height = h;
      if (state.decoder) state.decoder.reset();
    }
    pctx.drawImage(video, 0, 0, w, h);
    const img = pctx.getImageData(0, 0, w, h);
    const dots = state.detector.detect(img.data, w, h, { contrast: state.contrast });
    state.lastDots = dots;

    const t = frameTime(now, meta);
    if (state.gravity) {
      state.gravityAt.push([t, cameraUp(state.gravity, screenAngle())]);
      if (state.gravityAt.length > 200) state.gravityAt.shift();
    }
    if (state.decoder) {
      const result = state.decoder.push(t, dots);
      if (result) onCycle(result);
      updateRing(state.decoder.phase(t));
    }

    frameCount++;
    if (now - fpsT0 > 1000) {
      state.fps = frameCount * 1000 / (now - fpsT0);
      frameCount = 0; fpsT0 = now;
    }
    const slow = state.fps > 0 && state.fps < 18 ? ' ⚠ low, lower the exposure' : '';
    $('meter').textContent = `${dots.length} lights · ${state.fps.toFixed(0)} fps${slow} · ${w}×${h}`;
    draw();
  }
  video.requestVideoFrameCallback(onFrame);
}

function gravityAt(t) {
  let best = null;
  for (const [gt, up] of state.gravityAt) {
    if (!best || Math.abs(gt - t) < Math.abs(best[0] - t)) best = [gt, up];
  }
  return best && Math.abs(best[0] - t) < 500 ? best[1] : null;
}

// Short actionable title + the numbers behind it, for a cycle that can't be used
function cycleFailure(r) {
  const decoded = `${r.obs.length} of ${r.sites} lights decoded`;
  const nextGroup = (state.groups || 1) < 4 ? GROUP_LABELS[(state.groups || 1) + 1] : null;
  if (r.error === 'motion') {
    return ['Hold steadier',
      `Moved ${Math.round(r.drift)} px during the ring (limit ${r.maxDrift}). Keep still until it completes.`];
  }
  if (r.error === 'framerate') {
    return ['Lower the exposure',
      `${r.lostBits} bits missed, camera at ${state.fps.toFixed(0)} fps. Use the exposure slider in ⚙.`];
  }
  if (r.sites < 2 * MIN_OBS) {
    return ['Aim at more of the tree',
      `Only ${r.sites} lights in view, ${decoded} (need ${MIN_OBS}).`];
  }
  if (r.merged + r.duplicates >= r.lost) {
    return [nextGroup ? `Lights overlap: tap ${nextGroup}` : 'Lights overlap: step closer',
      `${decoded}, ${r.merged + r.duplicates} merged with a neighbour.`];
  }
  return ["Don't twist or step during the ring",
    `${decoded}, ${r.lost} lights flickered out mid-cycle (movement, or hidden by branches).`];
}

// What the Pi made of a view we sent
function serverVerdict(last) {
  const known = last.n_known ?? '?';
  switch (last.code) {
    case 'registered':
      feedback('good', `View ${last.view_id + 1} placed`,
        `${last.n_obs} lights, ${known} were already placed. Take a step for the next one.`);
      break;
    case 'initialized':
      feedback('good', 'First views matched', 'The tree is located. Keep walking around it.');
      break;
    case 'waiting':
      setMessage('Now step 20–40° around the tree', null, 0,
        'One more viewpoint is needed to start placing lights.');
      break;
    case 'few_known':
      feedback('bad', 'Too close: get 6+ green lights in frame',
        `Only ${known} of the ${last.n_obs} decoded lights are placed already, need ${MIN_OBS}. ` +
        'Step back or include green/yellow lights.');
      break;
    case 'inconsistent':
      feedback('bad', "View didn't fit, hold steadier",
        `${known} placed lights in view didn't agree on where the phone is (motion blur or misreads).`);
      break;
    case 'size_changed':
      feedback('bad', 'Back to portrait', 'Keep the phone in the same orientation as at the start.');
      break;
    case 'too_few':
      feedback('bad', 'Aim at more of the tree', last.reason);
      break;
    default:
      if (last.accepted === false) feedback('bad', 'View rejected', last.reason);
      else if (last.reason) setMessage(last.reason);
  }
}

function onCycle(r) {
  state.flash = r.error ? null : { obs: r.obs, until: performance.now() + 1500 };
  if (r.error || r.obs.length < MIN_OBS) {
    const [title, detail] = cycleFailure(r);
    feedback('bad', title, detail);
    return;
  }
  const parts = [];
  if (r.invalid) parts.push(`${r.invalid} unreadable`);
  if (r.duplicates) parts.push(`${r.duplicates} overlapping`);
  const overlap = r.merged + r.duplicates;
  if (overlap > 0.3 * r.sites && (state.groups || 1) < 4) {
    parts.push('many overlap here, try ' + GROUP_LABELS[(state.groups || 1) + 1]);
  }
  const title = `${r.obs.length} of ${r.sites} lights decoded`;
  if (state.posting) {
    setMessage(title + ', skipped', null, 0, 'Still sending the previous view.');
    return;
  }
  setMessage(title + ', sending…', null, 0, parts.join(' · '));
  state.posting = true;
  api('/view', {
    obs: r.obs,
    size: state.size,
    up: gravityAt(r.t),
    client_id: Math.round(r.t),
  }).then(applyServerState)
    .catch((e) => setMessage('send failed: ' + e.message))
    .finally(() => { state.posting = false; });
}

// -------------------------------------------------------------- drawing

function displayRect() {
  // video uses object-fit: contain, find where the image actually is
  const cw = overlay.clientWidth, ch = overlay.clientHeight;
  const [w, h] = state.size || [1, 1];
  const s = Math.min(cw / w, ch / h);
  return { s, ox: (cw - w * s) / 2, oy: (ch - h * s) / 2 };
}

function draw() {
  const dpr = window.devicePixelRatio || 1;
  const cw = overlay.clientWidth, ch = overlay.clientHeight;
  if (overlay.width !== cw * dpr || overlay.height !== ch * dpr) {
    overlay.width = cw * dpr; overlay.height = ch * dpr;
  }
  octx.setTransform(dpr, 0, 0, dpr, 0, 0);
  octx.clearRect(0, 0, cw, ch);
  const { s, ox, oy } = displayRect();

  octx.strokeStyle = 'rgba(255,255,255,0.55)';
  octx.lineWidth = 1;
  for (const d of state.lastDots) {
    octx.beginPath();
    octx.arc(ox + d.x * s, oy + d.y * s, 5, 0, 2 * Math.PI);
    octx.stroke();
  }

  const f = state.flash;
  if (f && performance.now() < f.until) {
    octx.globalAlpha = Math.min(1, (f.until - performance.now()) / 600);
    for (const [id, x, y] of f.obs) {
      octx.fillStyle = STATUS_CSS[state.statusById.get(id) ?? 1];
      octx.beginPath();
      octx.arc(ox + x * s, oy + y * s, 4, 0, 2 * Math.PI);
      octx.fill();
    }
    octx.globalAlpha = 1;
  }
}

function updateRing(phase) {
  const fill = $('ring-fill');
  const c = 2 * Math.PI * 15;
  const locked = phase !== null;
  fill.style.strokeDasharray = `${c}`;
  fill.style.strokeDashoffset = `${locked ? c * (1 - phase) : c}`;
  $('ring').classList.toggle('locked', locked);
  $('sync').textContent = locked ? 'synced with the tree' : 'searching for the tree…';
}

// kind: 'bad' (red flash + vibration), 'good' (green pulse) or null
function setMessage(title, kind = null, hold = 0, detail = '') {
  const now = performance.now();
  if (!kind && now < state.messageHold) return;  // don't overwrite feedback too fast
  $('msg-title').textContent = title;
  $('msg-detail').textContent = detail;
  $('message').className = kind || '';
  state.messageHold = hold ? now + hold : 0;
}

function feedback(kind, title, detail = '') {
  setMessage(title, kind, kind === 'bad' ? 4000 : 2500, detail);
  const f = $('flash');
  f.className = '';
  void f.offsetWidth;  // restart the animation
  f.className = kind;
  if (kind === 'bad' && navigator.vibrate) navigator.vibrate([120, 80, 120]);
}

function updateCounts(counts) {
  if (!counts.length) return;
  const total = counts.reduce((a, b) => a + b, 0) || 1;
  counts.forEach((c, i) => {
    $('seg' + i).style.flexGrow = c / total;
    const b = $('c' + i);
    if (state.counts[i] !== c) {
      b.textContent = c;
      if (state.counts[i] !== undefined) {
        b.classList.remove('bump');
        void b.offsetWidth;
        b.classList.add('bump');
      }
    }
  });
  state.counts = counts;
}

// ------------------------------------------------------------ 3D viewer

const viewer = {
  open: false,
  ctx: null,
  async show() {
    this.open = true;
    $('viewer').hidden = false;
    if (!this.ctx) {
      const THREE = await import('three');
      const { OrbitControls } = await import('three/examples/jsm/controls/OrbitControls.js');
      const el = $('viewer');
      const renderer = new THREE.WebGLRenderer({ antialias: true });
      renderer.setPixelRatio(window.devicePixelRatio || 1);
      el.appendChild(renderer.domElement);
      const scene = new THREE.Scene();
      scene.background = new THREE.Color(0x05070a);
      const camera = new THREE.PerspectiveCamera(45, 1, 0.01, 100);
      camera.position.set(1.6, 0.9, 1.6);
      const controls = new OrbitControls(camera, renderer.domElement);
      controls.target.set(0, 0.5, 0);
      controls.autoRotate = true;
      controls.autoRotateSpeed = 1.5;
      const geometry = new THREE.BufferGeometry();
      const material = new THREE.PointsMaterial({ size: 0.025, vertexColors: true });
      scene.add(new THREE.Points(geometry, material));
      const resize = () => {
        const w = el.clientWidth, h = el.clientHeight;
        renderer.setSize(w, h);
        camera.aspect = w / h;
        camera.updateProjectionMatrix();
      };
      window.addEventListener('resize', resize);
      resize();
      const loop = () => {
        if (this.open) {
          controls.update();
          renderer.render(scene, camera);
        }
        requestAnimationFrame(loop);
      };
      loop();
      this.ctx = { THREE, geometry };
    }
    this.update((state.server && state.server.points) || []);
  },
  hide() {
    this.open = false;
    $('viewer').hidden = true;
  },
  update(points) {
    if (!this.ctx) return;
    const { THREE, geometry } = this.ctx;
    const pos = new Float32Array(points.length * 3);
    const col = new Float32Array(points.length * 3);
    const color = new THREE.Color();
    points.forEach(([, x, y, z, st], i) => {
      pos.set([x, z, -y], 3 * i);  // tree z-up -> three.js y-up
      color.set(STATUS_CSS[st]);
      col.set([color.r, color.g, color.b], 3 * i);
    });
    geometry.setAttribute('position', new THREE.BufferAttribute(pos, 3));
    geometry.setAttribute('color', new THREE.BufferAttribute(col, 3));
    geometry.computeBoundingSphere();
  },
};

// ------------------------------------------------------------- controls

async function begin(resume) {
  $('start-error').textContent = '';
  if (!window.isSecureContext || !navigator.mediaDevices) {
    $('start-error').textContent = 'Camera access needs a secure origin. In Chrome on Android, ' +
      'open chrome://flags/#unsafely-treat-insecure-origin-as-secure, add ' +
      location.origin + ', relaunch Chrome and reload this page.';
    return;
  }
  try {
    if (document.documentElement.requestFullscreen) {
      await document.documentElement.requestFullscreen().catch(() => {});
      if (screen.orientation && screen.orientation.lock) {
        await screen.orientation.lock('portrait').catch(() => {});
      }
    }
    state.protocol = await api('/protocol');
    state.decoder = new CycleDecoder(state.protocol);
    if (resume !== null) await api('/start', { resume });
    await startCamera();
    listenGravity();
  } catch (e) {
    $('start-error').textContent = e.message;
    return;
  }
  $('start').hidden = true;
  setMessage(state.noExposureControl
    ? 'This camera has no exposure control: keep the room dark and stay 2+ m from the tree.'
    : resume === null ? 'Reconnected to the running session.' : 'Starting the tree…');
  video.requestVideoFrameCallback(onFrame);
  poll();
}

$('btn-new').addEventListener('click', () => begin(false));
$('btn-continue').addEventListener('click', () => {
  const running = state.server && state.server.running;
  begin(running ? null : true);
});
$('btn-finish').addEventListener('click', () => {
  setMessage('Solving and saving…');
  api('/command', { command: 'finish' }).then(applyServerState).catch((e) => setMessage(e.message));
});
$('btn-resume').addEventListener('click', () => {
  api('/command', { command: 'resume' }).then(applyServerState).catch((e) => setMessage(e.message));
});
$('btn-reset').addEventListener('click', () => {
  if (!confirm('Discard every captured view?')) return;
  api('/command', { command: 'reset' }).then(applyServerState).catch((e) => setMessage(e.message));
});
$('btn-settings').addEventListener('click', () => { $('settings').hidden = !$('settings').hidden; });
$('btn-3d').addEventListener('click', () => viewer.show());
$('btn-groups').addEventListener('click', () => {
  const next = ((state.groups || 1) % 4) + 1;
  state.groups = next;
  state.groupsSetAt = performance.now();
  $('btn-groups').textContent = GROUP_LABELS[next];
  $('btn-groups').classList.toggle('on', next > 1);
  api('/command', { command: 'groups', groups: next }).then(applyServerState)
    .catch((e) => setMessage(e.message));
});
$('btn-3d-close').addEventListener('click', () => viewer.hide());
$('thr').addEventListener('input', (e) => {
  state.contrast = Number(e.target.value);
  $('thr-val').textContent = state.contrast;
});
$('thr-val').textContent = state.contrast;

// on load: is a session already running on the tree?
api('/state').then((s) => {
  state.server = s;
  if (s.running) $('btn-continue').textContent = 'Continue the running session';
}).catch(() => {});
