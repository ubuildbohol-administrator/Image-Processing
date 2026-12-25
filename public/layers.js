'use strict';
// Layers that sit on top of the photo: text, drawings and pictures. Loaded before app.js, so
// nothing here may run until initLayers(). Every layer is { id, type, x, y, rot, scale, opacity,
// hidden } with x, y in full-size photo pixels, plus:
//   text:  text, font, color, style, bold, italic, align (drawn at 100 px, then scaled)
//   draw:  strokes [{ kind, color, size, pts: [x, y, x, y, …] }]
//   image: asset (key into `assets`), name
const core = engine(null);
let sel = null, stroke = null, hover = null, guides = [], spaceHeld = false, layerId = 0;
const brush = { kind: 'pen', size: 8, color: '#e5322d' };
const assets = new Map();
const FONTS = {
  clean: ['Clean', '"Instrument Sans", sans-serif'], classic: ['Classic', 'Lora, serif'], hand: ['Handwritten', 'Caveat, cursive'],
  poster: ['Poster', 'Anton, Impact, sans-serif'], type: ['Typewriter', '"Courier Prime", monospace'],
};
const COLORS = [['#ffffff', 'White'], ['#111111', 'Black'], ['#e5322d', 'Red'], ['#ff8a1f', 'Orange'], ['#ffd21f', 'Yellow'], ['#26a65b', 'Green'], ['#1f7ae0', 'Blue'], ['#c13fa8', 'Pink']];
const LINE = 120, PAD = 28; // text line height and box padding at 100 px

const selected = () => S.layers.find(l => l.id === sel);
const photoSize = (ops = S.ops) => ops.reduce(core.sizeAfter, photo.size);

// ── Fonts load without holding up the page, and the lettering ones only once text is used ──
const fontCss = families => Promise.race([
  new Promise(done => {
    const link = el('link', { rel: 'stylesheet', href: `https://fonts.googleapis.com/css2?${families}&display=swap` });
    link.onload = link.onerror = done;
    document.head.append(link);
  }),
  new Promise(done => { setTimeout(done, 4000); }), // a dead connection must not hold up saving
]);
let mainFont, letterFonts;
const loadLetters = () => letterFonts ??= Promise.all([mainFont, fontCss('family=Anton&family=Caveat:wght@400;700&family=Courier+Prime:ital,wght@0,400;0,700;1,400;1,700&family=Lora:ital,wght@0,400;0,700;1,400;1,700')]);
const loadFont = font => loadLetters().then(() => document.fonts.load(font));

