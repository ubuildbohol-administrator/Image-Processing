'use strict';
const $ = id => document.getElementById(id), $$ = s => document.querySelectorAll(s);
const clamp = (v, a, b) => Math.max(a, Math.min(b, v));
const SVG_TAGS = ['path', 'rect', 'text'];
function el(tag, attrs = {}, ...kids) {
  const n = SVG_TAGS.includes(tag) ? document.createElementNS('http://www.w3.org/2000/svg', tag) : document.createElement(tag);
  for (const k in attrs) n.setAttribute(k, attrs[k]);
  n.append(...kids);
  return n;
}

const ICONS = {
  open: 'M3 7V5h6l2 2h10v12H3zM12 16v-6M9 13l3-3 3 3', save: 'M12 4v11M7.5 10.5 12 15l4.5-4.5M4 19h16', undo: 'M9 14 4 9l5-5M4 9h10a6 6 0 0 1 0 12h-3', redo: 'm15 14 5-5-5-5M20 9H10a6 6 0 0 0 0 12h3',
  reset: 'M4 4v6h6M4.5 10a8 8 0 1 1-.5 5', compare: 'M12 3v18M3 5h6v14H3zM15 5h6v14h-6', adjust: 'M4 7h9M17 7h3M4 17h3M11 17h9M15 5v4M9 15v4',
  filters: 'M9 9m-6 0a6 6 0 1 0 12 0 6 6 0 1 0-12 0M15 15m-6 0a6 6 0 1 0 12 0 6 6 0 1 0-12 0', crop: 'M6 2v16h16M2 6h16v16',
  cutout: 'M6 6m-3 0a3 3 0 1 0 6 0 3 3 0 1 0-6 0M6 18m-3 0a3 3 0 1 0 6 0 3 3 0 1 0-6 0M8.5 8 20 19M8.5 16 20 5', details: 'M12 12m-9 0a9 9 0 1 0 18 0 9 9 0 1 0-18 0M12 11v5M12 7.6v.1',
  text: 'M5 7V4h14v3M12 4v16M9 20h6', draw: 'm4 20 1-5L16 4l4 4L9 19zM14 6l4 4', layers: 'm12 3 9 5-9 5-9-5zM3 12.5l9 5 9-5M3 17l9 5 9-5', picture: 'M3 5h18v14H3zM3 16l5-5 4 4 3-3 6 6M15.500 9v.1',
  eye: 'M2 12s4-7 10-7 10 7 10 7-4 7-10 7S2 12 2 12M12 12m-3 0a3 3 0 1 0 6 0 3 3 0 1 0-6 0', hidden: 'M4 4l16 16M9.500 5.300A10 10 0 0 1 22 12a17 17 0 0 1-3 3.700M6 7.500A17 17 0 0 0 2 12s4 7 10 7a10 10 0 0 0 4-.8',
  objects: 'M3 8V3h5M16 3h5v5M21 16v5h-5M8 21H3v-5M9 9h6v6H9z',
  help: 'M12 12m-9 0a9 9 0 1 0 18 0 9 9 0 1 0-18 0M9.500 9.500a2.500 2.500 0 1 1 3.500 2.300c-.7.3-1 .8-1 1.700M12 17v.1',
};
for (const s of $$('[data-i]')) { s.setAttribute('viewBox', '0 0 24 24'); s.append(el('path', { d: ICONS[s.dataset.i] })); }

// ── Engine workers: live previews and full quality run on separate threads, so sliders never wait ──
const waiting = new Map();
let nextId = 0, busyTimer;
function startWorker(url) {
  const worker = new Worker(url);
  const finish = (id, use) => {
    const w = waiting.get(id);
    waiting.delete(id); use(w);
    if (!waiting.size) { clearTimeout(busyTimer); $('busy').hidden = true; }
  };
  worker.onmessage = ({ data }) => finish(data.id, w => { if (data.error) w.fail(new Error(data.error)); else w.ok(data.out); });
  worker.onerror = e => { for (const [id, w] of waiting) if (w.worker === worker) finish(id, () => w.fail(new Error(e.message))); };
  return worker;
}
const engineUrl = URL.createObjectURL(new Blob([`(${engine})(self)`], { type: 'text/javascript' }));
const quick = startWorker(engineUrl), full = startWorker(engineUrl);
function call(worker, job, data, move) {
  return new Promise((ok, fail) => {
    waiting.set(++nextId, { ok, fail, worker });
    if (data.state) data = { ...data, state: { ...data.state, layers: null } }; // the workers only know the photo
    worker.postMessage({ ...data, job, id: nextId }, move || []);
    if (waiting.size === 1) busyTimer = setTimeout(() => { $('busy').hidden = false; }, 200);
  });
}

let toastTimer;
function toast(text) {
  $('toast').textContent = text; $('toast').hidden = false;
  clearTimeout(toastTimer); toastTimer = setTimeout(() => { $('toast').hidden = true; }, 4500);
}

// ── Edit state. The photo is never changed: history is just a list of these small objects ──
const NO_ADJ = { brightness: 0, contrast: 0, exposure: 0, saturation: 0, highlights: 0 };
const FRESH = { ops: [], cut: null, fx: null, adj: NO_ADJ, layers: [] };
let S = FRESH, past = [FRESH], at = 0, exported = FRESH, photo = { name: '', sample: true, size: [0, 1] };
let W = 0, H = 1; // full-size width and height of the edited photo
let boxes = [], chosen = -1; // detected objects
const same = (a, b) => JSON.stringify(a) === JSON.stringify(b);
// Layers are never edited in place, so comparing the list itself is enough, and quick with long drawings.
const samePhoto = (a, b) => ['ops', 'cut', 'fx', 'adj'].every(k => a[k] === b[k]);
const sameState = (a, b) => (a.layers === b.layers || !(a.layers.length || b.layers.length)) && ['ops', 'cut', 'fx', 'adj'].every(k => same(a[k], b[k]));

function update(patch, live = false) {
  if (patch.ops) resetRect();
  S = { ...S, ...patch };
  if (!live && !sameState(S, past[at])) { past = [...past.slice(0, at + 1), S]; at++; }
  changed(live);
}
function jump(i) {
  if (i < 0 || i >= past.length) return;
  at = i; S = past[i]; resetRect(); changed(false);
}
let drawn = null; // the state whose photo was last sent for rendering
function changed(live) {
  if (drawn && samePhoto(S, drawn)) { sync(); drawLayers(); overlay(); return; }
  clearBoxes();
  drawn = S;
  sync(); draw(live);
}

