// Synthetic test of the camera-side decoder. Run with:
//   node webapp/src/calibrate/vision.test.mjs
import assert from 'node:assert/strict';
import { execFileSync } from 'node:child_process';
import { fileURLToPath } from 'node:url';
import path from 'node:path';
import {
  DotDetector, CycleDecoder, ledSymbols, decodeSymbols, cycleSlots, cameraUp,
} from './vision.mjs';

const here = path.dirname(fileURLToPath(import.meta.url));
const protocol = { nled: 499, slot_ms: 125, sync: [1, 1, 0, 0], id_bits: 9 };

// --- 1. encoder/decoder round trip, and agreement with protocol.py --------
for (let i = 0; i < protocol.nled; i++) {
  assert.equal(decodeSymbols(ledSymbols(i, protocol), protocol), i);
}
// any single flipped slot must be rejected
for (const i of [0, 1, 255, 498]) {
  const sym = ledSymbols(i, protocol);
  for (let k = 0; k < sym.length; k++) {
    const bad = [...sym];
    bad[k] ^= 1;
    assert.equal(decodeSymbols(bad, protocol), -1, `flip ${k} of ${i}`);
  }
}
// one half of a pair missing (-1): the other half carries the bit
for (const i of [0, 7, 300, 498]) {
  const sym = ledSymbols(i, protocol);
  for (let k = 0; k < sym.length; k++) {
    const gap = [...sym];
    gap[k] = -1;
    assert.equal(decodeSymbols(gap, protocol), i, `gap ${k} of ${i}`);
  }
  const both = [...sym];
  both[2] = -1; both[3] = -1;
  assert.equal(decodeSymbols(both, protocol), -1, 'a fully missing bit is invalid');
}
try {
  const py = execFileSync('python3', ['-c',
    'import json,sys; sys.path.insert(0, sys.argv[1]); import protocol as p; ' +
    'print(json.dumps({"proto": p.protocol_dict(499), "sym": [p.led_symbols(i, 499) for i in range(499)]}))',
    path.join(here, '../../../calibration')]).toString();
  const ref = JSON.parse(py);
  assert.equal(ref.proto.id_bits, protocol.id_bits);
  assert.equal(ref.proto.cycle_slots, cycleSlots(protocol));
  for (let i = 0; i < protocol.nled; i++) assert.deepEqual(ledSymbols(i, protocol), ref.sym[i]);
  console.log('encoder matches protocol.py');
} catch (e) {
  if (e.code === 'ERR_ASSERTION') throw e;
  console.log('skipped protocol.py cross-check:', e.message.split('\n')[0]);
}

// gravity: phone upright in portrait, up is -y in camera coordinates
assert.deepEqual(cameraUp({ x: 0, y: 9.8, z: 0 }, 0).map((v) => Math.round(v) + 0), [0, -1, 0]);
// landscape (screen angle 90): device +x points up
assert.deepEqual(cameraUp({ x: 9.8, y: 0, z: 0 }, 90).map((v) => Math.round(v) + 0), [0, -1, 0]);

// --- 2. synthetic camera ------------------------------------------------
let falseDots = 0;
function rng(seed) {
  let s = seed >>> 0;
  return () => ((s = (s * 1664525 + 1013904223) >>> 0) / 4294967296);
}