// ── Measuring ──────────────────────────────────────────────────────────────────
const ruler = new OffscreenCanvas(1, 1).getContext('2d');
let textSizes = new Map();
const strokeBounds = new WeakMap(), askedFonts = new Set();
const fontOf = l => `${l.italic ? 'italic ' : ''}${l.bold && l.font !== 'poster' ? 700 : 400} 100px ${FONTS[l.font][1]}`;
function needFont(font) {
  if (askedFonts.has(font)) return;
  askedFonts.add(font);
  loadFont(font).then(() => { textSizes = new Map(); drawLayers(); overlay(); }, () => {}); // offline: the fallback font stays
}
// The layer's rectangle in its own coordinates.
function layerBox(l) {
  if (l.type === 'text') {
    const font = fontOf(l), key = font + l.text;
    if (!textSizes.has(key)) {
      ruler.font = font;
      const lines = l.text.split('\n');
      textSizes.set(key, [Math.max(40, ...lines.map(t => ruler.measureText(t).width)), lines.length * LINE]);
    }
    const [w, h] = textSizes.get(key), p = l.style === 'box' ? PAD : 0;
    return [-w / 2 - p, -h / 2 - p / 2, w / 2 + p, h / 2 + p / 2];
  }
  if (l.type === 'image') { const a = assets.get(l.asset); return [-a.width / 2, -a.height / 2, a.width / 2, a.height / 2]; }
  if (!strokeBounds.has(l.strokes)) {
    const b = [Infinity, Infinity, -Infinity, -Infinity];
    for (const s of l.strokes) if (s.kind !== 'eraser') for (let i = 0; i < s.pts.length; i += 2) {
      const r = s.size / 2;
      b[0] = Math.min(b[0], s.pts[i] - r); b[1] = Math.min(b[1], s.pts[i + 1] - r);
      b[2] = Math.max(b[2], s.pts[i] + r); b[3] = Math.max(b[3], s.pts[i + 1] + r);
    }
    strokeBounds.set(l.strokes, b[0] === Infinity ? [-20, -20, 20, 20] : b);
  }
  return strokeBounds.get(l.strokes);
}
function toPhoto(l, x, y) {
  const a = l.rot * Math.PI / 180, c = Math.cos(a) * l.scale, s = Math.sin(a) * l.scale;
  return [l.x + x * c - y * s, l.y + x * s + y * c];
}
function toLayer(l, X, Y) {
  const a = l.rot * Math.PI / 180, dx = X - l.x, dy = Y - l.y;
  return [(dx * Math.cos(a) + dy * Math.sin(a)) / l.scale, (dy * Math.cos(a) - dx * Math.sin(a)) / l.scale];
}
const centerOf = l => { const b = layerBox(l); return toPhoto(l, (b[0] + b[2]) / 2, (b[1] + b[3]) / 2); };
// Change size or angle while the middle of the layer stays where it is.
function reshape(l, patch) {
  const [cx, cy] = centerOf(l), n = { ...l, ...patch }, [nx, ny] = centerOf(n);
  return { ...n, x: n.x + cx - nx, y: n.y + cy - ny };
}

