// Camera-side decoding of the blink protocol. Keep in sync with
// calibration/protocol.py (cycle layout, bit order, parity, Manchester).
//
// Pure functions/classes, no DOM: unit-tested under node (vision.test.mjs).

export function codeBits(p) {
  return p.id_bits + 1;
}

export function cycleSlots(p) {
  return p.sync.length + 2 * codeBits(p);
}

// LED index -> on/off per data slot (encoder, used by tests and the simulator)
export function ledSymbols(i, p) {
  const n = p.id_bits;
  const bits = [];
  for (let b = 0; b < n; b++) bits.push((i >> (n - 1 - b)) & 1);
  bits.push(bits.reduce((a, b) => a + b, 0) % 2);
  const out = [];
  for (const b of bits) out.push(...(b ? [1, 0] : [0, 1]));
  return out;
}

// on/off per data slot -> LED index, or -1 when invalid. A slot may be -1
// (no usable frame / undecided): each bit is sent as a complementary pair, so
// one known half is enough.
export function decodeSymbols(sym, p) {
  const nb = codeBits(p);
  let id = 0;
  let ones = 0;
  for (let b = 0; b < nb; b++) {
    const a = sym[2 * b];
    const c = sym[2 * b + 1];
    let bit;
    if (a === 1 && c === 0) bit = 1;
    else if (a === 0 && c === 1) bit = 0;
    else if (a === -1 && c !== -1) bit = 1 - c;
    else if (c === -1 && a !== -1) bit = a;
    else return -1; // (on,on) = two LEDs merged, (off,off) = missed/occluded
    if (b < nb - 1) {
      id = (id << 1) | bit;
      ones += bit;
    } else if (ones % 2 !== bit) {
      return -1; // parity
    }
  }
  return id < p.nled ? id : -1;
}

// Light detection on an RGBA buffer: small points much brighter than their
// surroundings. Brightness is max(r,g,b) so red and green status colors count
// alike; the surroundings are a box mean of `radius` px, so evenly lit areas
// (walls, windows, lamps, the glow around the tree) are ignored, only sharp
// peaks remain.
export class DotDetector {
  constructor() {
    this.v = null;
    this.mask = null;
    this.stack = null;
    this.integral = null;
  }

  detect(data, w, h, { contrast = 50, floor = 60, radius = 16, minArea = 2, maxArea = 1500 } = {}) {
    const n = w * h;
    if (!this.v || this.v.length !== n) {
      this.v = new Uint8Array(n);
      this.mask = new Uint8Array(n);
      this.stack = new Int32Array(n);
      this.integral = new Uint32Array((w + 1) * (h + 1));
    }
    const V = this.v, mask = this.mask, stack = this.stack, I = this.integral;
    const W1 = w + 1;
    for (let y = 0, i = 0, j = 0; y < h; y++) {
      let row = 0;
      for (let x = 0; x < w; x++, i++, j += 4) {
        const r = data[j], g = data[j + 1], b = data[j + 2];
        const v = r > g ? (r > b ? r : b) : (g > b ? g : b);
        V[i] = v;
        row += v;
        I[(y + 1) * W1 + x + 1] = I[y * W1 + x + 1] + row;
      }
    }
    const localMean = (x, y) => {
      const x0 = x > radius ? x - radius : 0, x1 = x + radius + 1 < w ? x + radius + 1 : w;
      const y0 = y > radius ? y - radius : 0, y1 = y + radius + 1 < h ? y + radius + 1 : h;
      const sum = I[y1 * W1 + x1] - I[y0 * W1 + x1] - I[y1 * W1 + x0] + I[y0 * W1 + x0];
      return sum / ((x1 - x0) * (y1 - y0));
    };
    for (let y = 0, i = 0; y < h; y++) {
      for (let x = 0; x < w; x++, i++) {
        const v = V[i];
        mask[i] = v >= floor && v - localMean(x, y) >= contrast ? 1 : 0;
      }
    }

    const dots = [];
    const cap = stack.length;
    for (let i = 0; i < n; i++) {
      if (!mask[i]) continue;
      let sp = 0;
      stack[sp++] = i;
      let sw = 0, sx = 0, sy = 0, area = 0, peak = 0;
      let xmin = w, xmax = 0, ymin = h, ymax = 0;
      while (sp) {
        const k = stack[--sp];
        if (!mask[k]) continue;
        mask[k] = 0;
        const x = k % w;
        const y = (k - x) / w;
        const v = V[k];
        const wt = v - floor + 1;
        sw += wt; sx += wt * x; sy += wt * y; area++;
        if (v > peak) peak = v;
        if (x < xmin) xmin = x; if (x > xmax) xmax = x;
        if (y < ymin) ymin = y; if (y > ymax) ymax = y;
        if (sp + 4 >= cap) continue;
        if (x > 0 && mask[k - 1]) stack[sp++] = k - 1;
        if (x < w - 1 && mask[k + 1]) stack[sp++] = k + 1;
        if (y > 0 && mask[k - w]) stack[sp++] = k - w;
        if (y < h - 1 && mask[k + w]) stack[sp++] = k + w;
      }
      if (area < minArea || area > maxArea) continue;
      // reject streaks (edges of bright areas, reflections), keep round-ish spots
      const bw = xmax - xmin + 1, bh = ymax - ymin + 1;
      if (Math.max(bw, bh) > 3 * Math.min(bw, bh) + 2) continue;
      dots.push({ x: sx / sw + 0.5, y: sy / sw + 0.5, area, peak });
    }
    return dots;
  }
}