// ── Rendering: a quick preview first, then full quality once things are still ──
const PREVIEW_EDGE = 1000;
let want = null, drawing = false, moving = false, refining = false, fullTimer;
function draw(live) { clearTimeout(fullTimer); moving = live; want = S; pump(); }
async function pump() {
  if (drawing || !want) return;
  const state = want;
  want = null; drawing = true;
  try {
    show(await call(quick, 'render', { state }), state);
    if (!want && !moving) { thumbs(); if (tool === 'objects') findObjects(); fullTimer = setTimeout(refine, 120); }
  } catch (e) { toast(`That edit didn't work: ${e.message}`); }
  drawing = false;
  pump();
}
async function refine() {
  if (refining || Math.max(...photo.size) <= PREVIEW_EDGE) return;
  refining = true;
  const state = S;
  try {
    const f = await call(full, 'render', { state });
    if (samePhoto(state, S)) show(f, state);
  } catch (e) { toast(`Full quality didn't load: ${e.message}`); }
  refining = false;
  if (!samePhoto(state, S) && !moving) refine();
}
function paintTo(canvas, bmp) {
  canvas.width = bmp.width; canvas.height = bmp.height;
  canvas.getContext('bitmaprenderer').transferFromImageBitmap(bmp);
}
function show(f, state) {
  paintTo($('view'), f.image);
  const [w, h] = photoSize(state.ops), reshaped = w !== W || h !== H;
  W = w; H = h;
  if (reshaped) fit(); else layout();
  syncRect(); showBefore(); drawCharts();
}
let before = null; // the crop and turn steps the "before" picture was made with
async function showBefore() {
  if (!comparing || before === S.ops) return;
  const state = S, { ops } = state;
  before = ops;
  try {
    for (const worker of [quick, full]) {
      const { image } = await call(worker, 'before', { state });
      if (before !== ops) return;
      paintTo($('before'), image);
    }
  } catch (e) { before = null; toast(`The before picture didn't load: ${e.message}`); }
}
let charted = null, charting = false; // the state the charts show
async function drawCharts() {
  if (charting || !W || !['adjust', 'details'].includes(tool) || (charted && samePhoto(charted, S))) return;
  charting = true; charted = S;
  try { charts(await call(quick, 'stats', { state: S })); } catch { /* the charts are extra, the next change tries again */ }
  charting = false;
  drawCharts();
}

// ── Zoom and pan ───────────────────────────────────────────────────────────────
const stage = $('stage'), frame = $('frame');
let zoom = 1, ox = 0, oy = 0, fitted = true;
function fit() {
  const pad = stage.clientWidth < 600 ? 14 : 44, w = stage.clientWidth, h = stage.clientHeight;
  zoom = clamp(Math.min((w - 2 * pad) / W, (h - 2 * pad) / H), 0.02, 4);
  ox = (w - W * zoom) / 2; oy = (h - H * zoom) / 2; fitted = true;
  layout();
}
function zoomTo(z, cx = stage.clientWidth / 2, cy = stage.clientHeight / 2) {
  z = clamp(z, 0.02, 32);
  ox = cx - (cx - ox) * z / zoom; oy = cy - (cy - oy) * z / zoom;
  zoom = z; fitted = false; layout();
}
function layout() {
  const w = stage.clientWidth, h = stage.clientHeight;
  ox = clamp(ox, 60 - W * zoom, w - 60); oy = clamp(oy, 60 - H * zoom, h - 60); // keep a piece in view
  Object.assign(frame.style, { left: `${ox}px`, top: `${oy}px`, width: `${W * zoom}px`, height: `${H * zoom}px` });
  frame.classList.toggle('sharp', zoom >= 3);
  $('z100').textContent = `${Math.round(zoom * 100)}%`;
  $('info').textContent = `${W.toLocaleString()} × ${H.toLocaleString()} pixels${photo.file ? `, ${fileSize(photo.file.size)}` : ''}`;
  drawLayers(); overlay();
}
new ResizeObserver(() => { if (!W) return; if (fitted) fit(); else layout(); }).observe(stage);
stage.addEventListener('wheel', e => {
  e.preventDefault();
  const r = stage.getBoundingClientRect();
  zoomTo(zoom * Math.exp(-clamp(e.deltaY, -120, 120) * (e.ctrlKey ? 0.01 : 0.002)), e.clientX - r.left, e.clientY - r.top);
}, { passive: false });
$('zin').onclick = () => zoomTo(zoom * 1.3);
$('zout').onclick = () => zoomTo(zoom / 1.3);
$('z100').onclick = () => zoomTo(1);
$('zfit').onclick = fit;

// ── Selection rectangle, in fractions of the photo. Shared by crop and "Select an area" ──
const FULL = { x: 0, y: 0, w: 1, h: 1 };
let tool = 'adjust', picking = false, rect = FULL;
const rectOn = () => tool === 'crop' || picking;
const isFull = () => rect.w > 0.999 && rect.h > 0.999;
const ratio = () => { const v = $('ratio').value; return picking ? 0 : v === 'orig' ? W / H : +v; };
function resetRect() { rect = FULL; $('ratio').value = '0'; }
function handles() {
  const { x, y, w, h } = rect, m = [[x, y, -1, -1], [x + w, y, 1, -1], [x, y + h, -1, 1], [x + w, y + h, 1, 1]];
  return ratio() ? m : [...m, [x + w / 2, y, 0, -1], [x + w / 2, y + h, 0, 1], [x, y + h / 2, -1, 0], [x + w, y + h / 2, 1, 0]];
}
// Rectangle from a fixed corner to the pointer, inside the photo and at the chosen shape.
function rectFrom(ax, ay, px, py) {
  px = clamp(px, 0, 1); py = clamp(py, 0, 1);
  let w = Math.abs(px - ax), h = Math.abs(py - ay);
  const r = ratio();
  if (r) {
    const k = W / (r * H); // height fraction per width fraction
    w = Math.min(Math.max(w, h / k), px < ax ? ax : 1 - ax, (py < ay ? ay : 1 - ay) / k);
    h = w * k;
  }
  return { x: px < ax ? ax - w : ax, y: py < ay ? ay - h : ay, w, h };
}