// ── Drawing. The same code paints the screen and the saved file ────────────────
const contrast = hex => { const v = parseInt(hex.slice(1), 16); return (v >> 16) * 299 + (v >> 8 & 255) * 587 + (v & 255) * 114 > 140000 ? '#111111' : '#ffffff'; };
function matrix(l, [k, ox, oy], shift = 0) {
  const a = l.rot * Math.PI / 180, cos = Math.cos(a) * l.scale * k, sin = Math.sin(a) * l.scale * k;
  return new DOMMatrix([cos, sin, -sin, cos, ox + l.x * k - shift, oy + l.y * k]);
}
const place = (c, l, m, shift) => c.setTransform(matrix(l, m, shift));
function paintStroke(c, l, s, m) {
  const FAR = 20000, soft = s.kind === 'soft', { pts } = s;
  c.save();
  place(c, l, m, soft ? FAR : 0);
  c.lineCap = c.lineJoin = 'round';
  c.strokeStyle = s.color;
  c.lineWidth = soft ? s.size * 0.6 : s.size;
  if (s.kind === 'eraser') c.globalCompositeOperation = 'destination-out';
  if (s.kind === 'marker') c.globalAlpha = 0.4;
  // A soft edge is the blurred shadow of a line that is itself drawn outside the canvas.
  if (soft) { c.shadowColor = s.color; c.shadowBlur = s.size * l.scale * m[0] * 0.5; c.shadowOffsetX = FAR; }
  c.beginPath(); c.moveTo(pts[0], pts[1]);
  if (pts.length === 2) c.lineTo(pts[0] + 0.01, pts[1]);
  for (let i = 2; i < pts.length - 2; i += 2) c.quadraticCurveTo(pts[i], pts[i + 1], (pts[i] + pts[i + 2]) / 2, (pts[i + 1] + pts[i + 3]) / 2);
  if (pts.length > 2) c.lineTo(pts[pts.length - 2], pts[pts.length - 1]);
  c.stroke(); c.restore();
}
function paintText(c, l, m) {
  const [x1, y1, x2, y2] = layerBox(l), font = fontOf(l), p = l.style === 'box' ? PAD : 0;
  needFont(font);
  place(c, l, m);
  if (p) { c.fillStyle = contrast(l.color); c.beginPath(); c.roundRect(x1, y1, x2 - x1, y2 - y1, 18); c.fill(); }
  c.font = font; c.textAlign = l.align; c.lineJoin = 'round';
  c.fillStyle = l.color; c.strokeStyle = contrast(l.color); c.lineWidth = 14;
  if (l.style === 'shadow') { const k = l.scale * m[0]; c.shadowColor = '#000b'; c.shadowBlur = 14 * k; c.shadowOffsetY = 4 * k; }
  const x = { left: x1 + p, center: 0, right: x2 - p }[l.align];
  l.text.split('\n').forEach((t, i) => {
    const y = y1 + p / 2 + i * LINE + 92;
    if (l.style === 'outline') c.strokeText(t, x, y);
    c.fillText(t, x, y);
  });
}
// While a long drawing is zoomed or moved its last picture is stretched, then redrawn sharp after a pause.
let sharp = false, sharpTimer;
function sharpen() { clearTimeout(sharpTimer); sharpTimer = setTimeout(() => { sharp = true; drawLayers(); sharp = false; }, 120); }
const sheet = (w, h) => new OffscreenCanvas(w, h).getContext('2d');
function renderLayers(ctx, layers, m, cache, live) {
  const { width, height } = ctx.canvas;
  for (const l of layers) {
    if (l.hidden) continue;
    const paint = c => {
      c.save();
      if (l.type === 'text') paintText(c, l, m);
      else { const a = assets.get(l.asset); place(c, l, m); c.imageSmoothingQuality = 'high'; c.drawImage(a, -a.width / 2, -a.height / 2); }
      c.restore();
    };
    if (l.type !== 'draw' && l.opacity === 100) { paint(ctx); continue; }
    let page;
    if (l.type === 'draw') {
      // Finished strokes are kept as a picture, so a long drawing stays quick to add to.
      const key = [...m, width, height, l.x, l.y, l.rot, l.scale].join(), old = cache.get(l.id), n = old?.strokes.length;
      if (live && !sharp && !stroke && n > 12 && old.strokes === l.strokes && old.key !== key) {
        ctx.save(); ctx.setTransform(matrix(l, m).multiply(old.matrix.inverse())); ctx.globalAlpha = l.opacity / 100;
        ctx.drawImage(old.page.canvas, 0, 0); ctx.restore();
        sharpen();
        continue;
      }
      const more = old?.key === key && l.strokes.length >= n && l.strokes[n - 1] === old.strokes[n - 1];
      page = more ? old.page : sheet(width, height);
      for (const s of more ? l.strokes.slice(n) : l.strokes) paintStroke(page, l, s, m);
      cache.set(l.id, { key, page, strokes: l.strokes, matrix: matrix(l, m) });
      if (live && stroke?.layer.id === l.id) {
        const copy = sheet(width, height);
        copy.drawImage(page.canvas, 0, 0);
        paintStroke(page = copy, l, stroke, m);
      }
    } else paint(page = sheet(width, height));
    ctx.save(); ctx.resetTransform(); ctx.globalAlpha = l.opacity / 100;
    ctx.drawImage(page.canvas, 0, 0); ctx.restore();
  }
}
const pages = new Map();
function drawLayers() {
  const c = $('paper'), k = Math.min(devicePixelRatio, 2), w = Math.round(stage.clientWidth * k), h = Math.round(stage.clientHeight * k);
  if (c.width !== w || c.height !== h) { c.width = w; c.height = h; }
  const x = c.getContext('2d'), layers = stroke?.fresh ? [...S.layers, stroke.layer] : S.layers;
  x.resetTransform(); x.clearRect(0, 0, w, h);
  for (const id of pages.keys()) if (!layers.some(l => l.id === id)) pages.delete(id);
  if (!W || !w || !layers.length) return;
  const from = comparing ? split / 100 : 0;
  x.save(); x.beginPath(); x.rect((ox + W * zoom * from) * k, oy * k, W * zoom * (1 - from) * k, H * zoom * k); x.clip();
  renderLayers(x, layers, [zoom * k, ox * k, oy * k], pages, true);
  x.restore();
}
async function flatten(bmp, layers, scale, type) {
  const c = el('canvas', { width: Math.max(1, Math.round(bmp.width * scale)), height: Math.max(1, Math.round(bmp.height * scale)) }), x = c.getContext('2d');
  if (type === 'image/jpeg') { x.fillStyle = '#fff'; x.fillRect(0, 0, c.width, c.height); } // JPEG can't be see-through
  x.imageSmoothingQuality = 'high';
  x.drawImage(bmp, 0, 0, c.width, c.height);
  await Promise.allSettled(layers.filter(l => l.type === 'text').map(l => loadFont(fontOf(l))));
  textSizes = new Map();
  renderLayers(x, layers, [scale, 0, 0], new Map());
  return c;
}

