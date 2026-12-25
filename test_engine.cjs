// Run with: node test_engine.cjs
const assert = require('assert');
const E = require('./public/engine.js');

// 100×80 light paper with two dark blocks.
const w = 100, h = 80, d = new Uint8ClampedArray(w * h * 4);
const inside = (x, y) => (x >= 10 && x < 40 && y >= 10 && y < 40) || (x >= 60 && x < 90 && y >= 30 && y < 70);
for (let y = 0; y < h; y++) for (let x = 0; x < w; x++) d.set(inside(x, y) ? [150, 40, 30, 255] : [230, 225, 215, 255], (y * w + x) * 4);
const img = { w, h, s: 1, d };
const px = (im, x, y) => [...im.d.slice((y * w + x) * 4, (y * w + x) * 4 + 4)];

// Expected values come from the formulas in the original Python app.
assert.deepEqual(px(E.effect(img, { id: 'warm' }), 0, 0), [255, 235, 195, 255]);
assert.deepEqual(px(E.effect(img, { id: 'sepia' }), 20, 20), [95, 84, 66, 255]);
assert.deepEqual(E.effect(img, { id: 'invert', strength: 0 }).d, d);
assert.deepEqual(px(E.effect(img, { id: 'binary' }), 20, 20), [0, 0, 0, 255]);
assert.deepEqual(E.effect(img, { id: 'custom', k: [0, 0, 0, 0, 1, 0, 0, 0, 0] }).d, d);
assert.deepEqual(px(E.effect(img, { id: 'smooth', size: 5 }), 50, 5), [230, 225, 215, 255]);
assert.equal(E.adjust(img, { brightness: 0, contrast: 0, exposure: 0, saturation: 0, highlights: 0 }), img);
assert.deepEqual(px(E.adjust(img, { brightness: -100, contrast: 0, exposure: 0, saturation: 0, highlights: 0 }), 0, 0), [0, 0, 0, 255]);

const cut = E.cutout(img, { tol: 0, fill: 'none' });
assert.equal(px(cut, 2, 2)[3], 0);
assert.deepEqual(px(cut, 25, 25), [150, 40, 30, 255]);

assert.deepEqual(E.detect(img).map(b => [b.x, b.y, b.w, b.h, b.area]), [[10, 10, 29, 29, 900], [60, 30, 29, 39, 1200]]);
assert.equal(E.paintObjects(img, { x: 0, y: 0, w: 1, h: 1 }).count, 2);
assert.equal(E.paintObjects(img, { x: 0, y: 0, w: 0.5, h: 1 }).count, 1);

const small = E.shrink(img, 50);
assert.deepEqual([small.w, small.h, small.s], [50, 40, 0.5]);
assert.equal(E.stats(img).rgb[0].reduce((a, b) => a + b), w * h);

// Crop, turn and flip on a 3x2 picture whose pixels are numbered 1 to 6.
const six = { w: 3, h: 2, s: 1, d: new Uint8ClampedArray(new Uint32Array([1, 2, 3, 4, 5, 6]).buffer) };
const moved = op => { const r = E.rearrange(six, op); return [r.w, r.h, ...new Uint32Array(r.d.buffer)]; };
assert.deepEqual(moved({ t: 'turn', deg: 90 }), [2, 3, 4, 1, 5, 2, 6, 3]);
assert.deepEqual(moved({ t: 'turn', deg: -90 }), [2, 3, 3, 6, 2, 5, 1, 4]);
assert.deepEqual(moved({ t: 'flip', v: false }), [3, 2, 3, 2, 1, 6, 5, 4]);
assert.deepEqual(moved({ t: 'flip', v: true }), [3, 2, 4, 5, 6, 1, 2, 3]);
assert.deepEqual(moved({ t: 'crop', x: 1 / 3, y: 0.5, w: 2 / 3, h: 0.5 }), [2, 1, 5, 6]);

// Layers keep their place on the photo when it is cropped, turned or flipped.
const l = { type: 'draw', x: 20, y: 10, rot: 0, strokes: [{ pts: [1, 2] }] }, at = o => [o.x, o.y, o.rot].map(v => Math.round(v * 1e6) / 1e6 + 0);
assert.deepEqual(at(E.follow(l, { t: 'crop', x: 0.1, y: 0.1, w: 0.5, h: 0.5 }, [100, 80])), [10, 2, 0]);
assert.deepEqual(at(E.follow(l, { t: 'turn', deg: 90 }, [100, 80])), [70, 20, 90]);
assert.deepEqual(at(E.follow(l, { t: 'flip', v: false }, [100, 80])), [80, 10, 0]);
assert.deepEqual(E.follow(l, { t: 'flip', v: false }, [100, 80]).strokes[0].pts, [-1, 2]);
assert.deepEqual(E.follow(l, { t: 'flip', v: true }, [100, 80]).strokes[0].pts, [1, -2]);
const tilted = E.sizeAfter([100, 80], { t: 'rotate', deg: 17 });
assert.deepEqual(at(E.spin(E.spin(l, 17, [100, 80], tilted), -17, tilted, [100, 80])), [20, 10, 0]);
console.log('engine ok');