const fingers = new Map();
let drag = null;
const spot = e => { const r = frame.getBoundingClientRect(); return [(e.clientX - r.left) / r.width, (e.clientY - r.top) / r.height]; };
stage.addEventListener('pointerdown', e => {
  if (e.target.closest('#welcome') || e.button === 2) return;
  document.activeElement?.blur(); // finish whatever field was being typed in
  stage.setPointerCapture(e.pointerId);
  fingers.set(e.pointerId, e);
  if (fingers.size === 2) { drag?.cancel?.(); drag = { kind: 'pinch' }; return; }
  const [x, y] = spot(e), start = { px: e.clientX, py: e.clientY, ox, oy, x, y, rect };
  if (e.target === $('split')) drag = { kind: 'split' };
  else if (rectOn() && e.button === 0) {
    const near = handles().map(h => [Math.hypot((h[0] - x) * W * zoom, (h[1] - y) * H * zoom), h]).sort((a, b) => a[0] - b[0])[0];
    if (near[0] < 22) drag = { kind: 'size', h: near[1], ...start };
    else if (!isFull() && x > rect.x && x < rect.x + rect.w && y > rect.y && y < rect.y + rect.h) drag = { kind: 'move', ...start };
    else if (x > 0 && x < 1 && y > 0 && y < 1) drag = { kind: 'new', ...start };
    else drag = { kind: 'pan', ...start };
  } else drag = layerDown(e, x * W, y * H) || { kind: 'pan', ...start };
  stage.classList.toggle('drag', drag.kind === 'pan');
});
stage.addEventListener('pointermove', e => {
  if (!drag || !fingers.has(e.pointerId)) return;
  const old = [...fingers.values()];
  fingers.set(e.pointerId, e);
  if (drag.kind === 'pinch') {
    const now = [...fingers.values()], gap = p => Math.hypot(p[0].clientX - p[1].clientX, p[0].clientY - p[1].clientY);
    const mid = p => [(p[0].clientX + p[1].clientX) / 2, (p[0].clientY + p[1].clientY) / 2];
    const r = stage.getBoundingClientRect(), [mx, my] = mid(now), [nx, ny] = mid(old);
    ox += mx - nx; oy += my - ny;
    zoomTo(zoom * gap(now) / Math.max(1, gap(old)), mx - r.left, my - r.top);
    return;
  }
  const [x, y] = spot(e), r = drag.rect;
  if (drag.move) { drag.move(e, x * W, y * H); return; }
  if (drag.kind === 'pan') { ox = drag.ox + e.clientX - drag.px; oy = drag.oy + e.clientY - drag.py; fitted = false; layout(); return; }
  if (drag.kind === 'split') { setSplit(x * 100); return; }
  if (drag.kind === 'new') {
    if (Math.hypot(e.clientX - drag.px, e.clientY - drag.py) < 5) return;
    rect = rectFrom(drag.x, drag.y, x, y);
  } else if (drag.kind === 'move') rect = { ...r, x: clamp(r.x + x - drag.x, 0, 1 - r.w), y: clamp(r.y + y - drag.y, 0, 1 - r.h) };
  else {
    const [, , dx, dy] = drag.h, n = rectFrom(dx < 0 ? r.x + r.w : r.x, dy < 0 ? r.y + r.h : r.y, x, y);
    rect = { x: dx ? n.x : r.x, w: dx ? n.w : r.w, y: dy ? n.y : r.y, h: dy ? n.h : r.h };
  }
  overlay(); syncRect();
});
function lift(e) {
  if (!fingers.delete(e.pointerId) || !drag) return;
  const d = drag;
  drag = null; stage.classList.remove('drag');
  if (d.move) { if (e.type === 'pointercancel' && d.cancel) d.cancel(); else d.up?.(); return; }
  if (d.kind === 'pan' && !rectOn() && tool !== 'draw' && Math.hypot(e.clientX - d.px, e.clientY - d.py) < 4) {
    const X = d.x * W, Y = d.y * H; // a click, not a pan
    if (tool !== 'objects') { layerClick(X, Y); return; }
    const hit = boxes.map((b, i) => [b, i]).filter(([b]) => X >= b.x && X <= b.x + b.w && Y >= b.y && Y <= b.y + b.h).sort((a, b) => a[0].w * a[0].h - b[0].w * b[0].h)[0];
    pick(hit ? hit[1] : -1);
  }
}
stage.addEventListener('pointerup', lift);
stage.addEventListener('pointercancel', lift);

function overlay() {
  const out = [], add = (tag, attrs, ...kids) => out.push(el(tag, { fill: 'none', ...attrs }, ...kids));
  const X = f => ox + f * W * zoom, Y = f => oy + f * H * zoom;
  const cross = (x, y, a) => {
    for (const [stroke, width] of [['#fff', 6], ['#ff3b00', 3]]) add('path', { d: `M${x - a} ${y}H${x + a}M${x} ${y - a}V${y + a}`, stroke, 'stroke-width': width, 'stroke-linecap': 'round' });
  };
  if (rectOn() && !(picking && isFull())) {
    const { x, y, w, h } = rect, l = X(x), t = Y(y), r = X(x + w), b = Y(y + h);
    add('path', { d: `M${X(0)} ${Y(0)}H${X(1)}V${Y(1)}H${X(0)}ZM${l} ${t}V${b}H${r}V${t}Z`, fill: '#000', 'fill-opacity': 0.55, 'fill-rule': 'evenodd' });
    if (!picking) for (const k of [1 / 3, 2 / 3]) add('path', { d: `M${X(x + w * k)} ${t}V${b}M${l} ${Y(y + h * k)}H${r}`, stroke: '#fff', 'stroke-opacity': 0.45 });
    add('path', { d: `M${l} ${t}H${r}V${b}H${l}Z`, stroke: '#fff', 'stroke-width': 2 });
    for (const [hx, hy] of handles()) add('rect', { x: X(hx) - 6, y: Y(hy) - 6, width: 12, height: 12, rx: 3, fill: '#fff', stroke: '#0006' });
  }
  if (tool === 'objects' || $('withboxes').checked) boxes.forEach((b, i) => {
    const on = i === chosen, x = X(b.x / W), y = Y(b.y / H), box = { x, y, width: b.w * zoom, height: b.h * zoom }, tag = i > 98 ? 34 : 26;
    add('rect', { ...box, fill: on ? '#ff6b2c33' : 'none', stroke: '#000', 'stroke-opacity': 0.5, 'stroke-width': on ? 6 : 4 });
    add('rect', { ...box, stroke: '#ff6b2c', 'stroke-width': on ? 4 : 2 });
    add('rect', { x, y, width: tag, height: 22, fill: '#ff6b2c' });
    add('text', { x: x + tag / 2, y: y + 16, 'text-anchor': 'middle', 'font-size': 14, 'font-weight': 700, fill: '#210c02' }, String(i + 1));
    if (on) cross(X(b.cx / W), Y(b.cy / H), 10);
  });
  if ($('mark').checked) {
    const [mx, my] = marker(), x = X((mx + 0.5) / W), y = Y((my + 0.5) / H);
    add('path', { d: `M${x} ${Y(0)}V${Y(1)}M${X(0)} ${y}H${X(1)}`, stroke: '#ff6b2c', 'stroke-width': 1.5 });
    cross(x, y, 14);
  }
  layerOverlay(add);
  $('over').replaceChildren(...out);
}