// ── Changing layers ────────────────────────────────────────────────────────────
const commit = () => update({});
const setLayer = (patch, live) => update({ layers: S.layers.map(l => l.id === sel ? { ...l, ...patch } : l) }, live);
const shapeLayer = (patch, live) => update({ layers: S.layers.map(l => l.id === sel ? reshape(l, patch) : l) }, live);
const putLayer = n => update({ layers: S.layers.map(l => l.id === n.id ? n : l) }, true);
function select(id) { sel = id; sync(); overlay(); }
function addLayer(l) {
  l = { x: W / 2, y: H / 2, rot: 0, scale: 1, opacity: 100, hidden: false, ...l, id: ++layerId };
  sel = l.id;
  update({ layers: [...S.layers, l] });
}
function addText() {
  if (!W) return;
  addLayer({ type: 'text', text: 'Your text', font: 'clean', color: '#ffffff', style: 'shadow', bold: true, italic: false, align: 'center', scale: Math.min(W, H) * 0.12 / 100 });
  setTool('text');
  $('words').focus(); $('words').select();
}
async function addPicture(file) {
  if (!file || !W) return;
  let a;
  try { a = await createImageBitmap(file); } catch { return toast(`${file.name} isn't a picture this browser can open. Try a JPEG or PNG.`); }
  const k = 3000 / Math.max(a.width, a.height);
  if (k < 1) a = await createImageBitmap(a, { resizeWidth: Math.max(1, Math.round(a.width * k)), resizeHeight: Math.max(1, Math.round(a.height * k)), resizeQuality: 'high' });
  const asset = assets.size + 1;
  assets.set(asset, a); // kept until the page closes, because undo may bring the picture back
  addLayer({ type: 'image', asset, name: file.name, scale: Math.min(W * 0.5 / a.width, H * 0.5 / a.height) });
  setTool('layers');
}
const removeLayer = () => update({ layers: S.layers.filter(l => l.id !== sel) });
function copyLayer() {
  const l = selected();
  addLayer({ ...l, x: l.x + W * 0.03, y: l.y + H * 0.03 });
}
function raise(by) {
  const i = S.layers.findIndex(l => l.id === sel), j = i + by, list = [...S.layers];
  [list[i], list[j]] = [list[j], list[i]];
  update({ layers: list });
}