function median(arr) {
  const s = [...arr].sort((a, b) => a - b);
  const m = s.length >> 1;
  return s.length % 2 ? s[m] : (s[m - 1] + s[m]) / 2;
}

// Turns a stream of (timestamp, dots) into decoded views, one per cycle.
//
// - Finds the ON->OFF sync edge from the dot count and phase-locks to it
//   across cycles (the period is known exactly).
// - Takes LED positions ("sites") from a frame in the middle of the ON slots.
//   That frame is the view's single capture instant.
// - Follows the sites through the data slots (median drift compensation for
//   hand shake), votes on/off per slot and decodes each site's index.
export class CycleDecoder {
  constructor(protocol, opts = {}) {
    this.p = protocol;
    this.T = protocol.slot_ms;
    this.nData = 2 * codeBits(protocol);
    this.P = cycleSlots(protocol) * this.T;
    this.o = {
      dropRatio: 0.15,   // "off" if dot count falls below this fraction of ON
      onRatio: 0.7,      // "on" if dot count is above this fraction of ON
      minSites: 8,
      margin: 0.15,      // ignore frames this close (in slots) to a slot boundary
      matchRadius: 10,   // px, max distance from a site to count it as lit
      maxDrift: 90,      // px, give up on the cycle beyond this much motion
      ...opts,
    };
    this.frames = [];
    this.edge = null;    // {lo, hi} interval of the last sync edge
    this.lastEdgeT = -Infinity;
    this.pending = null;
    this.locked = false;
  }

  reset() {
    this.frames = [];
    this.edge = null;
    this.pending = null;
    this.locked = false;
    this.lastEdgeT = -Infinity;
  }

  // progress through the current cycle, 0..1, or null when not synced
  phase(t) {
    if (!this.edge || t - this.edgeTime() > 2 * this.P) return null;
    const rel = (t - this.edgeTime() + 2 * this.T) % this.P;
    return rel / this.P;
  }

  edgeTime() {
    return (this.edge.lo + this.edge.hi) / 2;
  }

  push(t, dots) {
    const frame = { t, dots, n: dots.length };
    this.frames.push(frame);
    const keepFrom = t - this.P - 4 * this.T;
    while (this.frames.length && this.frames[0].t < keepFrom) this.frames.shift();

    let result = null;
    if (this.pending && t >= this.pending.dataEnd) {
      result = this.decode(this.pending);
      this.pending = null;
    }
    this.detectEdge(frame);
    return result;
  }