// ── Sliders ────────────────────────────────────────────────────────────────────
const sliders = [];
function slider(parent, { id, label, hint, min, max, def = 0, get, set }) {
  const num = el('input', { type: 'number', id: `${id}-n`, 'aria-label': `${label}, exact value`, min, max });
  const bar = el('input', { type: 'range', id, min, max, title: 'Double-click to reset' });
  const div = el('div', { class: 'sl' }, el('label', { for: id }, label), num, ...(hint ? [el('small', {}, hint)] : []), bar);
  parent.append(div);
  const zero = min < 0 ? 0 : min, pct = v => clamp((v - min) / (max - min) * 100, 0, 100);
  const s = {
    div,
    sync() {
      const v = get();
      bar.value = v;
      if (document.activeElement !== num) num.value = v;
      bar.style.setProperty('--a', `${pct(Math.min(v, zero))}%`);
      bar.style.setProperty('--b', `${pct(Math.max(v, zero))}%`);
    },
  };
  bar.oninput = () => { set(+bar.value, true); s.sync(); };
  bar.onchange = () => { set(+bar.value, false); s.sync(); };
  bar.ondblclick = () => { set(def, false); s.sync(); };
  num.onchange = () => { set(clamp(Math.round(+num.value || 0), min, max), false); num.value = get(); s.sync(); };
  sliders.push(s);
  return s;
}
const LIGHT = {
  brightness: ['Brightness', 'Makes the whole photo lighter or darker.'], contrast: ['Contrast', 'Right makes light and dark stand apart more.'],
  exposure: ['Exposure', 'Like letting more light into the camera.'], saturation: ['Color strength', 'Left fades to gray. Right makes colors vivid.'],
  highlights: ['Bright areas', 'Changes mostly the lightest parts, like the sky.'],
};
for (const [k, [label, hint]] of Object.entries(LIGHT)) slider($('adjs'), {
  id: k, label, hint, min: -100, max: 100, get: () => S.adj[k], set: (v, live) => update({ adj: { ...S.adj, [k]: v } }, live),
});

// ── Filters ────────────────────────────────────────────────────────────────────
// The proper technical name shows when you hover over a filter.
const TERMS = { smooth: 'Box blur', gaussian: 'Gaussian blur', edge: 'Edge detection', custom: 'Custom 3×3 convolution kernel', adaptive: 'Adaptive threshold. Good for photos of paper with uneven light', average: 'Average threshold', binary: 'Binary threshold', range: 'Range threshold' };
const LOOKS = [
  ['Color', 'color', [['', 'No filter'], ['warm', 'Warm glow'], ['boost', 'Color boost'], ['vivid', 'Vivid'], ['sunset', 'Sunset'], ['arctic', 'Cool arctic'], ['lush', 'Lush green'], ['dreamy', 'Dreamy'], ['vintage', 'Vintage'], ['sepia', 'Sepia'], ['gray', 'Grayscale'], ['matte', 'Matte'], ['fade', 'Fade'], ['invert', 'Invert']]],
  ['Texture', 'kernel', [['sharpen', 'Sharpen'], ['smooth', 'Soften'], ['gaussian', 'Blur'], ['edge', 'Outlines'], ['emboss', 'Embossed'], ['custom', 'Custom']]],
  ['Black and white only', 'cutoff', [['adaptive', 'Document'], ['average', 'Balanced'], ['binary', 'Simple'], ['range', 'Pick tones']]],
];
function defaults(id) {
  if (!id) return null;
  if (id === 'range') return { id, lo: 100, hi: 200 };
  const kind = LOOKS.find(g => g[2].some(f => f[0] === id))[1];
  if (kind === 'color') return { id, strength: 100 };
  if (kind === 'cutoff') return { id };
  return { id, size: clamp(Math.round(W / 800), 1, 30), ...(id === 'custom' && { k: [0, 0, 0, 0, 2, 0, 0, 0, 0] }) };
}
for (const [title, , list] of LOOKS) $('looks').append(
  el('h3', {}, title),
  el('div', { class: 'looks' }, ...list.map(([id, name]) => el('button', { 'data-look': id, title: TERMS[id] || name }, el('canvas', { width: 160, height: 120 }), name))),
);
$('looks').onclick = e => {
  const b = e.target.closest('[data-look]');
  if (b && b.dataset.look !== (S.fx?.id || '')) update({ fx: defaults(b.dataset.look) });
};
const fxSlider = (key, label, min, max, def, hint) => slider($('opts'), { id: `fx-${key}`, label, hint, min, max, def, get: () => S.fx?.[key] ?? def, set: (v, live) => update({ fx: { ...S.fx, [key]: v } }, live) });
const fxSliders = { strength: fxSlider('strength', 'Strength', 0, 100, 100), size: fxSlider('size', 'Effect size', 1, 30, 1, 'Larger makes the effect easier to see.'), lo: fxSlider('lo', 'From', 0, 255, 100, 'Tones between From and To turn white. 0 is black.'), hi: fxSlider('hi', 'To', 0, 255, 200) };
const kcells = Array.from({ length: 9 }, (_, i) => el('input', { type: 'number', step: 'any', 'aria-label': `Row ${(i / 3 | 0) + 1}, column ${i % 3 + 1}` }));
$('kgrid').append(...kcells);
$('kernel').onchange = () => update({ fx: { ...S.fx, k: kcells.map(c => +c.value || 0) } });