// ── Pointer. Returns a drag object, or null to let the page pan ────────────────
function layerAt(X, Y) {
  return [...S.layers].reverse().find(l => {
    if (l.hidden) return false;
    const [x, y] = toLayer(l, X, Y), b = layerBox(l);
    if (x < b[0] || y < b[1] || x > b[2] || y > b[3]) return false;
    if (l.type !== 'draw' || l.id === sel) return true;
    const near = 10 / zoom / l.scale; // only the lines of a drawing count, not the empty space between them
    return l.strokes.some(s => {
      if (s.kind !== 'eraser') for (let i = 0; i < s.pts.length; i += 2) if (Math.hypot(s.pts[i] - x, s.pts[i + 1] - y) < s.size / 2 + near) return true;
      return false;
    });
  });
}
// Corners and the turn handle of the selected layer, in screen pixels.
function grips(l) {
  const [x1, y1, x2, y2] = layerBox(l), at = (x, y) => { const [X, Y] = toPhoto(l, x, y); return [ox + X * zoom, oy + Y * zoom]; };
  const corners = [[x1, y1], [x2, y1], [x2, y2], [x1, y2]].map(p => at(...p)), top = at((x1 + x2) / 2, y1), a = l.rot * Math.PI / 180;
  return { corners, top, turn: [top[0] + Math.sin(a) * 30, top[1] - Math.cos(a) * 30] };
}
const layerTools = () => tool === 'text' || tool === 'layers';
function layerDown(e, X, Y) {
  if (spaceHeld || e.button !== 0 || !W) return null;
  if (tool === 'draw') return startStroke(X, Y);
  if (!layerTools()) return null;
  const now = selected(), r = stage.getBoundingClientRect(), px = e.clientX - r.left, py = e.clientY - r.top;
  if (now && !now.hidden) {
    const g = grips(now), [cx, cy] = centerOf(now);
    if (Math.hypot(px - g.turn[0], py - g.turn[1]) < 20) {
      const from = Math.atan2(Y - cy, X - cx);
      return { move(ev, x, y) {
        let rot = now.rot + (Math.atan2(y - cy, x - cx) - from) * 180 / Math.PI;
        rot = ((rot % 360) + 540) % 360 - 180;
        const near = Math.round(rot / 90) * 90;
        if (ev.shiftKey) rot = Math.round(rot / 15) * 15; else if (Math.abs(rot - near) < 3) rot = near;
        putLayer(reshape(now, { rot: Math.round(rot) }));
      }, up: commit };
    }
    // Inside a tiny layer the corners shrink, so there is still a middle to drag it by.
    const b = layerBox(now), [lx, ly] = toLayer(now, X, Y), inside = lx > b[0] && ly > b[1] && lx < b[2] && ly < b[3];
    const reach = inside ? Math.min(18, Math.min(b[2] - b[0], b[3] - b[1]) * now.scale * zoom / 4) : 18;
    if (g.corners.some(c => Math.hypot(px - c[0], py - c[1]) < reach)) {
      const d = Math.max(1, Math.hypot(X - cx, Y - cy));
      return { move(ev, x, y) { putLayer(reshape(now, { scale: clamp(now.scale * Math.hypot(x - cx, y - cy) / d, 0.005, 200) })); }, up: commit };
    }
  }
  const l = layerAt(X, Y);
  if (!l) return null;
  if (l.id !== sel) select(l.id);
  const [cx, cy] = centerOf(l);
  return { move(ev, x, y) {
    let dx = x - X, dy = y - Y;
    if (Math.hypot(dx, dy) * zoom < 3 && !this.on) return;
    this.on = true; guides = [];
    if (Math.abs(cx + dx - W / 2) * zoom < 7) { dx = W / 2 - cx; guides.push('v'); }
    if (Math.abs(cy + dy - H / 2) * zoom < 7) { dy = H / 2 - cy; guides.push('h'); }
    putLayer({ ...l, x: l.x + dx, y: l.y + dy });
  }, up() { guides = []; if (this.on) commit(); } };
}

