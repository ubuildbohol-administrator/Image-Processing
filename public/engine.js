// Image engine. The whole file is one function so the page can start it as a Web Worker
// from a blob, which also works when index.html is opened straight from disk.
function engine(self) {
  // Images are { w, h, d: Uint8ClampedArray RGBA, s: scale relative to the full-size photo }.
  const words = d => new Uint32Array(d.buffer, d.byteOffset, d.length / 4); // one RGBA pixel per number
  const like = (img, d = new Uint8ClampedArray(img.d.length)) => ({ w: img.w, h: img.h, s: img.s, d });

  // ── Color looks: per channel [scale, shift] ──────────────────────────────────
  const LOOKS = {
    warm: [[1, 30], [1, 10], [1, -20]],
    boost: [[1.2, 0], [1.2, 0], [1.2, 0]],
    vintage: [[0.9, 40], [0.7, 20], [0.5, 0]],
    arctic: [[1, -20], [1, 10], [1, 40]],
    invert: [[-1, 255], [-1, 255], [-1, 255]],
    fade: [[0.7, 50], [0.7, 50], [0.7, 50]],
    sunset: [[1, 50], [1, -10], [1, -40]],
    matte: [[0.85, 20], [0.85, 20], [0.85, 20]],
    lush: [[1, -15], [1, 35], [1, -15]],
    dreamy: [[0.8, 40], [0.8, 30], [0.9, 50]],
  };
  const MATTE_CAP = 220;

  function look(img, name, strength) {
    const { d } = img, out = like(img), o = out.d, n = d.length, k = strength / 100;
    if (LOOKS[name]) {
      const cap = name === 'matte' ? MATTE_CAP : 255;
      const [R, G, B] = LOOKS[name].map(([a, b]) => Uint8Array.from({ length: 256 }, (_, i) => {
        const v = Math.max(0, Math.min(cap, i * a + b)) | 0;
        return i + (v - i) * k;
      }));
      for (let i = 0; i < n; i += 4) {
        o[i] = R[d[i]]; o[i + 1] = G[d[i + 1]]; o[i + 2] = B[d[i + 2]]; o[i + 3] = d[i + 3];
      }
      return out;
    }
    if (name === 'sepia') {
      for (let i = 0; i < n; i += 4) {
        const r = d[i], g = d[i + 1], b = d[i + 2];
        const x = Math.min(255, r * 0.393 + g * 0.769 + b * 0.189) | 0;
        const y = Math.min(255, r * 0.349 + g * 0.686 + b * 0.168) | 0;
        const z = Math.min(255, r * 0.272 + g * 0.534 + b * 0.131) | 0;
        o[i] = (r + (x - r) * k) | 0; o[i + 1] = (g + (y - g) * k) | 0; o[i + 2] = (b + (z - b) * k) | 0; o[i + 3] = d[i + 3];
      }
      return out;
    }
    // Vivid and gray move each channel away from or onto its luminance.
    const f = name === 'vivid' ? 1.8 : 0;
    for (let i = 0; i < n; i += 4) {
      const r = d[i], g = d[i + 1], b = d[i + 2], l = ((r * 299 + g * 587 + b * 114) / 1000) | 0;
      let x = l, y = l, z = l;
      if (f) { x = (l + (r - l) * f) | 0; y = (l + (g - l) * f) | 0; z = (l + (b - l) * f) | 0; }
      x = x < 0 ? 0 : x > 255 ? 255 : x; y = y < 0 ? 0 : y > 255 ? 255 : y; z = z < 0 ? 0 : z > 255 ? 255 : z;
      o[i] = (r + (x - r) * k) | 0; o[i + 1] = (g + (y - g) * k) | 0; o[i + 2] = (b + (z - b) * k) | 0; o[i + 3] = d[i + 3];
    }
    return out;
  }

  // ── Thresholds (luminance ×1000 so everything stays an integer) ──────────────
  function luma(d) {
    const g = new Int32Array(d.length / 4);
    for (let i = 0, p = 0; p < g.length; i += 4, p++) g[p] = d[i] * 299 + d[i + 1] * 587 + d[i + 2] * 114;
    return g;
  }

  function threshold(img, fx) {
    const { w, h, d } = img, g = luma(d), out = like(img), src = words(d), o = words(out.d);
    const WHITE = 0xffffff, ALPHA = 0xff000000;
    if (fx.id === 'adaptive') {
      // Mean of the 11×11 neighborhood, kept as running column and row sums.
      const r = Math.max(1, Math.round(5 * img.s)), col = new Int32Array(w);
      for (let y = 0; y < Math.min(r, h); y++) for (let x = 0; x < w; x++) col[x] += g[y * w + x];
      for (let y = 0; y < h; y++) {
        if (y + r < h) for (let x = 0, p = (y + r) * w; x < w; x++) col[x] += g[p + x];
        if (y - r > 0) for (let x = 0, p = (y - r - 1) * w; x < w; x++) col[x] -= g[p + x];
        const rows = Math.min(h, y + r + 1) - Math.max(0, y - r);
        let sum = 0;
        for (let x = 0; x < Math.min(r, w); x++) sum += col[x];
        for (let x = 0; x < w; x++) {
          if (x + r < w) sum += col[x + r];
          if (x - r > 0) sum -= col[x - r - 1];
          const area = rows * (Math.min(w, x + r + 1) - Math.max(0, x - r));
          const p = y * w + x;
          o[p] = (src[p] & ALPHA) | (g[p] > Math.floor(sum / area) - 10000 ? WHITE : 0);
        }
      }
      return out;
    }
    let lo = 128001, hi = 255000;
    if (fx.id === 'average') {
      let sum = 0;
      for (let p = 0; p < g.length; p++) sum += g[p];
      lo = Math.floor(sum / g.length) + 1;
    } else if (fx.id === 'range') { lo = fx.lo * 1000; hi = fx.hi * 1000; }
    for (let p = 0; p < g.length; p++) o[p] = (src[p] & ALPHA) | (g[p] >= lo && g[p] <= hi ? WHITE : 0);
    return out;
  }

  // ── 3×3 convolution ──────────────────────────────────────────────────────────
  const KERNELS = {
    smooth: [[1, 1, 1, 1, 1, 1, 1, 1, 1], 9, 0],
    gaussian: [[1, 2, 1, 2, 4, 2, 1, 2, 1], 16, 0],
    sharpen: [[0, -1, 0, -1, 5, -1, 0, -1, 0], 1, 0],
    edge: [[-1, -1, -1, -1, 8, -1, -1, -1, -1], 1, 128],
    emboss: [[-2, -1, 0, -1, 1, 1, 0, 1, 2], 1, 128],
  };

  function boxBlur({ w, h, d }, r) {
    const t = new Uint8ClampedArray(d.length), o = new Uint8ClampedArray(d.length), n = 2 * r + 1, W = w * 4;
    const mean = Uint8ClampedArray.from({ length: 255 * n + 1 }, (_, i) => i * (1 / n));
    const add = Int32Array.from({ length: w }, (_, x) => Math.min(w - 1, x + r + 1) * 4), sub = Int32Array.from({ length: w }, (_, x) => Math.max(0, x - r) * 4);
    for (let y = 0; y < h; y++) {
      const row = y * W;
      let R = 0, G = 0, B = 0, A = 0;
      for (let x = -r; x <= r; x++) {
        const p = row + Math.max(0, Math.min(w - 1, x)) * 4;
        R += d[p]; G += d[p + 1]; B += d[p + 2]; A += d[p + 3];
      }
      for (let x = 0, p = row; x < w; x++, p += 4) {
        t[p] = mean[R]; t[p + 1] = mean[G]; t[p + 2] = mean[B]; t[p + 3] = mean[A];
        const i = row + add[x], j = row + sub[x];
        R += d[i] - d[j]; G += d[i + 1] - d[j + 1]; B += d[i + 2] - d[j + 2]; A += d[i + 3] - d[j + 3];
      }
    }
    const sum = new Int32Array(W), at = y => Math.max(0, Math.min(h - 1, y)) * W;
    for (let y = -r; y <= r; y++) for (let x = 0, p = at(y); x < W; x++) sum[x] += t[p + x];
    for (let y = 0; y < h; y++) {
      const p = y * W, i = at(y + r + 1), j = at(y - r);
      for (let x = 0; x < W; x++) { const v = sum[x]; o[p + x] = mean[v]; sum[x] = v + t[i + x] - t[j + x]; }
    }
    return o;
  }

  // `size` spreads the kernel so it is visible on large photos: neighbors are read `size`
  // pixels away from a copy averaged over the same distance. size 1 is the textbook 3×3.
  function convolve(img, fx) {
    const { w, h, d } = img, out = like(img), o = out.d;
    // Custom kernels are divided by their positive weights, except a lone center weight, which multiplies.
    const custom = () => fx.k.every((v, i) => i === 4 || !v) ? 1 : fx.k.reduce((s, v) => s + Math.max(0, v), 0) || 1;
    const [k, div, off] = KERNELS[fx.id] || [fx.k, custom(), 0];
    const size = Math.max(1, Math.round((fx.size || 1) * img.s));
    const src = size > 1 ? boxBlur(img, size >> 1) : d;
    const keep = size > 1 && fx.id === 'sharpen' ? 1 : 0; // put back the detail the averaging removed
    const left = Int32Array.from({ length: w }, (_, x) => Math.max(0, x - size) * 4), right = Int32Array.from({ length: w }, (_, x) => Math.min(w - 1, x + size) * 4);
    // Whole-number kernels have few possible sums, so the division is looked up. Sharpen can go 255 further either way.
    const whole = !!KERNELS[fx.id], low = 255 * k.reduce((s, v) => s + Math.min(0, v), 0) - 255, high = 255 * k.reduce((s, v) => s + Math.max(0, v), 0) + 255;
    const final = Uint8ClampedArray.from({ length: whole ? high - low + 1 : 0 }, (_, n) => ((n + low) / div + off) | 0);
    // Each row is first added up downwards, once per kernel column, then across. Equal columns are shared.
    const W = w * 4, sums = [0, 1, 2].map(() => new (whole ? Int32Array : Float64Array)(W)), col = n => [k[n], k[n + 3], k[n + 6]];
    const twin = [0, 1, 2].map(n => [0, 1, 2].find(m => String(col(m)) === String(col(n))));
    for (let y = 0; y < h; y++) {
      const m = y * W, u = Math.max(0, y - size) * W, v = Math.min(h - 1, y + size) * W;
      for (let n = 0; n < 3; n++) if (twin[n] === n) down(sums[n], src, u, m, v, ...col(n));
      const [A, B, C] = twin.map(n => sums[n]);
      if (whole) across(o, d, src, m, w, left, right, A, B, C, final, low, keep);
      else for (let x = 0; x < W; x++) if (x % 4 < 3) o[m + x] = ((A[left[x >> 2] + x % 4] + B[x] + C[right[x >> 2] + x % 4]) / div) | 0; else o[m + x] = d[m + x];
    }
    return out;
  }
  function down(sum, src, u, m, v, a, b, c) {
    for (let x = 0; x < sum.length; x++) sum[x] = a * src[u + x] + b * src[m + x] + c * src[v + x];
  }
  function across(o, d, src, m, w, left, right, A, B, C, final, low, keep) {
    for (let x = 0, X = 0, p = m; x < w; x++, X += 4, p += 4) {
      const L = left[x], R = right[x];
      let r = A[L] + B[X] + C[R], g = A[L + 1] + B[X + 1] + C[R + 1], b = A[L + 2] + B[X + 2] + C[R + 2];
      if (keep) { r += d[p] - src[p]; g += d[p + 1] - src[p + 1]; b += d[p + 2] - src[p + 2]; }
      o[p] = final[r - low]; o[p + 1] = final[g - low]; o[p + 2] = final[b - low]; o[p + 3] = d[p + 3];
    }
  }

  function effect(img, fx) {
    if (!fx) return img;
    if (['binary', 'average', 'adaptive', 'range'].includes(fx.id)) return threshold(img, fx);
    if (KERNELS[fx.id] || fx.id === 'custom') return convolve(img, fx);
    return look(img, fx.id, fx.strength ?? 100);
  }

  // ── Light and color sliders, each -100…100 ───────────────────────────────────
  function adjust(img, a) {
    if (!Object.values(a).some(Boolean)) return img;
    const contrast = (a.contrast + 100) / 100, exposure = 2 ** (a.exposure / 100), sat = (a.saturation + 100) / 100;
    const lut = Uint8Array.from({ length: 256 }, (_, i) => {
      let v = ((i + a.brightness * 2.55 - 128) * contrast + 128) * exposure;
      v += a.highlights * 0.6 * (v / 255);
      return Math.max(0, Math.min(255, v));
    });
    const { d } = img, out = like(img), o = out.d, n = d.length;
    if (sat === 1) {
      for (let i = 0; i < n; i += 4) { o[i] = lut[d[i]]; o[i + 1] = lut[d[i + 1]]; o[i + 2] = lut[d[i + 2]]; o[i + 3] = d[i + 3]; }
      return out;
    }
    for (let i = 0; i < n; i += 4) {
      const r = lut[d[i]], g = lut[d[i + 1]], b = lut[d[i + 2]], l = ((r * 299 + g * 587 + b * 114) / 1000) | 0;
      o[i] = (l + (r - l) * sat) | 0; o[i + 1] = (l + (g - l) * sat) | 0; o[i + 2] = (l + (b - l) * sat) | 0; o[i + 3] = d[i + 3];
    }
    return out;
  }

  // ── Background removal ───────────────────────────────────────────────────────
  function hsv(r, g, b) {
    const mx = Math.max(r, g, b), dl = mx - Math.min(r, g, b);
    let h = 0;
    if (dl) h = mx === r ? ((g - b) / dl + 6) % 6 : mx === g ? (b - r) / dl + 2 : (r - g) / dl + 4;
    return [h * 60, mx ? dl / mx : 0, mx / 255];
  }

  // Masks have a one-pixel border around them, so looking at neighbors never needs a bounds check.
  // Flips 4-connected regions of `value` that are smaller than `min` pixels. The border holds neither value.
  function dropSmall(mask, W, value, min) {
    const seen = new Uint8Array(mask.length), q = new Int32Array(mask.length);
    for (let s = 0; s < mask.length; s++) {
      if (seen[s] || mask[s] !== value) continue;
      let head = 0, tail = 1;
      q[0] = s; seen[s] = 1;
      while (head < tail) {
        const p = q[head++], a = p - W, b = p + W, l = p - 1, r = p + 1;
        if (!seen[a] && mask[a] === value) { seen[a] = 1; q[tail++] = a; }
        if (!seen[b] && mask[b] === value) { seen[b] = 1; q[tail++] = b; }
        if (!seen[l] && mask[l] === value) { seen[l] = 1; q[tail++] = l; }
        if (!seen[r] && mask[r] === value) { seen[r] = 1; q[tail++] = r; }
      }
      if (tail < min) for (let i = 0; i < tail; i++) mask[q[i]] = 1 - value;
    }
  }
  // The eight neighbors of a pixel in a mask that is W wide.
  const around = W => [-W - 1, -W, -W + 1, -1, 1, W - 1, W, W + 1];

  // Returns alpha 0–255 per pixel. `tol` widens (+) or narrows (−) what counts as background.
  function backgroundMask({ w, h, d }, tol) {
    const n = w * h;
    // 1. Background color: middle half of the border values, then the densest cluster.
    const ch = [[], [], []], edge = p => { for (let c = 0; c < 3; c++) ch[c].push(d[p * 4 + c]); };
    for (let x = 0; x < w; x++) { edge(x); edge((h - 1) * w + x); }
    for (let y = 1; y < h - 1; y++) { edge(y * w); edge(y * w + w - 1); }
    const mid = ch.map(v => { v.sort((a, b) => a - b); const l = v.length; return v.slice(l >> 2, Math.floor(3 * l / 4) + 1); });
    const step = Math.max(1, Math.floor(mid[0].length / 80));
    const pts = mid.map(v => v.filter((_, i) => i % step === 0));
    let best = pts[0].length >> 1, top = -1;
    for (let i = 0; i < pts[0].length; i++) {
      let score = 0;
      for (let j = 0; j < pts[0].length; j++) if (pts.every(v => Math.abs(v[i] - v[j]) <= 30)) score++;
      if (score > top) { top = score; best = i; }
    }
    const [br, bg, bb] = pts.map(v => v[best]), [bh, bs, bv] = hsv(br, bg, bb);
    const spread = Math.floor(mid.reduce((s, v) => s + v[v.length - 1] - v[0], 0) / 3);
    const near = Math.max(1, Math.max(28, Math.min(55, 22 + Math.floor(spread / 3))) + tol);
    const strict = Math.max(1, Math.max(14, Math.min(35, 8 + Math.floor(spread / 4))) + tol);
    const hueWin = Math.max(15, Math.min(32, 11 + Math.floor(spread / 6)));
    const hueGap = a => { const x = Math.abs(a - bh) % 360; return x > 180 ? 360 - x : x; };

    // 2. Class per pixel: 2 = background anywhere, 1 = background if connected to the border.
    const W = w + 2, at = (x, y) => (y + 1) * W + x + 1, cls = new Uint8Array(W * (h + 2));
    for (let y = 0, i = 0; y < h; y++) for (let x = 0, p = at(0, y); x < w; x++, p++, i += 4) {
      const r = d[i], g = d[i + 1], b = d[i + 2];
      const dist = Math.max(Math.abs(r - br), Math.abs(g - bg), Math.abs(b - bb));
      if (dist > near) continue;
      const mx = Math.max(r, g, b);
      if (mx && (mx - Math.min(r, g, b)) / mx >= 0.12 && hueGap(hsv(r, g, b)[0]) > hueWin) continue;
      cls[p] = dist <= strict ? 2 : 1;
    }
    const back = new Uint8Array(cls.length), q = new Int32Array(cls.length), near8 = around(W);
    let tail = 0;
    const seed = p => { if (cls[p] && !back[p]) { back[p] = 1; q[tail++] = p; } };
    for (let x = 0; x < w; x++) { seed(at(x, 0)); seed(at(x, h - 1)); }
    for (let y = 0; y < h; y++) { seed(at(0, y)); seed(at(w - 1, y)); }
    for (let head = 0; head < tail; head++) for (let k = 0; k < 8; k++) seed(q[head] + near8[k]);
    for (let p = 0; p < cls.length; p++) if (cls[p] === 2) back[p] = 1;
    back.fill(2, 0, W); back.fill(2, W * (h + 1));
    for (let y = 0; y < h; y++) back[at(-1, y)] = back[at(w, y)] = 2;

    // 3. Drop specks on both sides, then trim one pixel off the foreground edge.
    // 4. Distance to background gives a feathered edge.
    dropSmall(back, W, 1, Math.max(4, Math.floor(n / 2000)));
    dropSmall(back, W, 0, Math.max(2, Math.floor(n / 3000)));
    const dist = new Uint16Array(n).fill(9999);
    for (let y = 0, p = 0; y < h; y++) for (let x = 0, b = at(0, y); x < w; x++, p++, b++) {
      const inner = x && y && x < w - 1 && y < h - 1;
      if (back[b] || (inner && (back[b - 1] || back[b + 1] || back[b - W] || back[b + W]))) dist[p] = 0;
      else dist[p] = Math.min(9999, y ? dist[p - w] + 1 : 9999, x ? dist[p - 1] + 1 : 9999);
    }
    for (let y = h - 1, p = n - 1; y >= 0; y--) for (let x = w - 1; x >= 0; x--, p--) if (dist[p])
      dist[p] = Math.min(dist[p], y < h - 1 ? dist[p + w] + 1 : 9999, x < w - 1 ? dist[p + 1] + 1 : 9999);
    const feather = Math.max(3, Math.min(8, Math.floor(w / 120)));
    const conf = Float32Array.from({ length: feather + 1 }, (_, i) => { const t = i / feather; return t * t * (3 - 2 * t); });
    const confAt = p => conf[Math.min(dist[p], feather)];

    // 5. Snap the edge band to color boundaries and fade background-tinted fringe.
    const alpha = new Uint8ClampedArray(n);
    for (let p = 0; p < n; p++) {
      if (!dist[p]) continue;
      if (dist[p] > feather + 1) { alpha[p] = 255; continue; }
      let c = confAt(p);
      const x = p % w, y = (p - x) / w, i = p * 4;
      if (x && y && x < w - 1 && y < h - 1) {
        let ws = 0, cs = 0;
        for (let dy = -w; dy <= w; dy += w) for (let dx = -1; dx <= 1; dx++) {
          const m = p + dy + dx, k = m * 4;
          const dr = d[k] - d[i], dg = d[k + 1] - d[i + 1], db = d[k + 2] - d[i + 2];
          const wt = 1 / (1 + (dr * dr + dg * dg + db * db) / 900);
          ws += wt; cs += wt * confAt(m);
        }
        c = cs / ws;
      }
      if (c > 0 && c < 1) {
        const [ph, ps, pv] = hsv(d[i], d[i + 1], d[i + 2]), gap = hueGap(ph);
        if (gap <= hueWin + 10 && ps >= 0.12 && ps * pv - bs * bv <= 0.25) c *= 1 - (1 - gap / (hueWin + 10)) * 0.65;
        alpha[p] = (c ** 0.8 * 255) | 0;
      } else alpha[p] = c * 255;
    }
    return alpha;
  }

  // shortcut: the mask is found at MASK_EDGE px and scaled up, raise it if fine hair needs more detail
  const MASK_EDGE = 1600;
  function cutout(img, cut) {
    if (!cut) return img;
    const { w, h, d } = img, small = shrink(img, MASK_EDGE), m = backgroundMask(small, cut.tol);
    const out = like(img), o = out.d, sx = small.w / w, sy = small.h / h;
    const fill = cut.fill === 'white' ? 255 : 0, solid = cut.fill !== 'none';
    const from = words(d), to = words(o);
    const X0 = new Int32Array(w), X1 = new Int32Array(w), TX = new Float64Array(w);
    for (let x = 0; x < w; x++) {
      const fx = Math.max(0, Math.min(small.w - 1, (x + 0.5) * sx - 0.5));
      X0[x] = fx; X1[x] = Math.min(small.w - 1, X0[x] + 1); TX[x] = fx - X0[x];
    }
    for (let y = 0; y < h; y++) {
      const fy = Math.max(0, Math.min(small.h - 1, (y + 0.5) * sy - 0.5)), y0 = fy | 0, ty = fy - y0;
      const r0 = y0 * small.w, r1 = Math.min(small.h - 1, y0 + 1) * small.w;
      for (let x = 0, p = y * w; x < w; x++, p++) {
        const tx = TX[x], a0 = m[r0 + X0[x]], a1 = m[r0 + X1[x]], a2 = m[r1 + X0[x]], a3 = m[r1 + X1[x]], i = p * 4;
        // Most pixels are fully kept or fully removed, so only edges need blending.
        const sum = a0 + a1 + a2 + a3;
        if (sum === 1020 && d[i + 3] === 255) { to[p] = from[p]; continue; }
        if (!sum && !solid) continue;
        const a = (a0 * (1 - tx) + a1 * tx) * (1 - ty) + (a2 * (1 - tx) + a3 * tx) * ty, f = (a / 255) * (d[i + 3] / 255);
        if (solid) {
          for (let c = 0; c < 3; c++) o[i + c] = (d[i + c] * f + fill * (1 - f)) | 0;
          o[i + 3] = 255;
        } else if (f > 0) { o[i] = d[i]; o[i + 1] = d[i + 1]; o[i + 2] = d[i + 2]; o[i + 3] = f * 255; }
      }
    }
    return out;
  }

  // Area-average downscale, so it needs no canvas and can run in tests.
  function shrink(img, edge) {
    const f = edge / Math.max(img.w, img.h);
    if (f >= 1) return img;
    const w = Math.max(1, Math.round(img.w * f)), h = Math.max(1, Math.round(img.h * f));
    const o = new Uint8ClampedArray(w * h * 4), row = new Float64Array(w * 5);
    const edges = Int32Array.from({ length: w + 1 }, (_, x) => Math.floor(x * img.w / w)), { d } = img;
    for (let y = 0; y < h; y++) {
      row.fill(0);
      const y0 = Math.floor(y * img.h / h), y1 = Math.max(y0 + 1, Math.floor((y + 1) * img.h / h));
      for (let v = y0; v < y1; v++) for (let x = 0; x < w; x++) {
        const x0 = edges[x], x1 = Math.max(x0 + 1, edges[x + 1]), t = x * 5;
        let r = 0, g = 0, b = 0, A = 0;
        for (let u = x0, p = (v * img.w + x0) * 4; u < x1; u++, p += 4) {
          const a = d[p + 3];
          r += d[p] * a; g += d[p + 1] * a; b += d[p + 2] * a; A += a;
        }
        row[t] += r; row[t + 1] += g; row[t + 2] += b; row[t + 3] += A; row[t + 4] += x1 - x0;
      }
      for (let x = 0; x < w; x++) {
        const t = x * 5, i = (y * w + x) * 4, a = row[t + 3] || 1;
        o[i] = row[t] / a; o[i + 1] = row[t + 1] / a; o[i + 2] = row[t + 2] / a; o[i + 3] = row[t + 3] / row[t + 4];
      }
    }
    return { w, h, d: o, s: img.s * w / img.w };
  }

  // ── Average luminance of four corner patches ─────────────────────────────────
  function cornerLuma(g, w, x1, y1, x2, y2, size) {
    let s = 0;
    for (let y = 0; y < size; y++) for (let x = 0; x < size; x++)
      s += g[(y1 + y) * w + x1 + x] + g[(y1 + y) * w + x2 - 1 - x] + g[(y2 - 1 - y) * w + x1 + x] + g[(y2 - 1 - y) * w + x2 - 1 - x];
    return Math.floor(s / (4 * size * size));
  }
  function gray(d) {
    const g = new Uint8Array(d.length / 4);
    for (let i = 0, p = 0; p < g.length; i += 4, p++) g[p] = ((d[i] * 299 + d[i + 1] * 587 + d[i + 2] * 114) / 1000) | 0;
    return g;
  }

  // ── Paint each object inside a region its own color, on white ────────────────
  function paintObjects(img, rect) {
    const { w, h, d } = img, out = like(img, d.slice()), o = out.d, g = gray(d);
    const x1 = Math.max(0, (rect.x * w) | 0), y1 = Math.max(0, (rect.y * h) | 0);
    const x2 = Math.min(w, ((rect.x + rect.w) * w) | 0), y2 = Math.min(h, ((rect.y + rect.h) * h) | 0);
    if (x2 <= x1 || y2 <= y1) return { img, count: 0 };
    const bg = cornerLuma(g, w, x1, y1, x2, y2, Math.max(1, Math.floor(Math.min(x2 - x1, y2 - y1) / 10)));
    const rw = x2 - x1, rh = y2 - y1, W = rw + 2, todo = new Uint8Array(W * (rh + 2)), q = new Int32Array(rw * rh), near8 = around(W), to = words(o);
    for (let y = 0; y < rh; y++) for (let x = 0, p = (y1 + y) * w + x1, t = (y + 1) * W + 1; x < rw; x++, p++, t++) {
      if (Math.abs(g[p] - bg) > 30) todo[t] = 1;
      to[p] = 0xffffffff;
    }
    const minArea = Math.max(1, 30 * img.s * img.s);
    let id = 0, count = 0;
    for (let s = 0; s < todo.length; s++) {
      if (!todo[s]) continue;
      let tail = 1;
      q[0] = s; todo[s] = 0; id++;
      for (let head = 0; head < tail; head++) for (let k = 0; k < 8; k++) {
        const m = q[head] + near8[k];
        if (todo[m]) { todo[m] = 0; q[tail++] = m; }
      }
      if (tail < minArea) continue;
      count++;
      let sd = id;
      const [r, gr, b] = [0, 0, 0].map(() => 60 + (sd = (Math.imul(sd, 1103515245) + 12345) & 0x7fffffff) % 196), color = 0xff000000 | b << 16 | gr << 8 | r;
      for (let i = 0; i < tail; i++) { const y = (q[i] / W) | 0; to[(y1 + y - 1) * w + x1 + q[i] - y * W - 1] = color; }
    }
    return { img: out, count };
  }

  // ── Object detection: union-find labels → boxes → merge overlapping pieces ───
  function detect({ w, h, d }) {
    const n = w * h, g = gray(d), bg = cornerLuma(g, w, 0, 0, w, h, Math.max(1, Math.floor(Math.min(w, h) / 20)));
    const lab = new Int32Array(n), up = new Int32Array((n >> 1) + 2);
    const find = x => { while (up[x] !== x) { up[x] = up[up[x]]; x = up[x]; } return x; };
    let next = 0;
    for (let y = 0, p = 0; y < h; y++) for (let x = 0; x < w; x++, p++) {
      if (Math.abs(g[p] - bg) <= 35) continue;
      const l = x ? lab[p - 1] : 0, t = y ? lab[p - w] : 0;
      if (l) {
        lab[p] = l;
        if (t && t !== l) { const a = find(l), b = find(t); if (a !== b) up[b] = a; }
      } else if (t) lab[p] = t;
      else { up[++next] = next; lab[p] = next; }
    }
    const slot = new Int32Array(next + 1), all = [];
    for (let y = 0, p = 0; y < h; y++) for (let x = 0; x < w; x++, p++) {
      if (!lab[p]) continue;
      const r = find(lab[p]);
      if (!slot[r]) slot[r] = all.push([x, y, x, y, 0, 0, 0]);
      const b = all[slot[r] - 1];
      if (x < b[0]) b[0] = x;
      if (x > b[2]) b[2] = x;
      b[3] = y; b[4]++; b[5] += x; b[6] += y;
    }
    const min = Math.max(50, Math.floor(n * 0.002));
    let boxes = all.filter(b => b[4] >= min).map(b => [b[0], b[1], b[2], b[3], b[4], Math.floor(b[5] / b[4]), Math.floor(b[6] / b[4])]);
    const size = b => Math.max(1, (b[2] - b[0]) * (b[3] - b[1]));
    const shared = (a, b) => {
      const x = Math.min(a[2], b[2]) - Math.max(a[0], b[0]), y = Math.min(a[3], b[3]) - Math.max(a[1], b[1]);
      return x > 0 && y > 0 ? x * y : 0;
    };
    for (let changed = true; changed;) {
      changed = false;
      const used = [], merged = [];
      for (let i = 0; i < boxes.length; i++) {
        if (used[i]) continue;
        let a = boxes[i];
        for (let j = i + 1; j < boxes.length; j++) {
          const b = boxes[j];
          if (used[j] || shared(boxes[i], b) / Math.min(size(boxes[i]), size(b)) < 0.3) continue;
          const t = a[4] + b[4];
          a = [Math.min(a[0], b[0]), Math.min(a[1], b[1]), Math.max(a[2], b[2]), Math.max(a[3], b[3]), t,
            Math.floor((a[5] * a[4] + b[5] * b[4]) / t), Math.floor((a[6] * a[4] + b[6] * b[4]) / t)];
          used[j] = changed = true;
        }
        merged.push(boxes[i] = a);
      }
      boxes = merged;
    }
    return boxes.map(([x1, y1, x2, y2, area, cx, cy]) => ({ x: x1, y: y1, w: x2 - x1, h: y2 - y1, area, cx, cy }));
  }

  // ── Histogram and bright-pixel projections. Nearly transparent pixels are skipped ──
  function stats({ w, h, d }) {
    const rgb = [new Uint32Array(256), new Uint32Array(256), new Uint32Array(256)], [R, G, B] = rgb;
    const bins = 120, rows = new Float32Array(bins), cols = new Float32Array(bins);
    const colOf = Uint8Array.from({ length: w }, (_, x) => x * bins / w);
    for (let y = 0, i = 0; y < h; y++) {
      let bright = 0;
      for (let x = 0; x < w; x++, i += 4) {
        if (d[i + 3] < 16) continue;
        const r = d[i], g = d[i + 1], b = d[i + 2];
        R[r]++; G[g]++; B[b]++;
        if (r * 299 + g * 587 + b * 114 > 128000) { bright++; cols[colOf[x]]++; }
      }
      rows[(y * bins / h) | 0] += bright;
    }
    return { rgb, rows, cols };
  }

  // Geometry uses fractions of the image, so the same step works on the preview and the full photo.
  const cropAt = (w, h, op) => [Math.min(w - 1, Math.round(op.x * w)), Math.min(h - 1, Math.round(op.y * h))];
  function sizeAfter([w, h], op) {
    if (op.t === 'crop') {
      const [x, y] = cropAt(w, h, op);
      return [Math.max(1, Math.min(w - x, Math.round(op.w * w))), Math.max(1, Math.min(h - y, Math.round(op.h * h)))];
    }
    if (op.t !== 'turn' && op.t !== 'rotate') return [w, h];
    const a = op.deg * Math.PI / 180, cos = Math.abs(Math.cos(a)), sin = Math.abs(Math.sin(a));
    return [Math.round(w * cos + h * sin), Math.round(w * sin + h * cos)];
  }
  // Crop, quarter turns and flips only move pixels: start at one, then step along the new rows and columns.
  function rearrange(img, op) {
    const { w, h } = img, [W, H] = sizeAfter([w, h], op), out = { w: W, h: H, s: img.s, d: new Uint8ClampedArray(W * H * 4) };
    const from = words(img.d), to = words(out.d), [x, y] = op.t === 'crop' ? cropAt(w, h, op) : [0, 0], last = (h - 1) * w;
    const [start, right, down] = op.t === 'crop' ? [y * w + x, 1, w] : op.t === 'flip' ? (op.v ? [last, 1, -w] : [w - 1, -1, w]) : op.deg > 0 ? [last, -w, 1] : [w - 1, w, -1];
    const T = 64; // small tiles keep turning quick, because it reads down the columns
    for (let ty = 0; ty < H; ty += T) for (let tx = 0; tx < W; tx += T)
      for (let v = ty, v1 = Math.min(H, ty + T); v < v1; v++)
        for (let u = tx, u1 = Math.min(W, tx + T), p = v * W + tx, f = start + v * down + tx * right; u < u1; u++, p++, f += right) to[p] = from[f];
    return out;
  }
  // Move a layer along with the photo below it. `from` and `to` are photo sizes before and after.
  function spin(l, deg, from, to) {
    const a = deg * Math.PI / 180, dx = l.x - from[0] / 2, dy = l.y - from[1] / 2;
    return { ...l, x: to[0] / 2 + dx * Math.cos(a) - dy * Math.sin(a), y: to[1] / 2 + dx * Math.sin(a) + dy * Math.cos(a), rot: l.rot + deg };
  }
  function follow(l, op, from) {
    const [w, h] = from;
    if (op.t === 'crop') { const [x, y] = cropAt(w, h, op); return { ...l, x: l.x - x, y: l.y - y }; }
    if (op.t === 'shift') return { ...l, x: l.x + Math.round(op.x * w), y: l.y + Math.round(op.y * h) };
    if (op.t === 'turn' || op.t === 'rotate') return spin(l, op.deg, from, sizeAfter(from, op));
    if (op.t !== 'flip') return l;
    // Drawings are mirrored so they still match the photo. Words and pictures only change place, so they stay readable.
    const strokes = l.strokes?.map(s => ({ ...s, pts: s.pts.map((v, i) => i % 2 === +op.v ? -v : v) }));
    return { ...l, x: op.v ? l.x : w - l.x, y: op.v ? h - l.y : l.y, rot: -l.rot, ...(strokes && { strokes }) };
  }

  if (!self) return { effect, adjust, cutout, shrink, paintObjects, detect, stats, rearrange, sizeAfter, spin, follow };

  // ═══ Worker ══════════════════════════════════════════════════════════════════
  // The page starts two of these: one holds a small copy for live previews, the other the full photo.
  let src, cache = {};

  const canvasOf = img => {
    const c = new OffscreenCanvas(img.w, img.h);
    c.getContext('2d', { willReadFrequently: true }).putImageData(new ImageData(img.d, img.w, img.h), 0, 0);
    return c;
  };
  const redraw = (img, w, h, paint) => {
    const c = new OffscreenCanvas(w, h), x = c.getContext('2d', { willReadFrequently: true });
    x.imageSmoothingQuality = 'high';
    paint(x, canvasOf(img));
    return { w, h, s: img.s, d: x.getImageData(0, 0, w, h).data };
  };
  const bitmap = img => canvasOf(img).transferToImageBitmap();

  function geometry(img, op) {
    if (op.t === 'crop' || op.t === 'flip' || op.t === 'turn') return rearrange(img, op);
    const { w, h } = img, [W, H] = sizeAfter([w, h], op);
    if (op.t === 'shift') return redraw(img, w, h, (c, i) => c.drawImage(i, Math.round(op.x * w), Math.round(op.y * h)));
    if (op.t === 'rotate') return redraw(img, W, H, (c, i) => {
      c.translate(W / 2, H / 2); c.rotate(op.deg * Math.PI / 180); c.drawImage(i, -w / 2, -h / 2);
    });
    return paintObjects(img, op).img;
  }

  // Each stage is remembered, so moving a slider only redoes the slider's own stage.
  function stages(state) {
    const c = cache.base ? cache : (cache = { ops: [], base: src });
    const same = (a, b) => JSON.stringify(a) === JSON.stringify(b);
    if (!same(state.ops, c.ops)) {
      const more = c.ops.every((o, i) => same(o, state.ops[i]));
      let img = more ? c.base : src;
      for (const op of state.ops.slice(more ? c.ops.length : 0)) img = geometry(img, op);
      Object.assign(c, { ops: state.ops, base: img, cutKey: '', fxKey: '' });
    }
    const cutKey = JSON.stringify(state.cut), fxKey = JSON.stringify(state.fx), adjKey = JSON.stringify(state.adj);
    if (c.cutKey !== cutKey) { c.cut = cutout(c.base, state.cut); c.cutKey = cutKey; c.fxKey = ''; }
    if (c.fxKey !== fxKey) { c.fx = effect(c.cut, state.fx); c.fxKey = fxKey; c.adjKey = ''; }
    if (c.adjKey !== adjKey) { c.out = adjust(c.fx, state.adj); c.adjKey = adjKey; }
    return c;
  }
  const picture = img => { const image = bitmap(img); return [{ image }, [image]]; };

  const jobs = {
    load({ image, s }) {
      const c = new OffscreenCanvas(image.width, image.height), x = c.getContext('2d', { willReadFrequently: true });
      x.drawImage(image, 0, 0);
      image.close();
      src = { w: c.width, h: c.height, s, d: x.getImageData(0, 0, c.width, c.height).data };
      cache = {};
      return [];
    },
    render({ state }) { return picture(stages(state).out); },
    before({ state }) { return picture(stages(state).base); },
    stats({ state }) { return [stats(stages(state).out)]; },
    thumbs({ state, list }) {
      const small = { ...shrink(stages(state).cut, 160), s: 1 };
      const images = list.map(fx => bitmap(effect(small, fx)));
      return [{ images }, images];
    },
    detect({ state }) { return [{ boxes: detect(stages(state).out) }]; },
    count({ state, rect }) { return [{ count: paintObjects(stages(state).base, rect).count }]; },
  };

  self.onmessage = ({ data }) => {
    try {
      const [out, move = []] = jobs[data.job](data);
      self.postMessage({ id: data.id, out }, move);
    } catch (e) {
      cache = {};
      self.postMessage({ id: data.id, error: e.message || String(e) });
    }
  };
}
if (typeof module !== 'undefined') module.exports = engine(null);