  detectEdge(cur) {
    const { dropRatio, onRatio, minSites } = this.o;
    const T = this.T;
    if (cur.t - this.lastEdgeT < this.P / 2) return;
    const before = this.frames.filter((f) => f !== cur && f.t >= cur.t - 2.5 * T);
    if (!before.length) return;
    const ref = Math.max(...before.map((f) => f.n));
    if (ref < minSites || cur.n > dropRatio * ref) return;

    // last fully-on frame before the drop
    let lo = null;
    for (let i = before.length - 1; i >= 0; i--) {
      if (before[i].n >= onRatio * ref) { lo = before[i].t; break; }
    }
    if (lo === null || cur.t - lo > 2 * T) return;
    let edge = { lo, hi: cur.t };

    // phase lock: intersect with the prediction from previous edges
    if (this.edge) {
      const m = Math.round((cur.t - this.edgeTime()) / this.P);
      if (m >= 1 && m <= 20) {
        const slack = 2 + 0.0005 * m * this.P;
        const plo = this.edge.lo + m * this.P - slack;
        const phi = this.edge.hi + m * this.P + slack;
        const ilo = Math.max(plo, edge.lo);
        const ihi = Math.min(phi, edge.hi);
        if (ilo <= ihi) {
          edge = { lo: ilo, hi: ihi };
          this.locked = true;
        } else {
          this.locked = false;
        }
      }
    }
    this.edge = edge;
    this.lastEdgeT = cur.t;
    const te = (edge.lo + edge.hi) / 2;

    // sites: the ON frame closest to the middle of the two ON slots
    let best = null;
    for (const f of before) {
      if (f.t < te - 1.8 * T || f.t > te - 0.2 * T || f.n < onRatio * ref) continue;
      if (!best || Math.abs(f.t - (te - T)) < Math.abs(best.t - (te - T))) best = f;
    }
    if (!best) {
      this.lastFailure = 'no clean ON frame';
      return;
    }
    this.pending = {
      te,
      siteFrame: best,
      dataStart: te + 2 * T,
      dataEnd: te + 2 * T + this.nData * T,
    };
  }