const brushPx = () => Math.max(1, brush.size / 1000 * Math.max(W, H)) * (brush.kind === 'marker' ? 2.5 : 1);
function startStroke(X, Y) {
  const usable = l => l?.type === 'draw' && !l.hidden;
  let layer = usable(selected()) ? selected() : [...S.layers].reverse().find(usable);
  if (!layer && brush.kind === 'eraser') { toast('There is no drawing to erase yet. The eraser never touches your photo.'); return { move() {} }; }
  const fresh = !layer;
  layer ??= { id: ++layerId, type: 'draw', x: W / 2, y: H / 2, rot: 0, scale: 1, opacity: 100, hidden: false, strokes: [] };
  const at = (x, y) => toLayer(layer, x, y).map(v => Math.round(v * 10) / 10);
  stroke = { layer, fresh, kind: brush.kind, color: brush.color, size: brushPx() / layer.scale, pts: at(X, Y) };
  drawLayers();
  return {
    move(ev) {
      const steps = ev.getCoalescedEvents?.() || [];
      for (const p of steps.length ? steps : [ev]) {
        const [fx, fy] = spot(p), [x, y] = at(fx * W, fy * H), n = stroke.pts.length;
        if (Math.hypot(x - stroke.pts[n - 2], y - stroke.pts[n - 1]) * layer.scale * zoom >= 1.5) stroke.pts.push(x, y);
      }
      drawLayers();
    },
    up() {
      const { kind, color, size, pts } = stroke, done = { ...layer, strokes: [...layer.strokes, { kind, color, size, pts }] };
      stroke = null; sel = layer.id;
      update({ layers: fresh ? [...S.layers, done] : S.layers.map(l => l.id === layer.id ? done : l) });
    },
    cancel() { stroke = null; drawLayers(); },
  };
}
// A plain click with a photo tool open: jump to the layer that was clicked.
function layerClick(X, Y) {
  const l = layerAt(X, Y);
  if (!l) { if (layerTools() && sel !== null) select(null); return; }
  sel = l.id;
  setTool(l.type === 'text' ? 'text' : 'layers');
}
function layerOverlay(add) {
  const l = selected();
  if (tool === 'draw' && hover && W) {
    const r = Math.max(2, brushPx() * zoom / 2);
    for (const [c, w] of [['#000', 3], ['#fff', 1.5]]) add('path', { d: `M${hover[0] - r} ${hover[1]}a${r} ${r} 0 1 0 ${2 * r} 0a${r} ${r} 0 1 0 ${-2 * r} 0`, stroke: c, 'stroke-width': w, 'stroke-opacity': 0.8 });
  }
  if (!layerTools()) return;
  if (guides.includes('v')) add('path', { d: `M${ox + W * zoom / 2} ${oy}v${H * zoom}`, stroke: '#ff6b2c', 'stroke-width': 1.5 });
  if (guides.includes('h')) add('path', { d: `M${ox} ${oy + H * zoom / 2}h${W * zoom}`, stroke: '#ff6b2c', 'stroke-width': 1.5 });
  if (!l || l.hidden) return;
  const g = grips(l), d = `M${g.corners.map(p => p.join(' ')).join('L')}ZM${g.top.join(' ')}L${g.turn.join(' ')}`;
  add('path', { d, stroke: '#000', 'stroke-width': 4, 'stroke-opacity': 0.35 });
  add('path', { d, stroke: '#fff', 'stroke-width': 2 });
  for (const [x, y] of g.corners) add('rect', { x: x - 7, y: y - 7, width: 14, height: 14, rx: 3, fill: '#fff', stroke: '#0008' });
  add('rect', { x: g.turn[0] - 8, y: g.turn[1] - 8, width: 16, height: 16, rx: 8, fill: '#ff6b2c', stroke: '#fff', 'stroke-width': 2 });
}

// ── Panels ─────────────────────────────────────────────────────────────────────
const colorRows = [];
function colorRow(parent, id, get, set) {
  const own = el('input', { type: 'color', id, 'aria-label': 'Choose any other color', title: 'Choose any other color' });
  const dots = COLORS.map(([c, name]) => { const b = el('button', { 'aria-label': name, title: name, style: `background:${c}` }); b.onclick = () => set(c); return b; });
  own.oninput = () => set(own.value, true);
  own.onchange = commit;
  parent.append(el('div', { class: 'colors', role: 'group', 'aria-label': 'Color' }, ...dots, own));
  colorRows.push(() => { const v = get(); own.value = v; dots.forEach((b, i) => b.setAttribute('aria-pressed', COLORS[i][0] === v)); });
}
const layerName = l => l.type === 'text' ? l.text.trim().replace(/\s+/g, ' ') || 'Empty text' : l.type === 'image' ? l.name : `Drawing, ${l.strokes.length} line${l.strokes.length === 1 ? '' : 's'}`;
const icon = name => {
  const s = document.createElementNS('http://www.w3.org/2000/svg', 'svg');
  s.setAttribute('class', 'i'); s.setAttribute('viewBox', '0 0 24 24'); s.append(el('path', { d: ICONS[name] }));
  return s;
};