function simulate(seed, { seconds = 14, fps = 30, readout = 25, w = 960, h = 540, motion = 1 } = {}) {
  const rand = rng(seed);
  const gauss = () => Math.sqrt(-2 * Math.log(rand() + 1e-12)) * Math.cos(2 * Math.PI * rand());
  const T = protocol.slot_ms;
  const nSlots = cycleSlots(protocol);

  // visible LEDs placed in a tree-like triangle, at least 7 px apart
  const leds = [];
  const shuffled = [...Array(protocol.nled).keys()].sort(() => rand() - 0.5);
  for (const id of shuffled.slice(0, 260)) {
    for (let tries = 0; tries < 200; tries++) {
      const y = 40 + rand() * (h - 80);
      const half = ((y - 40) / (h - 80)) * 300;
      const x = w / 2 + (rand() * 2 - 1) * half;
      if (leds.every((l) => Math.hypot(l.x - x, l.y - y) > 7)) {
        leds.push({ id, x, y, color: [[255, 0, 0], [255, 170, 0], [0, 255, 0]][id % 3] });
        break;
      }
    }
  }
  // a few merged pairs (closer than the blob size): must never decode wrongly
  for (let k = 0; k < 6; k++) {
    const a = leds[k];
    leds.push({ id: shuffled[300 + k], x: a.x + 1.5, y: a.y + 1, color: a.color });
  }

  const symbols = new Map(leds.map((l) => [l.id, ledSymbols(l.id, protocol)]));
  const t0 = 1000 + rand() * 3000;           // Pi schedule start
  const slotJitter = Array.from({ length: 2000 }, () => gauss() * 2);
  const isOn = (id, t) => {
    const k = Math.floor((t - t0) / T);
    if (k < 0) return false;
    if (t - t0 - k * T < slotJitter[k % 2000]) return isOn(id, t - T); // late update
    const s = k % nSlots;
    if (s < protocol.sync.length) return protocol.sync[s] === 1;
    return symbols.get(id)[s - protocol.sync.length] === 1;
  };
  const drift = (t) => [motion * 18 * Math.sin(t / 900) + gauss() * 0.3 * motion,
    motion * 10 * Math.sin(t / 1300) + gauss() * 0.3 * motion];

  const WIN = { x0: 10, x1: 130, y0: 20, y1: 110 };
  const GLOW = { x: 880, y: 130 };
  const noise = new Uint8Array(w * h + 4096).map(() => (rand() * 35) | 0);
  const det = new DotDetector();
  const dec = new CycleDecoder(protocol);
  const buf = new Uint8ClampedArray(w * h * 4);
  const results = [];
  const truthAt = new Map();

  for (let k = 0; k < (seconds * fps) | 0; k++) {
    const t = 0 + k * (1000 / fps) + gauss() * 1.5;
    const off = (k * 977) % 4096;
    for (let i = 0; i < w * h; i++) {
      const v = noise[i + off];
      buf[4 * i] = v; buf[4 * i + 1] = v; buf[4 * i + 2] = v; buf[4 * i + 3] = 255;
    }
    // distractors: a bright window and the soft glow of a lamp. Must never be
    // detected as lights.
    for (let yy = WIN.y0; yy < WIN.y1; yy++) {
      for (let xx = WIN.x0; xx < WIN.x1; xx++) {
        const p = 4 * (yy * w + xx);
        buf[p] = buf[p + 1] = buf[p + 2] = 215 + noise[yy * w + xx + off] / 4;
      }
    }
    for (let yy = GLOW.y - 80; yy < GLOW.y + 80; yy++) {
      for (let xx = GLOW.x - 80; xx < GLOW.x + 80; xx++) {
        const g = 190 * Math.exp(-((xx - GLOW.x) ** 2 + (yy - GLOW.y) ** 2) / (2 * 35 ** 2));
        const p = 4 * (yy * w + xx);
        buf[p] = Math.max(buf[p], g); buf[p + 1] = Math.max(buf[p + 1], g * 0.8);
      }
    }
    const [ddx, ddy] = drift(t);
    const truth = [];
    for (const l of leds) {
      const x = l.x + ddx, y = l.y + ddy;
      truth.push({ id: l.id, x, y });
      if (!isOn(l.id, t + (y / h) * readout + 4)) continue;
      for (let yy = Math.floor(y - 4); yy <= y + 4; yy++) {
        for (let xx = Math.floor(x - 4); xx <= x + 4; xx++) {
          if (xx < 0 || yy < 0 || xx >= w || yy >= h) continue;
          const g = Math.exp(-((xx + 0.5 - x) ** 2 + (yy + 0.5 - y) ** 2) / (2 * 1.4 ** 2)) * 1.6;
          const p = 4 * (yy * w + xx);
          for (let c = 0; c < 3; c++) buf[p + c] = Math.max(buf[p + c], Math.min(255, l.color[c] * g + 60 * g));
        }
      }
    }
    truthAt.set(t, truth);
    const dots = det.detect(buf, w, h);
    for (const d of dots) {
      const inWin = d.x > WIN.x0 - 3 && d.x < WIN.x1 + 3 && d.y > WIN.y0 - 3 && d.y < WIN.y1 + 3;
      const inGlow = Math.hypot(d.x - GLOW.x, d.y - GLOW.y) < 80;
      if (inWin || inGlow) falseDots++;
    }
    const r = dec.push(t, dots);
    if (r) results.push({ ...r, truth: truthAt.get(r.t) });
  }
  return { results, leds };
}

// --- 3. decode and score ------------------------------------------------
let totalOk = 0, totalWrong = 0, cycles = 0;
const scenarios = [
  { seed: 1 }, { seed: 2 }, { seed: 3 },
  // harsher: 24 fps, slow rolling shutter, twice the hand motion
  { seed: 4, fps: 24, readout: 33, motion: 2 },
  // dark room, long exposures: the phone drops to 12 fps
  { seed: 5, fps: 12, readout: 33 },
];
for (const { seed, ...opts } of scenarios) {
  const { results, leds } = simulate(seed, opts);
  const merged = new Set(leds.filter((l) => leds.some((o) => o !== l && Math.hypot(o.x - l.x, o.y - l.y) < 3)).map((l) => l.id));
  for (const r of results) {
    assert.ok(!r.error, r.error);
    let ok = 0, wrong = 0;
    for (const [id, x, y] of r.obs) {
      const t = r.truth.find((p) => p.id === id);
      if (t && Math.hypot(t.x - x, t.y - y) < 1.5 && !merged.has(id)) ok++;
      else wrong++;
    }
    console.log(`seed ${seed}: ${r.sites} sites -> ${ok} decoded, ${wrong} wrong, ${r.invalid} invalid, ` +
      `${r.duplicates} duplicates, drift ${r.drift.toFixed(1)}px, locked=${r.locked}`);
    totalOk += ok; totalWrong += wrong; cycles++;
    assert.ok(ok >= 0.9 * (leds.length - 12), `too few decoded: ${ok}`);
    assert.ok(r.invalid + r.duplicates >= 6, 'merged pairs should be rejected');
    assert.ok(r.merged >= 5, `merged pairs should be classified as merged (${r.merged})`);
  }
}
assert.equal(falseDots, 0, 'window/glow detected as lights');
assert.ok(cycles >= 15, `expected >= 3 cycles per run, got ${cycles}`);
assert.equal(totalWrong, 0);
console.log(`OK: ${cycles} cycles, ${totalOk} correct observations, ${totalWrong} wrong`);