let thumbKey = '';
async function thumbs() {
  const key = photo.id + JSON.stringify([S.ops, S.cut]);
  if (tool !== 'filters' || key === thumbKey || !W) return;
  thumbKey = key;
  const all = [...$$('[data-look]')];
  try {
    const { images } = await call(quick, 'thumbs', { state: S, list: all.map(b => { const f = defaults(b.dataset.look); return f && { ...f, size: 1 }; }) });
    all.forEach((b, i) => paintTo(b.firstChild, images[i]));
  } catch { thumbKey = ''; } // thumbnails are a nicety, the next change tries again
}

// ── Crop panel ─────────────────────────────────────────────────────────────────
for (const [k, n] of [['x', 'Left'], ['y', 'Top'], ['w', 'Width'], ['h', 'Height']]) $('cropnum').append(el('label', {}, n, el('input', { type: 'number', id: `crop-${k}`, min: 0 })));
function syncRect() {
  for (const k of 'xywh') if (document.activeElement !== $(`crop-${k}`)) $(`crop-${k}`).value = Math.round(rect[k] * ('xw'.includes(k) ? W : H));
  $('cropgo').disabled = $('cropreset').disabled = isFull();
  $('paint').disabled = !picking || isFull();
}
$('cropnum').onchange = e => {
  $('ratio').value = '0';
  const v = k => +$(`crop-${k}`).value || 0, x = clamp(v('x'), 0, W - 1), y = clamp(v('y'), 0, H - 1);
  rect = { x: x / W, y: y / H, w: clamp(v('w'), 1, W - x) / W, h: clamp(v('h'), 1, H - y) / H };
  syncRect(); overlay();
  const k = e.target.id.slice(-1); // syncRect skips the focused field, so write its clamped value here
  e.target.value = Math.round(rect[k] * ('xw'.includes(k) ? W : H));
};
$('ratio').onchange = () => {
  const r = ratio();
  if (r) { const w = Math.min(1, r * H / W), h = w * W / (r * H); rect = { x: (1 - w) / 2, y: (1 - h) / 2, w, h }; }
  syncRect(); overlay();
};
const addOp = op => { const from = photoSize(); update({ ops: [...S.ops, op], layers: S.layers.length ? S.layers.map(l => core.follow(l, op, from)) : S.layers }); };
$('cropgo').onclick = () => { if (!isFull() && rect.w * W >= 1 && rect.h * H >= 1) addOp({ t: 'crop', ...rect }); };
$('cropreset').onclick = () => { resetRect(); syncRect(); overlay(); };
for (const b of $$('[data-op]')) b.onclick = () => addOp(JSON.parse(b.dataset.op));
const tilt = () => { const o = S.ops[S.ops.length - 1]; return o?.t === 'rotate' ? o.deg : 0; };
slider($('angle'), {
  id: 'tilt', label: 'Straighten', hint: 'Tilts the photo by degrees. Small steps fix a crooked horizon.', min: -180, max: 180, get: tilt,
  set(deg, live) {
    const old = tilt(), flat = old ? S.ops.slice(0, -1) : S.ops, ops = deg ? [...flat, { t: 'rotate', deg }] : flat, level = photoSize(flat);
    let { layers } = S;
    if (layers.length && deg !== old) layers = layers.map(l => core.spin(core.spin(l, -old, photoSize(), level), deg, level, photoSize(ops)));
    update({ ops, layers }, live);
  },
});
$('shift').onclick = () => {
  const x = +$('sx').value || 0, y = +$('sy').value || 0;
  if (x || y) addOp({ t: 'shift', x: x / W, y: y / H });
};

// ── Cutout panel ───────────────────────────────────────────────────────────────
$('cut').onclick = () => update({ cut: S.cut ? null : { tol: 0, fill: 'none' } });
slider($('tol'), { id: 'tolerance', label: 'Remove more or less', hint: 'Right if some background is left. Left if parts of your subject are missing.', min: -30, max: 60, get: () => S.cut?.tol ?? 0, set: (tol, live) => update({ cut: { ...S.cut, tol } }, live) });
for (const b of $$('[data-fill]')) b.onclick = () => update({ cut: { ...S.cut, fill: b.dataset.fill } });
function setPicking(on) {
  picking = on; rect = FULL;
  $('region').setAttribute('aria-pressed', on);
  $('region').textContent = on ? 'Cancel' : 'Choose an area';
  stage.classList.toggle('pick', cursorPick());
  if (on) toast('Drag a box around the objects.');
  syncRect(); overlay();
}
$('region').onclick = () => setPicking(!picking);
$('paint').onclick = async () => {
  const r = rect, state = S;
  setPicking(false);
  try {
    const { count } = await call(full, 'count', { state, rect: r });
    if (state !== S) return;
    if (!count) return toast('No separate objects found there. Try a larger area with a plain background.');
    addOp({ t: 'paint', ...r });
    toast(`Colored ${count} object${count > 1 ? 's' : ''}.`);
  } catch (e) { toast(`Couldn't color the objects: ${e.message}`); }
};