function syncLayers() {
  const l = selected();
  if (!l) sel = null;
  const held = document.activeElement?.dataset?.key; // rebuilding the list must not lose keyboard focus
  $('layerlist').replaceChildren(...[...S.layers].reverse().map(n => {
    const name = layerName(n);
    const choose = el('button', { class: 'pick', 'aria-pressed': n.id === sel, 'data-key': `pick${n.id}` }, icon({ text: 'text', draw: 'draw', image: 'picture' }[n.type]), el('span', {}, name));
    const eye = el('button', { class: 'eye', 'aria-label': `${n.hidden ? 'Show' : 'Hide'} ${name}`, title: n.hidden ? 'Show' : 'Hide', 'data-key': `eye${n.id}` }, icon(n.hidden ? 'hidden' : 'eye'));
    choose.onclick = () => select(n.id);
    eye.onclick = () => update({ layers: S.layers.map(x => x.id === n.id ? { ...x, hidden: !x.hidden } : x) });
    return el('li', n.hidden ? { class: 'off' } : {}, choose, eye);
  }), el('li', { class: 'base' }, icon('picture'), el('span', {}, el('b', {}, 'Your photo'), el('br'), 'Always at the bottom')));
  if (held) document.querySelector(`[data-key="${held}"]`)?.focus();

  const words = l?.type === 'text';
  $('textopts').hidden = !words;
  $('textnone').hidden = words;
  $('selbox').hidden = !l || !layerTools() || (tool === 'text' && !words);
  if (words) {
    if (document.activeElement !== $('words')) $('words').value = l.text;
    for (const k of ['font', 'style', 'align']) for (const b of $$(`[data-${k}]`)) b.setAttribute('aria-pressed', b.dataset[k] === l[k]);
    for (const k of ['bold', 'italic']) $(k).setAttribute('aria-pressed', l[k]);
    $('bold').disabled = l.font === 'poster';
  }
  if (l) {
    const [cx, cy] = centerOf(l), i = S.layers.indexOf(l);
    if (document.activeElement !== $('lx')) $('lx').value = Math.round(cx);
    if (document.activeElement !== $('ly')) $('ly').value = Math.round(cy);
    $('front').disabled = i === S.layers.length - 1;
    $('back').disabled = i === 0;
  }
  for (const b of $$('[data-brush]')) b.setAttribute('aria-pressed', b.dataset.brush === brush.kind);
  $('brushnote').textContent = { pen: 'A solid line. Good for writing, arrows and circles.', marker: 'A wide, see-through line. Good for marking words.', soft: 'A line with blurry edges. Good for shading.', eraser: 'Rubs out your drawing. Your photo stays untouched.' }[brush.kind];
  $('brushcolor').hidden = brush.kind === 'eraser';
  colorRows.forEach(f => f());
}