  decode(c) {
    const { margin, matchRadius, maxDrift } = this.o;
    const T = this.T;
    const sites = c.siteFrame.dots.map((d) => ({ x: d.x, y: d.y }));
    const m = sites.length;

    // per-site radius: never reach halfway to the nearest other site
    const radius = new Float32Array(m);
    for (let i = 0; i < m; i++) {
      let nn = Infinity;
      for (let j = 0; j < m; j++) {
        if (i === j) continue;
        const dx = sites[i].x - sites[j].x, dy = sites[i].y - sites[j].y;
        const d = dx * dx + dy * dy;
        if (d < nn) nn = d;
      }
      radius[i] = Math.min(matchRadius, 0.5 * Math.sqrt(nn));
    }

    const onVotes = [];
    const frameVotes = new Int32Array(this.nData);
    for (let k = 0; k < this.nData; k++) onVotes.push(new Int32Array(m));

    let dx = 0, dy = 0, maxShift = 0;
    const frames = this.frames.filter((f) => f.t > c.siteFrame.t && f.t <= c.dataEnd);
    for (const f of frames) {
      // nearest site for each dot (with current drift)
      const nearest = [];
      for (const d of f.dots) {
        let bi = -1, bd = Infinity;
        for (let i = 0; i < m; i++) {
          const ex = sites[i].x + dx - d.x, ey = sites[i].y + dy - d.y;
          const dd = ex * ex + ey * ey;
          if (dd < bd) { bd = dd; bi = i; }
        }
        nearest.push([bi, bd]);
      }
      // update drift from confident matches
      const rx = [], ry = [];
      f.dots.forEach((d, j) => {
        const [i, dd] = nearest[j];
        if (i >= 0 && dd < 4 * matchRadius * matchRadius) {
          rx.push(d.x - (sites[i].x + dx));
          ry.push(d.y - (sites[i].y + dy));
        }
      });
      if (rx.length >= 3) {
        dx += median(rx);
        dy += median(ry);
        maxShift = Math.max(maxShift, Math.hypot(dx, dy));
      }

      const rel = (f.t - c.dataStart) / T;
      const k = Math.floor(rel);
      const ph = rel - k;
      if (k < 0 || k >= this.nData || ph < margin || ph > 1 - margin) continue;

      frameVotes[k]++;
      const lit = new Uint8Array(m);
      for (const d of f.dots) {
        let bi = -1, bd = Infinity;
        for (let i = 0; i < m; i++) {
          const ex = sites[i].x + dx - d.x, ey = sites[i].y + dy - d.y;
          const dd = ex * ex + ey * ey;
          if (dd < bd) { bd = dd; bi = i; }
        }
        if (bi >= 0 && bd <= radius[bi] * radius[bi]) lit[bi] = 1;
      }
      for (let i = 0; i < m; i++) onVotes[k][i] += lit[i];
    }

    const result = {
      t: c.siteFrame.t,
      sites: m,
      obs: [],
      invalid: 0,
      merged: 0,       // invalid because the light was on in both halves of a bit (blobs merged)
      lost: 0,         // invalid because it vanished/flickered (motion, occlusion)
      duplicates: 0,
      lostBits: 0,
      drift: maxShift,
      locked: this.locked,
    };
    // a bit is lost only when both of its (complementary) slots had no frame
    let lostBits = 0;
    for (let b = 0; b < this.nData / 2; b++) {
      if (!frameVotes[2 * b] && !frameVotes[2 * b + 1]) lostBits++;
    }
    result.missingSlots = frameVotes.filter((v) => v === 0).length;
    result.lostBits = lostBits;
    if (lostBits) {
      result.error = 'framerate';
      return result;
    }
    if (maxShift > maxDrift) {
      result.error = 'motion';
      result.maxDrift = maxDrift;
      return result;
    }

    const byId = new Map();
    for (let i = 0; i < m; i++) {
      const sym = new Array(this.nData);
      for (let k = 0; k < this.nData; k++) {
        if (!frameVotes[k]) { sym[k] = -1; continue; }
        const fr = onVotes[k][i] / frameVotes[k];
        sym[k] = fr > 0.5 ? 1 : fr < 0.5 ? 0 : -1;
      }
      const id = decodeSymbols(sym, this.p);
      if (id < 0) {
        result.invalid++;
        let both = false;
        for (let k = 0; k < this.nData; k += 2) if (sym[k] === 1 && sym[k + 1] === 1) both = true;
        if (both) result.merged++; else result.lost++;
        continue;
      }
      if (!byId.has(id)) byId.set(id, []);
      byId.get(id).push(i);
    }
    for (const [id, list] of byId) {
      if (list.length > 1) { result.duplicates += list.length; continue; }
      const s = sites[list[0]];
      result.obs.push([id, +s.x.toFixed(2), +s.y.toFixed(2)]);
    }
    result.obs.sort((a, b) => a[0] - b[0]);
    return result;
  }
}

// Gravity "up" in OpenCV camera coordinates (x right, y down, z forward) for
// the rear camera, from DeviceMotion accelerationIncludingGravity (which
// points up when the phone is still) and the screen orientation angle.
export function cameraUp(acc, screenAngle) {
  const a = ((screenAngle % 360) + 360) % 360 * Math.PI / 180;
  const c = Math.cos(a), s = Math.sin(a);
  // device frame -> screen frame (x right, y up)
  const sx = c * acc.x - s * acc.y;
  const sy = s * acc.x + c * acc.y;
  const v = [sx, -sy, -acc.z];
  const n = Math.hypot(...v);
  return n > 1e-6 ? v.map((x) => x / n) : null;
}