// ── Objects ────────────────────────────────────────────────────────────────────
function clearBoxes() {
  boxes = []; chosen = -1;
  $('objects').replaceChildren(); $('boxsave').hidden = $('boxcrop').hidden = true;
}
async function findObjects() {
  const state = S;
  $('found').textContent = 'Looking for objects…';
  try {
    const r = await call(full, 'detect', { state });
    if (!samePhoto(state, S)) return;
    clearBoxes();
    ({ boxes } = r);
    const share = n => `${(n / (W * H) * 100).toFixed(1)}%`, view = $('view'), k = view.width / W;
    $('found').textContent = boxes.length
      ? `Found ${boxes.length} object${boxes.length > 1 ? 's' : ''}, covering ${share(boxes.reduce((s, b) => s + b.area, 0))} of the photo. Click one to select it.`
      : 'No separate objects found. This works best on a plain background.';
    $('objects').replaceChildren(...boxes.map((b, i) => {
      const c = el('canvas', { width: 80, height: 80 }), z = 80 / Math.max(b.w, b.h);
      c.getContext('2d').drawImage(view, b.x * k, b.y * k, b.w * k, b.h * k, 40 - b.w * z / 2, 40 - b.h * z / 2, b.w * z, b.h * z);
      return el('button', { 'data-n': i, 'aria-pressed': false, title: `Covers ${b.area.toLocaleString()} pixels. Middle at ${b.cx}, ${b.cy}` },
        c, el('span', {}, el('b', {}, `Object ${i + 1}`), el('br'), `${b.w} × ${b.h} pixels, ${share(b.area)}`));
    }));
    $('boxsave').hidden = !boxes.length;
    overlay();
  } catch (e) { $('found').textContent = ''; toast(`Couldn't look for objects: ${e.message}`); }
}
$('withboxes').onchange = overlay;
$('boxcrop').onclick = () => { const b = boxes[chosen]; addOp({ t: 'crop', x: b.x / W, y: b.y / H, w: (b.w + 1) / W, h: (b.h + 1) / H }); };
function pick(i) {
  chosen = i;
  for (const b of $$('#objects button')) b.setAttribute('aria-pressed', +b.dataset.n === i);
  $('boxcrop').hidden = i < 0;
  $('objects').children[i]?.scrollIntoView({ block: 'nearest' });
  overlay();
}
$('objects').onclick = e => { const b = e.target.closest('button'); if (b) pick(+b.dataset.n === chosen ? -1 : +b.dataset.n); };

// ── Measuring ──────────────────────────────────────────────────────────────────
const marker = () => [['mx', W], ['my', H]].map(([id, n]) => $(id).value === '' ? Math.floor(n / 2) : clamp(Math.round(+$(id).value), 0, n - 1));
$('mark').onchange = overlay;
$('mx').oninput = $('my').oninput = () => { $('mark').checked = true; overlay(); };
$('mcenter').onclick = () => { $('mx').value = Math.floor(W / 2); $('my').value = Math.floor(H / 2); $('mark').checked = true; overlay(); };

function charts({ rgb, rows, cols }) {
  // Pure black and white are left out of the scale so one clipped spike can't flatten the rest.
  $('hist').replaceChildren(...rgb.map((ch, c) => {
    const top = Math.max(1, ...ch.subarray(1, 255));
    return el('path', { fill: ['#f03b30', '#1fa34a', '#2f6df6'][c], d: `M0 72${Array.from(ch, (v, i) => `L${i} ${(72 - Math.min(1, v / top) * 68).toFixed(1)}`).join('')}L255 72Z` });
  }));
  for (const [id, v] of [['rows', rows], ['cols', cols]]) {
    const top = Math.max(1, ...v);
    $(id).replaceChildren(el('path', { d: `M0 64${Array.from(v, (n, i) => `V${(64 - n / top * 60).toFixed(1)}H${i + 1}`).join('')}V64Z` }));
  }
}

// ── Photo details, in plain words ──────────────────────────────────────────────
const fileSize = n => n > 1e6 ? `${(n / 1e6).toFixed(1)} MB` : `${Math.ceil(n / 1e3)} KB`;
function details() {
  if (!photo.size[0]) return;
  const f = photo.file, [w, h] = photoSize(), cm = n => Math.max(1, Math.round(n / 300 * 2.54));
  const rows = [
    ['Name', photo.name],
    ['Size now', `${w.toLocaleString()} × ${h.toLocaleString()} pixels`],
    ...(w !== photo.size[0] || h !== photo.size[1] ? [['Size at start', `${photo.size[0].toLocaleString()} × ${photo.size[1].toLocaleString()} pixels`]] : []),
    ['Prints well up to', `${cm(w)} × ${cm(h)} cm`],
    ...(f ? [['File size', fileSize(f.size)], ['File type', (f.type.split('/')[1] || 'unknown').toUpperCase()], ['File date', new Date(f.lastModified).toLocaleDateString()]] : []),
  ];
  $('facts').replaceChildren(...rows.flatMap(([k, v]) => [el('dt', {}, k), el('dd', {}, v)]));
}

// ── History: every step by name, click one to go back to it ────────────────────
function stepName(a, b) {
  if (sameState(b, FRESH)) return 'Start over';
  if (a.ops !== b.ops) {
    const op = b.ops.length < a.ops.length ? { t: 'rotate' } : b.ops[b.ops.length - 1];
    return { crop: 'Crop', turn: op.deg < 0 ? 'Turn left' : 'Turn right', flip: op.v ? 'Upside down' : 'Mirror', rotate: 'Straighten', shift: 'Move in frame', paint: 'Color objects' }[op.t];
  }
  if (a.cut !== b.cut) return !a.cut ? 'Remove background' : !b.cut ? 'Put background back' : 'Background edges or color';
  if (a.fx !== b.fx) return b.fx ? `Filter: ${LOOKS.flatMap(g => g[2]).find(x => x[0] === b.fx.id)[1]}` : 'No filter';
  if (a.adj !== b.adj) return LIGHT[Object.keys(LIGHT).find(k => a.adj[k] !== b.adj[k])]?.[0] ?? 'Light';
  if (b.layers.length > a.layers.length) return { text: 'Add text', draw: 'Draw', image: 'Add picture' }[b.layers[b.layers.length - 1].type];
  if (b.layers.length < a.layers.length) return 'Delete layer';
  const i = b.layers.findIndex((l, n) => l !== a.layers[n]), old = a.layers[i], now = b.layers[i];
  if (old?.id !== now?.id) return 'Reorder layers';
  if (old?.strokes !== now?.strokes) return now.strokes[now.strokes.length - 1]?.kind === 'eraser' ? 'Erase' : 'Draw';
  return old?.text !== now?.text ? 'Change words' : 'Change layer';
}
let listed = [];
function history() {
  if (listed[0] === past && listed[1] === at) return;
  listed = [past, at];
  $('steps').replaceChildren(...past.map((s, i) => {
    const b = el('button', { 'aria-pressed': i === at, class: i > at ? 'later' : '' }, i ? stepName(past[i - 1], s) : 'Original photo');
    b.onclick = () => jump(i);
    return el('li', {}, b);
  }));
  const now = $('steps').children[at];
  $('steps').scrollTop = now.offsetTop + now.offsetHeight - $('steps').clientHeight / 2;
}