function initLayers() {
  mainFont = fontCss('family=Instrument+Sans:wght@400;500;600;700');
  // Text
  $('addtext').onclick = $('ltext').onclick = addText;
  $('words').oninput = () => setLayer({ text: $('words').value }, true);
  $('words').onchange = commit;
  for (const [k, [name, css]] of Object.entries(FONTS)) $('fonts').append(el('button', { 'data-font': k, style: `font-family:${css}` }, name));
  for (const k of ['font', 'style', 'align']) for (const b of $$(`[data-${k}]`)) b.onclick = () => setLayer({ [k]: b.dataset[k] });
  for (const k of ['bold', 'italic']) $(k).onclick = () => setLayer({ [k]: !selected()[k] });
  colorRow($('textcolor'), 'textc', () => selected()?.color ?? '#ffffff', (color, live) => setLayer({ color }, live));

  // Brushes
  for (const b of $$('[data-brush]')) b.onclick = () => { brush.kind = b.dataset.brush; sync(); };
  slider($('brushsize'), { id: 'bsize', label: 'Size', min: 1, max: 100, def: 8, get: () => brush.size, set: v => { brush.size = v; } });
  colorRow($('brushcolor'), 'brushc', () => brush.color, color => { brush.color = color; syncLayers(); });
  $('newdraw').onclick = () => { addLayer({ type: 'draw', strokes: [] }); toast('New drawing layer added. Start drawing on the photo.'); };

  // Any selected layer. Size is a share of the photo's shorter side, so it means the same on every photo.
  const unit = () => { const l = selected(); if (!l) return 1; const b = layerBox(l); return (l.type === 'text' ? 100 : b[3] - b[1]) / Math.min(W, H) * 100; };
  slider($('selsliders'), { id: 'lsize', label: 'Size', min: 1, max: 150, def: 12, get: () => Math.round((selected()?.scale ?? 0) * unit()), set: (v, live) => shapeLayer({ scale: v / unit() }, live) });
  slider($('selsliders'), { id: 'lrot', label: 'Turn', min: -180, max: 180, get: () => Math.round((((selected()?.rot ?? 0) % 360) + 540) % 360 - 180), set: (rot, live) => shapeLayer({ rot }, live) });
  slider($('selsliders'), { id: 'lop', label: 'Visibility', hint: '100 is solid. Lower numbers let the photo show through.', min: 0, max: 100, def: 100, get: () => selected()?.opacity ?? 100, set: (opacity, live) => setLayer({ opacity }, live) });
  $('lx').onchange = $('ly').onchange = () => {
    const l = selected();
    if (!l) return;
    const [cx, cy] = centerOf(l), num = (id, old) => $(id).value === '' ? old : +$(id).value;
    setLayer({ x: l.x + num('lx', cx) - cx, y: l.y + num('ly', cy) - cy });
  };
  $('lcenter').onclick = () => { const l = selected(), [cx, cy] = centerOf(l); setLayer({ x: l.x + W / 2 - cx, y: l.y + H / 2 - cy }); };
  $('front').onclick = () => raise(1);
  $('back').onclick = () => raise(-1);
  $('copy').onclick = copyLayer;
  $('remove').onclick = removeLayer;

  // Layers
  $('ldraw').onclick = () => setTool('draw');
  $('lpicture').onclick = () => $('picfile').click();
  $('picfile').onchange = () => { addPicture($('picfile').files[0]); $('picfile').value = ''; };

  stage.addEventListener('dblclick', e => {
    if (e.target.closest('#welcome') || !layerTools()) return;
    const [x, y] = spot(e), l = layerAt(x * W, y * H);
    if (l?.type === 'text') { sel = l.id; setTool('text'); $('words').focus(); $('words').select(); }
  });
  stage.addEventListener('pointermove', e => {
    if (tool !== 'draw') return;
    const r = stage.getBoundingClientRect();
    hover = e.target.closest('#welcome') ? null : [e.clientX - r.left, e.clientY - r.top];
    overlay();
  });
  stage.addEventListener('pointerleave', () => { hover = null; overlay(); });
}

// Returns an action for a key, or undefined. Arrow keys move the layer live and save one undo step on release.
function layerKey(e, k) {
  if (k === ' ' && !e.target.closest('button,input')) return () => { spaceHeld = true; stage.classList.remove('pick'); };
  if (tool === 'draw' && (k === '[' || k === ']')) return () => { brush.size = clamp(brush.size + (k === ']' ? 2 : -2), 1, 100); sync(); overlay(); };
  const l = selected();
  if (!l || !layerTools() || e.target.matches('input')) return undefined;
  if (k === 'delete' || k === 'backspace') return removeLayer;
  if (k === 'escape') return () => select(null);
  const way = { arrowleft: [-1, 0], arrowright: [1, 0], arrowup: [0, -1], arrowdown: [0, 1] }[k];
  if (!way) return undefined;
  const n = e.shiftKey ? 10 : 1;
  return () => setLayer({ x: l.x + way[0] * n, y: l.y + way[1] * n }, true);
}
addEventListener('keyup', e => {
  if (e.key === ' ' && spaceHeld) { spaceHeld = false; stage.classList.toggle('pick', cursorPick()); }
  if (e.key.startsWith('Arrow') && layerTools() && sel !== null && !e.target.matches('input,textarea')) commit();
});