// ── Compare ────────────────────────────────────────────────────────────────────
let comparing = false, split = 50;
function setCompare(on) {
  comparing = on;
  $('compare').setAttribute('aria-pressed', on);
  for (const id of ['before', 'split', 'tagA', 'tagB']) $(id).hidden = !on;
  drawLayers(); showBefore();
}
function setSplit(v) {
  split = v = clamp(v, 0, 100);
  drawLayers();
  frame.style.setProperty('--split', `${v}%`);
  $('split').setAttribute('aria-valuenow', Math.round(v));
}
$('compare').onclick = () => { if (tool === 'crop' || tool === 'draw') setTool('adjust'); setCompare(!comparing); };
$('split').onkeydown = e => {
  const d = { ArrowLeft: -2, ArrowRight: 2 }[e.key];
  if (d) { e.preventDefault(); setSplit(split + d); }
};

// ── Panels ─────────────────────────────────────────────────────────────────────
const cursorPick = () => rectOn() || tool === 'draw';
function setTool(t) {
  tool = t; hover = null;
  if (t === 'text') loadLetters();
  if (picking) setPicking(false);
  resetRect();
  for (const b of $$('[data-tool]')) b.setAttribute('aria-pressed', b.dataset.tool === t);
  for (const p of $$('[data-panel]')) p.hidden = p.dataset.panel !== t;
  stage.classList.toggle('pick', cursorPick());
  if (t === 'crop' || t === 'draw') setCompare(false);
  $('panel').scrollTop = 0;
  document.querySelector('nav [aria-pressed=true]').scrollIntoView({ block: 'nearest', inline: 'center' });
  sync(); overlay(); thumbs(); drawCharts();
  if (t === 'objects' && W && !drawing && !boxes.length) findObjects();
}
for (const b of $$('[data-tool]')) b.onclick = () => setTool(b.dataset.tool);

function sync() {
  syncLayers();
  sliders.forEach(s => s.sync());
  $('undo').disabled = at === 0;
  $('redo').disabled = at === past.length - 1;
  $('reset').disabled = sameState(S, FRESH);
  const id = S.fx?.id || '';
  for (const b of $$('[data-look]')) b.setAttribute('aria-pressed', b.dataset.look === id);
  for (const k in fxSliders) fxSliders[k].div.hidden = !(S.fx && k in S.fx);
  $('kernel').hidden = id !== 'custom';
  $('opts').hidden = !S.fx || Object.keys(S.fx).length < 2;
  if (S.fx?.k) kcells.forEach((c, i) => { c.value = S.fx.k[i]; });
  $('cut').textContent = S.cut ? 'Put background back' : 'Remove background';
  $('cut').classList.toggle('main', !S.cut);
  $('cutopts').hidden = !S.cut;
  for (const b of $$('[data-fill]')) b.setAttribute('aria-pressed', b.dataset.fill === S.cut?.fill);
  syncRect(); details(); history();
}
$('undo').onclick = () => jump(at - 1);
$('redo').onclick = () => jump(at + 1);
$('reset').onclick = () => update(FRESH);

// ── Open ───────────────────────────────────────────────────────────────────────
const MAX_PIXELS = 24e6; // five working copies of a photo this size take about 480 MB
const unsaved = () => !photo.sample && !sameState(S, exported) && !sameState(S, FRESH);
function ask() {
  $('ask').returnValue = 'no'; $('ask').showModal();
  return new Promise(r => $('ask').addEventListener('close', () => r($('ask').returnValue === 'ok'), { once: true }));
}
async function openFile(file) {
  if (!file || $('ask').open || (unsaved() && !await ask())) return;
  let image;
  try { image = await createImageBitmap(file); } catch { return toast(`${file.name || 'That file'} isn't an image this browser can open. Try JPEG, PNG or WebP.`); }
  const k = Math.sqrt(MAX_PIXELS / (image.width * image.height));
  if (k < 1) {
    const big = image;
    image = await createImageBitmap(big, { resizeWidth: Math.floor(big.width * k), resizeHeight: Math.floor(big.height * k), resizeQuality: 'high' });
    toast(`This photo is very large, so it was opened at ${image.width} × ${image.height} pixels to keep things quick.`);
    big.close();
  }
  await load(image, file.name || 'Pasted photo', false, file);
}
async function load(image, name, sample, file) {
  const size = [image.width, image.height], s = Math.min(1, PREVIEW_EDGE / Math.max(...size));
  try {
    const small = await createImageBitmap(image, { resizeWidth: Math.max(1, Math.round(size[0] * s)), resizeHeight: Math.max(1, Math.round(size[1] * s)), resizeQuality: 'high' });
    call(full, 'load', { image, s: 1 }, [image]).catch(e => toast(`Couldn't open the full photo: ${e.message}`));
    await call(quick, 'load', { image: small, s }, [small]);
  } catch (e) { return toast(`Couldn't open the photo: ${e.message}`); }
  photo = { name, sample, size, file, id: (photo.id || 0) + 1 };
  $('name').textContent = name; $('welcome').hidden = !sample;
  sel = null; drawn = before = null;
  S = exported = { ...FRESH, ops: [] }; past = [S]; at = 0; W = 0; H = 1;
  $('mx').value = $('my').value = '';
  resetRect(); changed(false);
}
$('open').onclick = $('welcomeopen').onclick = () => $('file').click();
$('welcomeclose').onclick = () => { $('welcome').hidden = true; };
$('help').onclick = () => $('helpbox').showModal();
$('file').onchange = () => { openFile($('file').files[0]); $('file').value = ''; };
addEventListener('paste', e => { const f = [...e.clipboardData.files].find(f => f.type.startsWith('image/')); if (f) openFile(f); });
addEventListener('dragover', e => { e.preventDefault(); $('drop').hidden = false; });
addEventListener('dragleave', e => { if (!e.relatedTarget) $('drop').hidden = true; });
addEventListener('drop', e => { e.preventDefault(); $('drop').hidden = true; openFile(e.dataTransfer.files[0]); });
addEventListener('beforeunload', e => { if (unsaved()) e.preventDefault(); });

// ── Export ─────────────────────────────────────────────────────────────────────
let quality = 90;
const qSlider = slider($('fq'), { id: 'quality', label: 'Picture quality', hint: 'Higher looks better but makes a bigger file.', min: 10, max: 100, def: 90, get: () => quality, set: v => { quality = v; } });
// Areas with no photo in them: a removed background, or corners left by tilting or moving.
const seeThrough = () => S.cut?.fill === 'none' || S.ops.some(o => o.t === 'rotate' || o.t === 'shift');
const syncType = () => {
  $('fq').hidden = $('ftype').value === 'image/png';
  $('fnote').hidden = !(seeThrough() && $('ftype').value === 'image/jpeg');
};
$('ftype').onchange = syncType;
$('excancel').onclick = () => $('export').close();
$('save').onclick = () => {
  if ($('export').open) return;
  $('fname').value = `${photo.name.replace(/\.[^.]+$/, '')} edited`;
  if (seeThrough()) $('ftype').value = 'image/png';
  const keep = $('fsize').value || '1';
  $('fsize').replaceChildren(...[[1, 'Full size'], [0.5, 'Half size'], [0.25, 'Quarter size']].map(([k, n]) => el('option', { value: k }, `${n}, ${Math.max(1, Math.round(W * k))} × ${Math.max(1, Math.round(H * k))} pixels`)));
  $('fsize').value = keep;
  qSlider.sync(); syncType();
  $('export').returnValue = 'no'; $('export').showModal();
};
$('export').onclose = async () => {
  if ($('export').returnValue !== 'ok') return;
  const type = $('ftype').value, state = S, ext = { 'image/png': 'png', 'image/jpeg': 'jpg', 'image/webp': 'webp' }[type];
  const filename = `${$('fname').value.replace(/[\\/:*?"<>|]/g, '').trim() || 'photo'}.${ext}`;
  try {
    const scale = +$('fsize').value, { image } = await call(full, 'render', { state });
    const c = await flatten(image, state.layers, scale, type), x = c.getContext('2d'), w = c.width, h = c.height;
    image.close();
    x.strokeStyle = '#f00'; x.lineWidth = Math.max(2, w / 300);
    if ($('withboxes').checked) for (const b of boxes) x.strokeRect(b.x * scale, b.y * scale, b.w * scale, b.h * scale);
    const blob = await new Promise(r => c.toBlob(r, type, quality / 100));
    if (blob?.type !== type) throw new Error('this browser cannot save that format. Choose JPEG or PNG.');
    const a = el('a', { href: URL.createObjectURL(blob), download: filename });
    a.click();
    setTimeout(() => URL.revokeObjectURL(a.href), 60000);
    exported = state;
    toast(`Saved ${filename}, ${w} × ${h} pixels, ${fileSize(blob.size)}.`);
  } catch (e) { toast(`The photo wasn't saved: ${e.message || 'cancelled'}`); }
};

// ── Keyboard ───────────────────────────────────────────────────────────────────
addEventListener('keydown', e => {
  if (document.querySelector('dialog[open]')) return;
  const k = e.key.toLowerCase(), typing = e.target.matches('input:not([type=range],[type=checkbox]),select,textarea');
  let run;
  if (e.ctrlKey || e.metaKey) {
    if (k === 'o') run = () => $('open').click();
    else if (k === 's') run = () => $('save').click();
    else if (typing) return;
    else if (k === 'z') run = () => jump(at + (e.shiftKey ? 1 : -1));
    else if (k === 'y') run = () => jump(at + 1);
    else if (k === 'd' && selected() && layerTools()) run = copyLayer;
  } else if (typing || e.altKey) return;
  else if (k === 'enter' && !e.target.closest('button') && tool === 'crop') run = () => $('cropgo').click();
  else if (k === 'escape' && picking) run = () => setPicking(false);
  else if (k === 'escape' && tool === 'crop') run = () => $('cropreset').click();
  else run = layerKey(e, k) || {
    t: () => setTool('text'), d: () => setTool('draw'), l: () => setTool('layers'), '?': () => $('help').click(),
    a: () => setTool('adjust'), f: () => setTool('filters'), c: () => setTool('crop'), b: () => setTool('cutout'), o: () => setTool('objects'), i: () => setTool('details'),
    '\\': () => $('compare').click(), '+': () => $('zin').click(), '=': () => $('zin').click(), '-': () => $('zout').click(), 0: fit, 1: () => zoomTo(1),
  }[k];
  if (run) { e.preventDefault(); run(); }
});

// ── Sample picture, so there is something to try before opening a photo ────────
function sample() {
  const c = new OffscreenCanvas(1800, 1200), x = c.getContext('2d');
  const bg = x.createLinearGradient(0, 0, 1800, 1200);
  bg.addColorStop(0, '#f1ead9'); bg.addColorStop(1, '#e6dcc6');
  x.fillStyle = bg; x.fillRect(0, 0, 1800, 1200);
  const buttons = [[330, 300, 170, '#c8382e', 4], [790, 250, 130, '#1f5f8b', 2], [1200, 330, 190, '#e09a1b', 4], [1580, 270, 110, '#2e7d5b', 2], [280, 800, 140, '#5b3a78', 4], [690, 760, 210, '#23404f', 4], [1130, 850, 150, '#d2557a', 2], [1520, 790, 185, '#8a4b22', 4]];
  for (const [bx, by, r, color, holes] of buttons) {
    x.save(); x.translate(bx, by);
    x.shadowColor = '#5a451f55'; x.shadowBlur = 18; x.shadowOffsetX = 8; x.shadowOffsetY = 12;
    x.fillStyle = color; x.beginPath(); x.arc(0, 0, r, 0, 7); x.fill();
    x.shadowColor = 'transparent';
    const shine = x.createRadialGradient(-r * 0.4, -r * 0.5, 0, 0, 0, r * 1.1);
    shine.addColorStop(0, '#ffffff66'); shine.addColorStop(0.5, '#ffffff00'); shine.addColorStop(1, '#00000055');
    x.fillStyle = shine; x.fill();
    x.lineWidth = r * 0.05; x.strokeStyle = '#0003'; x.beginPath(); x.arc(0, 0, r * 0.74, 0, 7); x.stroke();
    x.strokeStyle = '#fff4'; x.beginPath(); x.arc(0, 0, r * 0.7, 0, 7); x.stroke();
    x.rotate(r);
    for (let i = 0; i < holes; i++) {
      const a = i * 2 * Math.PI / holes;
      x.fillStyle = '#1a120c'; x.beginPath(); x.arc(Math.cos(a) * r * 0.27, Math.sin(a) * r * 0.27, r * 0.1, 0, 7); x.fill();
    }
    x.restore();
  }
  return c.transferToImageBitmap();
}

initLayers();
setTool('adjust');
load(sample(), 'Example photo', true);
