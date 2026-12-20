// mobé avatar generator — avatar(seed, { style }) -> SVG. Plain JS, no dependencies, deterministic.
// Works as a classic <script> (window.MobeAvatar) and in Node (require('./avatar.js')).
//
// Two random streams per seed:
//   body stream  rng(seed[#k])         — cells, colour, bud, eye geometry, face anchor. Shared by every face style,
//                                         so the same seed shows the same body (and the same eyes) in every style.
//   face stream  rng(seed|style[#k])   — the style's own face parameters.
// Body cell concept: 1–4 metaball cells grown from one main cell by
//   divide — a daughter cell that buds off and stays fused (mitosis caught half-way)
//   fuse   — a cell that overlaps a lot and merges into one rounder/longer mass
//   link   — a small bud-cell joined by a soft neck (like mobé's arms)
// A body that breaks a body rule re-rolls the body (seed#1, seed#2 …); a face that breaks its style's rules re-rolls
// only the face (seed|style#1 …). Invariants in every style: a cell body, two vertical slit eyes, readable at 32px.
(function (root) {
  'use strict';
  // ---------- deterministic randomness ----------
  function hash(str) { // xmur3
    let h = 1779033703 ^ str.length;
    for (let i = 0; i < str.length; i++) { h = Math.imul(h ^ str.charCodeAt(i), 3432918353); h = (h << 13) | (h >>> 19); }
    h = Math.imul(h ^ (h >>> 16), 2246822507); h = Math.imul(h ^ (h >>> 13), 3266489909);
    return (h ^= h >>> 16) >>> 0;
  }
  function rng(seed) { // mulberry32
    let a = hash(String(seed));
    return function () { a |= 0; a = (a + 0x6D2B79F5) | 0; let t = Math.imul(a ^ (a >>> 15), 1 | a); t = (t + Math.imul(t ^ (t >>> 7), 61 | t)) ^ t; return ((t ^ (t >>> 14)) >>> 0) / 4294967296; };
  }
  const lerp = (a, b, t) => a + (b - a) * t;

  // ---------- palette (tokens.css --cell-* bodies and buds) ----------
  const COLORS = [
    { id: 'sage', hex: '#A9C45B', token: '--cell-cream-deep-green-body' }, { id: 'pine', hex: '#1E6F54', token: '--cell-pine-green-body' },
    { id: 'leaf', hex: '#76D65B', token: '--cell-pine-green-bud' },        { id: 'sky', hex: '#8FC4EA', token: '--cell-white-navy-body' },
    { id: 'cobalt', hex: '#2456FF', token: '--cell-cobalt-body' },         { id: 'lavender', hex: '#8B6BF6', token: '--cell-misty-lavender-body' },
    { id: 'orchid', hex: '#B786FF', token: '--cell-misty-lavender-bud' },  { id: 'coral', hex: '#F2444A', token: '--cell-coral-body' },
    { id: 'peach', hex: '#FF8C75', token: '--cell-coral-bud' },            { id: 'ocher', hex: '#F4B925', token: '--cell-warm-ocher-body' },
    { id: 'amber', hex: '#C77F0B', token: '--cell-warm-ocher-body-deep' }, { id: 'charcoal', hex: '#72777D', token: '--cell-charcoal-body' },
  ];
  // Brand palettes (一一's review: 2–3 brand hues + soft gradients instead of 12 unrelated colours). Each hue is a 2-stop
  // gradient light → deep, desaturated from the mascot / --cell-* tokens named in `src`. Agents vary by tone and angle.
  const PALETTES = {
    moss:  { zh: '苔绿双色', en: 'two greens from the mascot', hues: [
      { id: 'moss', c0: '#8DB89A', c1: '#3E7A62', src: '--cell-pine-green-body #1E6F54' },
      { id: 'sage', c0: '#CFD9A2', c1: '#8FA563', src: '--cell-cream-deep-green-body #A9C45B' } ] },
    mist:  { zh: '苔绿 + 雾蓝', en: 'mascot green + misty blue', hues: [
      { id: 'moss', c0: '#8DB89A', c1: '#3E7A62', src: '--cell-pine-green-body #1E6F54' },
      { id: 'sage', c0: '#CFD9A2', c1: '#8FA563', src: '--cell-cream-deep-green-body #A9C45B' },
      { id: 'mist', c0: '#A9C3DF', c1: '#52729F', src: '--cell-white-navy-body #8FC4EA · --cell-cobalt-body #2456FF' } ] },
    dusk:  { zh: '苔绿 + 雾紫 + 陶土', en: 'mascot green + dusk violet + clay', hues: [
      { id: 'moss', c0: '#8DB89A', c1: '#3E7A62', src: '--cell-pine-green-body #1E6F54' },
      { id: 'dusk', c0: '#BDB4E0', c1: '#6E64A8', src: '--cell-misty-lavender-body #8B6BF6' },
      { id: 'clay', c0: '#E8C1A8', c1: '#B07A5E', src: '--cell-coral-bud #FF8C75' } ] },
  };
  // Brand form set: four named archetypes (mirrored left/right), narrow jitter. Cells in units of the main radius.
  const FORMS = {
    egg:    { zh: '竖卵', cells: [[0, 0, 1], [0, 0.66, 1.1]] },
    pebble: { zh: '卵石', cells: [[-0.32, 0, 1], [0.36, 0.06, 0.95]] },
    divide: { zh: '分裂', cells: [[0, 0, 1], [0.86, 0.66, 0.62]] },
    link:   { zh: '牵手', cells: [[0, 0, 1], [0, 0.5, 0.98], [-1.12, 0.78, 0.36]] },
  };
  const PLATE = '#F7F5EC', PLATE_EYE = '#1F2F25';
  function mix(a, b, k) {
    const p = (h) => [1, 3, 5].map((i) => parseInt(h.slice(i, i + 2), 16)), x = p(a), y = p(b);
    return '#' + x.map((v, i) => Math.round(v + (y[i] - v) * k).toString(16).padStart(2, '0')).join('').toUpperCase();
  }

  // ---------- metaball field + outline ----------
  const K = 1.55, T = Math.pow(1 - 1 / (K * K), 3); // Wyvill kernel; an isolated cell's contour sits exactly at r
  function field(cells, x, y) {
    let v = 0;
    for (const c of cells) { const R = c.r * K, d2 = (x - c.x) ** 2 + (y - c.y) ** 2; if (d2 < R * R) { const t = 1 - d2 / (R * R); v += t * t * t; } }
    return v - T;
  }
  function outline(cells, step = 0.5) {
    const N = Math.round(100 / step) + 1, g = new Float64Array(N * N);
    for (let j = 0; j < N; j++) for (let i = 0; i < N; i++) g[j * N + i] = field(cells, i * step, j * step);
    const segs = [], P = (i, j) => [i * step, j * step];
    const cross = (a, b, va, vb) => { const t = va / (va - vb); return [a[0] + (b[0] - a[0]) * t, a[1] + (b[1] - a[1]) * t]; };
    for (let j = 0; j < N - 1; j++) for (let i = 0; i < N - 1; i++) {
      const v = [g[j * N + i], g[j * N + i + 1], g[(j + 1) * N + i + 1], g[(j + 1) * N + i]], p = [P(i, j), P(i + 1, j), P(i + 1, j + 1), P(i, j + 1)], e = [];
      for (let k = 0; k < 4; k++) { const a = k, b = (k + 1) % 4; if ((v[a] > 0) !== (v[b] > 0)) e.push(cross(p[a], p[b], v[a], v[b])); }
      if (e.length === 2) segs.push([e[0], e[1]]); else if (e.length === 4) { segs.push([e[0], e[1]]); segs.push([e[2], e[3]]); }
    }
    const key = (q) => q[0].toFixed(4) + ',' + q[1].toFixed(4), adj = new Map();
    for (const [a, b] of segs) for (const [x, y] of [[a, b], [b, a]]) { const k = key(x); if (!adj.has(k)) adj.set(k, []); adj.get(k).push(y); }
    const seen = new Set(), loops = [];
    for (const [a] of segs) {
      if (seen.has(key(a))) continue;
      const loop = [a]; seen.add(key(a)); let cur = a, prev = null;
      for (;;) { const nb = adj.get(key(cur)).find((q) => !seen.has(key(q)) && (!prev || key(q) !== key(prev))); if (!nb) break; seen.add(key(nb)); loop.push(nb); prev = cur; cur = nb; }
      if (loop.length > 8) loops.push(loop);
    }
    return loops.map((l) => smooth(simplify(l, 0.12))).join(' ');
  }
  function simplify(pts, eps) {
    const rdp = (a) => {
      if (a.length < 3) return a;
      const [x1, y1] = a[0], [x2, y2] = a[a.length - 1]; let dm = 0, im = 0;
      for (let i = 1; i < a.length - 1; i++) { const [x, y] = a[i], d = Math.abs((y2 - y1) * x - (x2 - x1) * y + x2 * y1 - y2 * x1) / Math.hypot(x2 - x1, y2 - y1 || 1e-9); if (d > dm) { dm = d; im = i; } }
      return dm > eps ? [...rdp(a.slice(0, im + 1)).slice(0, -1), ...rdp(a.slice(im))] : [a[0], a[a.length - 1]];
    };
    const h = Math.floor(pts.length / 2);
    return [...rdp(pts.slice(0, h + 1)).slice(0, -1), ...rdp([...pts.slice(h), pts[0]]).slice(0, -1)];
  }
  function smooth(p) {
    const n = p.length, f = (v) => +v.toFixed(2); let d = `M${f(p[0][0])},${f(p[0][1])}`;
    for (let i = 0; i < n; i++) {
      const p0 = p[(i - 1 + n) % n], p1 = p[i], p2 = p[(i + 1) % n], p3 = p[(i + 2) % n];
      d += `C${f(p1[0] + (p2[0] - p0[0]) / 6)},${f(p1[1] + (p2[1] - p0[1]) / 6)} ${f(p2[0] - (p3[0] - p1[0]) / 6)},${f(p2[1] - (p3[1] - p1[1]) / 6)} ${f(p2[0])},${f(p2[1])}`;
    }
    return d + 'Z';
  }

  // ---------- 1. grow a body from cells ----------
  function grow(r) {
    const R0 = lerp(24, 30, r()), cells = [{ x: 0, y: 0, r: R0, op: 'main' }];
    const u = r(), extra = u < 0.06 ? 0 : u < 0.44 ? 1 : u < 0.78 ? 2 : 3;
    for (let k = 0; k < extra; k++) {
      const parent = r() < 0.6 ? cells[0] : cells[Math.floor(r() * cells.length)];
      // 0° = right, 90° = down (screen). The top (270°) is kept free for the plate and bud; linked small cells stay
      // in the lower/side band, because small cells up top read as ears or antennae.
      const w0 = r(), op = w0 < 0.42 ? 'divide' : w0 < 0.66 ? 'fuse' : 'link';
      const th = ((op === 'link' ? lerp(-25, 205, r()) : lerp(-65, 245, r())) * Math.PI) / 180;
      let cr, d;
      if (op === 'divide') { cr = parent.r * lerp(0.58, 0.95, r()); d = (parent.r + cr) * lerp(0.5, 0.82, r()); }
      else if (op === 'fuse') { cr = parent.r * lerp(0.7, 1.0, r()); d = (parent.r + cr) * lerp(0.22, 0.45, r()); }
      else { cr = parent.r * lerp(0.26, 0.46, r()); d = parent.r + cr * lerp(0.2, 1.35, r()); }
      cells.push({ x: parent.x + Math.cos(th) * d, y: parent.y + Math.sin(th) * d, r: cr, op });
    }
    return cells;
  }
  function normalise(cells) { // longest side 76, centred at (50,58): leaves room for the bud above
    let x0 = 1e9, y0 = 1e9, x1 = -1e9, y1 = -1e9;
    for (const c of cells) { x0 = Math.min(x0, c.x - c.r); y0 = Math.min(y0, c.y - c.r); x1 = Math.max(x1, c.x + c.r); y1 = Math.max(y1, c.y + c.r); }
    const k = 76 / Math.max(x1 - x0, y1 - y0), cx = (x0 + x1) / 2, cy = (y0 + y1) / 2;
    return cells.map((c) => ({ ...c, x: 50 + (c.x - cx) * k, y: 58 + (c.y - cy) * k, r: c.r * k }));
  }

  // ---------- raster helpers for the checks (1-unit grid = 100×100) ----------
  function mask(cells) { const m = new Uint8Array(10000); for (let j = 0; j < 100; j++) for (let i = 0; i < 100; i++) m[j * 100 + i] = field(cells, i + 0.5, j + 0.5) > 0 ? 1 : 0; return m; }
  function components(m, val) { // 4-connected components of pixels == val; returns count and whether any touches the border
    const lab = new Int32Array(10000), out = []; let n = 0;
    for (let s = 0; s < 10000; s++) {
      if (m[s] !== val || lab[s]) continue; n++; let border = false, size = 0; const st = [s]; lab[s] = n;
      while (st.length) { const p = st.pop(), x = p % 100, y = (p / 100) | 0; size++; if (x === 0 || y === 0 || x === 99 || y === 99) border = true;
        for (const q of [x > 0 && p - 1, x < 99 && p + 1, y > 0 && p - 100, y < 99 && p + 100]) if (q !== false && m[q] === val && !lab[q]) { lab[q] = n; st.push(q); } }
      out.push({ size, border });
    }
    return out;
  }
  function erode(m, rad) { const o = new Uint8Array(10000), r2 = rad * rad;
    for (let j = 0; j < 100; j++) for (let i = 0; i < 100; i++) { if (!m[j * 100 + i]) continue; let ok = 1;
      for (let dy = -Math.ceil(rad); dy <= Math.ceil(rad) && ok; dy++) for (let dx = -Math.ceil(rad); dx <= Math.ceil(rad); dx++) { if (dx * dx + dy * dy > r2) continue; const x = i + dx, y = j + dy; if (x < 0 || y < 0 || x > 99 || y > 99 || !m[y * 100 + x]) { ok = 0; break; } }
      o[j * 100 + i] = ok; }
    return o; }
  function hullArea(m) { const pts = []; for (let j = 0; j < 100; j++) for (let i = 0; i < 100; i++) if (m[j * 100 + i]) pts.push([i, j], [i + 1, j], [i, j + 1], [i + 1, j + 1]);
    pts.sort((a, b) => a[0] - b[0] || a[1] - b[1]); const cr = (o, a, b) => (a[0] - o[0]) * (b[1] - o[1]) - (a[1] - o[1]) * (b[0] - o[0]);
    const lo = [], up = []; for (const p of pts) { while (lo.length > 1 && cr(lo[lo.length - 2], lo[lo.length - 1], p) <= 0) lo.pop(); lo.push(p); }
    for (let i = pts.length - 1; i >= 0; i--) { const p = pts[i]; while (up.length > 1 && cr(up[up.length - 2], up[up.length - 1], p) <= 0) up.pop(); up.push(p); }
    const h = lo.slice(0, -1).concat(up.slice(0, -1)); let a = 0; for (let i = 0; i < h.length; i++) { const [x1, y1] = h[i], [x2, y2] = h[(i + 1) % h.length]; a += x1 * y2 - x2 * y1; } return Math.abs(a) / 2; }


  // ---------- face geometry shared by the styles ----------
  const TINTS = ['#F7F5EC', '#FBF8EE', '#FAEBDD', '#F6EFDD']; // cream, ivory, pale apricot, warm cream (narrow warm range)
  const EYE_DARK = '#1F2F25', EYE_LIGHT = '#FBFAF4', MEMBRANE = 4;
  function lum(hex) { return [1, 3, 5].map((i) => parseInt(hex.slice(i, i + 2), 16) / 255).map((v) => (v <= 0.03928 ? v / 12.92 : ((v + 0.055) / 1.055) ** 2.4)).reduce((a, v, i) => a + v * [0.2126, 0.7152, 0.0722][i], 0); }
  function contrast(a, b) { const [x, y] = [lum(a), lum(b)].sort((p, q) => q - p); return (x + 0.05) / (y + 0.05); }
  const eyeOn = (under) => (contrast(EYE_DARK, under) >= contrast(EYE_LIGHT, under) ? EYE_DARK : EYE_LIGHT);
  const f2 = (v) => v.toFixed(2);
  function rotAbout(cx, cy, deg, x, y) { const a = (deg * Math.PI) / 180, c = Math.cos(a), s = Math.sin(a); return [cx + x * c - y * s, cy + x * s + y * c]; }
  function shapePts(f, n = 96) { // superellipse / bean / split outline in face-local coords, rotated and placed
    const pts = [];
    for (let i = 0; i < n; i++) {
      const t = (i / n) * 2 * Math.PI, c = Math.cos(t), s = Math.sin(t); let x, y;
      if (f.kind === 'split') { let best = 0; // ray from the centre to the union of two ellipses at (±L, 0)
        for (const x0 of [-f.L, f.L]) { const A = (c / f.la) ** 2 + (s / f.b) ** 2, B = (-2 * x0 * c) / f.la ** 2, C = (x0 / f.la) ** 2 - 1, D = B * B - 4 * A * C; if (D >= 0) best = Math.max(best, (-B + Math.sqrt(D)) / (2 * A)); }
        x = c * best; y = s * best;
      } else { const n2 = { band: 5.5, oval: 2, rrect: 3.4, bean: 2.3, round: 2 }[f.kind];
        x = f.a * Math.sign(c) * Math.abs(c) ** (2 / n2); y = f.b * Math.sign(s) * Math.abs(s) ** (2 / n2);
        if (f.kind === 'bean' && y < 0) y += f.dent * Math.exp(-((x / (0.38 * f.a)) ** 2)); }
      pts.push(rotAbout(f.cx, f.cy, f.tilt, x, y));
    }
    return pts;
  }
  const ptsPath = (pts) => 'M' + pts.map((q) => f2(q[0]) + ',' + f2(q[1])).join('L') + 'Z';
  function inPoly(pts, x, y) { let o = false; for (let i = 0, j = pts.length - 1; i < pts.length; j = i++) { const [xi, yi] = pts[i], [xj, yj] = pts[j]; if ((yi > y) !== (yj > y) && x < ((xj - xi) * (y - yi)) / (yj - yi) + xi) o = !o; } return o; }
  function insideBody(cells, pts, margin) { for (const [x, y] of pts) for (let k = 0; k < 12; k++) { const a = (k / 12) * 2 * Math.PI; if (field(cells, x + Math.cos(a) * margin, y + Math.sin(a) * margin) <= 0) return false; } return true; }
  function circ(x, y, r, n) { const o = []; for (let i = 0; i < n; i++) { const a = (i / n) * 2 * Math.PI; o.push([x + Math.cos(a) * r, y + Math.sin(a) * r]); } return o; }
  function eyeSpots(B, over) { // two slits either side of the anchor, rotated with the body's lean; probes = outline + 2.5 margin
    const e = B.eye, A = B.anchor;
    return [-1, 1].map((k, i) => { const o = (over && over[i]) || {}, lx = k * e.gap + (o.dx || 0), ly = o.dy || 0;
      const [x, y] = rotAbout(A.cx, A.cy, A.tilt, lx, ly), m = 2.5, hh = e.h / 2, hw = e.w / 2;
      const probe = [[0, -hh - m], [0, hh + m], [-hw - m, -hh + hw], [hw + m, -hh + hw], [-hw - m, hh - hw], [hw + m, hh - hw]].map(([dx, dy]) => rotAbout(A.cx, A.cy, A.tilt, lx + dx, ly + dy));
      return { x, y, probe }; }); }
  function drawEyes(B, spots, color, lidColor) { // vertical slits; 'half' = lowered lid (flat top), 'wink' = right eye only
    const e = B.eye;
    return spots.map((sp, i) => { const tr = `rotate(${B.anchor.tilt.toFixed(1)} ${f2(sp.x)} ${f2(sp.y)})`, half = e.lid === 'half' || (e.lid === 'wink' && i === 1);
      if (B.paint && half) { const x0 = sp.x - e.w / 2, x1 = sp.x + e.w / 2, yt = sp.y - e.h / 2 + e.h * 0.45, yb = sp.y + e.h / 2 - e.w / 2;
        return `<path d="M${f2(x0)},${f2(yt)}H${f2(x1)}V${f2(yb)}A${f2(e.w / 2)},${f2(e.w / 2)} 0 0 1 ${f2(x0)},${f2(yb)}Z" fill="${color}" transform="${tr}"/>`; }
      return `<rect x="${f2(sp.x - e.w / 2)}" y="${f2(sp.y - e.h / 2)}" width="${f2(e.w)}" height="${f2(e.h)}" rx="${f2(e.w / 2)}" fill="${color}" transform="${tr}"/>`
        + (half ? `<rect x="${f2(sp.x - e.w / 2 - 0.6)}" y="${f2(sp.y - e.h / 2 - 0.6)}" width="${f2(e.w + 1.2)}" height="${f2(e.h * 0.45 + 0.6)}" fill="${lidColor}" transform="${tr}"/>` : ''); }).join(''); }
  function paintAt(B, x, y) { const P = B.paint, [x0, y0, x1, y1] = B.stats.box, a = (P.ang * Math.PI) / 180, u = (x - x0) / (x1 - x0) - 0.5, v = (y - y0) / (y1 - y0) - 0.5;
    return mix(P.c0, P.c1, Math.max(0, Math.min(1, 0.5 + u * Math.cos(a) + v * Math.sin(a)))); } // matches the objectBoundingBox gradient
  const underEyes = (B) => (B.paint ? eyeSpots(B).flatMap((sp) => [-1, 1].map((k) => paintAt(B, sp.x, sp.y + (k * B.eye.h) / 2))) : [B.color.hex]);
  const eyeColor = (B) => { const u = underEyes(B); return Math.min(...u.map((c) => contrast(EYE_DARK, c))) >= Math.min(...u.map((c) => contrast(EYE_LIGHT, c))) ? EYE_DARK : EYE_LIGHT; };
  const eyeOK = (B) => { const c = eyeColor(B); return underEyes(B).every((u) => contrast(c, u) >= 3); };
  function tintFrom(r) { const a = TINTS[Math.floor(r() * 4)], b = TINTS[Math.floor(r() * 4)]; return mix(a, b, r()); }

  const RULES = {
    // body rules (re-roll the body; apply to every style)
    split:   '细胞没连上：24px 会看成两个东西',
    hole:    '中间有洞：像甜甜圈或张开的嘴',
    speck:   '小细胞太小：24px 不到 2 像素，像噪点',
    neck:    '颈部太细：24px 时会断开',
    long:    '太长：像豆荚或毛毛虫',
    sparse:  '太散：像花或爪印',
    round:   '太圆：光滑圆球加芽像苹果或炸弹，看不出细胞',
    notch:   '顶部凹口：像心形或一对耳朵',
    face:    '身体里放不下一张脸（两只眼睛加四周 4 单位的膜）',
    low:     '脸的位置太低：五官像长在肚子上',
    // face rules (re-roll only that style's face)
    plate:   '脸盘放不进身体（四周至少留 4 单位的膜）',
    mask:    '脸盘只剩一条细带：像蒙面侠的眼罩',
    goggles: '两只眼睛各被一圈包住：像护目镜或眼镜',
    mouth:   '奶油色大部分在眼睛下面：像一张张开的嘴',
    crowd:   '脸盘太满：像头盔，看不出身体',
    eyes:    '眼睛和下面的颜色对比不足 3:1',
  };
  function fail(c, why) { c.ok = false; c.reason = why; c.why = RULES[why]; return c; }

  // ---------- body candidate (body stream) ----------
  function growForm(r) { // brand mode: pick one of FORMS, mirror, jitter each cell ±6% (no free growth)
    const ids = Object.keys(FORMS), form = ids[Math.floor(r() * ids.length)], mir = r() < 0.5 ? -1 : 1, R0 = lerp(25, 29, r());
    const cells = FORMS[form].cells.map(([x, y, k], i) => ({ x: mir * x * R0 * lerp(0.94, 1.06, r()), y: y * R0 * lerp(0.94, 1.06, r()), r: k * R0 * lerp(0.95, 1.05, r()), op: i ? 'form' : 'main' }));
    return { form, cells };
  }
  function bodyCandidate(seedStr, brand) {
    const r = rng(brand ? seedStr + '~brand' : seedStr), gf = brand ? growForm(r) : null, cells = normalise(brand ? gf.cells : grow(r)), main = cells[0];
    const eye = { w: lerp(7.4, 8.8, r()), h: lerp(14.5, 17, r()), gap: lerp(7.8, 10.2, r()) };
    const lu = r(); eye.lid = lu < 0.8 ? 'open' : lu < 0.92 ? 'half' : 'wink';
    if (brand) eye.lid = lu < 0.88 ? 'open' : 'half'; // brand mode: fewer variants (no wink)
    const bud = { ang: lerp(12, 48, r()), len: lerp(9, 12.5, r()), leaf: r() < 0.7 }; // tilted like the mascot's leaf, never upright (ear)
    const cu = r(), color = COLORS[Math.floor(cu * COLORS.length)], ay = lerp(0.02, 0.24, r());
    const m = mask(cells); let area = 0, sx = 0, sy = 0, x0 = 99, x1 = 0, y0 = 99, y1 = 0;
    for (let j = 0; j < 100; j++) for (let i = 0; i < 100; i++) if (m[j * 100 + i]) { area++; sx += i + 0.5; sy += j + 0.5; x0 = Math.min(x0, i); x1 = Math.max(x1, i); y0 = Math.min(y0, j); y1 = Math.max(y1, j); }
    const gx = sx / area, gy = sy / area;
    const anchor = { cx: main.x, cy: main.y - main.r * ay, tilt: Math.max(-8, Math.min(8, (gx - main.x) * 0.45)) }; // face leans with the body
    const B = { seed: seedStr, cells, eye, bud, color, cu, form: gf ? gf.form : null, anchor, stats: { area, gx, gy, m, box: [x0, y0, x1 + 1, y1 + 1] }, reason: null };
    if (components(m, 1).length > 1) return fail(B, 'split');
    if (components(m, 0).some((q) => !q.border)) return fail(B, 'hole');
    if (cells.some((q) => q.r < 6.5)) return fail(B, 'speck');
    if (components(erode(m, 3.2), 1).length > 1) return fail(B, 'neck');
    const w = x1 - x0 + 1, h = y1 - y0 + 1;
    if (Math.max(w, h) / Math.min(w, h) > 1.5) return fail(B, 'long');
    const solid = area / hullArea(m);
    if (solid < 0.8) return fail(B, 'sparse');
    if (solid > 0.975 && Math.max(w, h) / Math.min(w, h) < 1.15) return fail(B, 'round');
    { const top = (x) => { for (let j = 0; j < 100; j++) if (m[j * 100 + x]) return j; return 100; };
      const ex = Math.round(anchor.cx); let valley = 0; for (let x = ex - 6; x <= ex + 6; x++) valley = Math.max(valley, top(x));
      let L = 100, R = 100; for (let x = x0; x < ex - 8; x++) L = Math.min(L, top(x)); for (let x = ex + 9; x <= x1; x++) R = Math.min(R, top(x));
      if (L < valley - 5 && R < valley - 5) return fail(B, 'notch'); }
    const zone = shapePts({ kind: 'rrect', a: eye.gap + eye.w / 2 + 3, b: eye.h / 2 + 3, cx: anchor.cx, cy: anchor.cy, tilt: anchor.tilt }, 48);
    if (!insideBody(cells, zone, MEMBRANE)) return fail(B, 'face');
    if (anchor.cy > gy + 3) return fail(B, 'low');
    B.ok = true; return B;
  }

  // ---------- face styles: { zh, en, face(B, r) -> face | { fail }, draw(B, face, ctx) -> parts } ----------
  function fitPlate(B, f) { // shrink width (or lobes) first, then height, down to what the eyes need
    const spots = eyeSpots(B), ok = (g) => { const pts = shapePts(g, 72); return insideBody(B.cells, pts, MEMBRANE) && spots.every((sp) => sp.probe.every(([x, y]) => inPoly(pts, x, y))); };
    const g = { ...f }, A = B.anchor;
    for (let k = 0; k < 60 && !ok(g); k++) {
      if (k % 2 === 0 && (g.kind !== 'round')) { g.cx += (A.cx - g.cx) * 0.3; g.cy += (A.cy - g.cy) * 0.3; } // drift back over the eyes while shrinking
      if (g.kind !== 'split' && g.a > B.eye.gap + B.eye.w / 2 + 3) g.a -= 0.8;
      else if (g.kind === 'split' && g.la > B.eye.w / 2 + 3) g.la -= 0.5;
      else if (g.b > B.eye.h / 2 + 2.6) g.b -= 0.5; else break; }
    return ok(g) ? g : null;
  }
  function plateFace(B, r, kinds) {
    const kind = kinds[Math.floor(r() * kinds.length)], A = B.anchor;
    const SZ = { band: [[30, 40], [10.5, 15.5]], oval: [[21, 28], [14.5, 19]], rrect: [[24, 32], [12.5, 16]], bean: [[24, 32], [14, 18]], split: [[0, 0], [12.5, 16.5]] }[kind];
    const f = { kind, a: lerp(SZ[0][0], SZ[0][1], r()), b: lerp(SZ[1][0], SZ[1][1], r()), la: lerp(8.5, 15, r()), L: B.eye.gap, dent: lerp(2.5, 4.5, r()), tint: tintFrom(r), tilt: A.tilt };
    [f.cx, f.cy] = rotAbout(A.cx, A.cy, A.tilt, lerp(-1.5, 1.5, r()), -lerp(-5, 3, r())); // plate slides a little around the eyes
    return f;
  }
  function plateRules(B, g) {
    const { m, area } = B.stats, e = B.eye, pts = shapePts(g, 72);
    if (g.kind === 'band') { let rowW = 0; const cyR = Math.round(g.cy); for (let i = 0; i < 100; i++) if (m[cyR * 100 + i]) rowW++;
      let fx0 = 1e9, fx1 = -1e9; for (const [x] of pts) { fx0 = Math.min(fx0, x); fx1 = Math.max(fx1, x); }
      if (2 * g.b < e.h + 7 && fx1 - fx0 > 0.8 * rowW) return 'mask'; }
    if ((g.kind === 'split' && g.la < 1.155 * g.L) || (g.kind === 'oval' && g.a < e.gap + e.w / 2 + 5.5 && g.b < e.h / 2 + 4.5)) return 'goggles';
    const eyeY = B.anchor.cy; let top = 1e9, bot = -1e9; for (const [, y] of pts) { top = Math.min(top, y); bot = Math.max(bot, y); }
    if (bot - (eyeY + e.h / 2) > (eyeY - e.h / 2 - top) + 9) return 'mouth';
    let pa = 0; for (let j = 0; j < 100; j++) for (let i = 0; i < 100; i++) if (inPoly(pts, i + 0.5, j + 0.5)) pa++;
    let below = 0; for (let j = Math.ceil(bot); j < 100 && m[j * 100 + Math.round(g.cx)]; j++) below++;
    if (area - pa < 1.6 * pa || below < 8) return 'crowd';
    return null;
  }
  function mitosisSpots(B, g) { return eyeSpots(B, [{ dx: -g.push, dy: g.lift / 2 }, { dx: g.push, dy: -g.lift / 2 }]); }
  function mitosisLobes(B, g) { const A = B.anchor, sp = mitosisSpots(B, g);
    return [...sp.map((p) => ({ kind: 'oval', a: g.rx, b: g.ry, cx: p.x, cy: p.y, tilt: A.tilt })), { kind: 'oval', a: B.eye.gap + g.push, b: g.ry * g.neck, cx: A.cx, cy: A.cy, tilt: A.tilt }]; }
  function mitosisPts(B, g) { return mitosisLobes(B, g).flatMap((q) => shapePts(q, 36)); }
  const STYLES = {
    plate: { zh: '奶油脸盘', en: 'cream plate: band / oval / rounded-rect / bean / split',
      face(B, r) { const g = fitPlate(B, plateFace(B, r, B.paint ? ['band', 'oval'] : ['band', 'oval', 'rrect', 'bean', 'split'])); if (!g) return { fail: 'plate' }; const why = plateRules(B, g); return why ? { fail: why, face: g } : g; },
      draw(B, g) { return { over: `<path d="${ptsPath(shapePts(g))}" fill="${g.tint}"/>` + drawEyes(B, eyeSpots(B), EYE_DARK, g.tint) }; } },
    glow: { zh: '脸颊光晕', en: 'no plate: soft cream glow fading into the body',
      face(B, r) { const A = B.anchor, g = { tint: tintFrom(r), rx: lerp(19, 26, r()), ry: lerp(15, 21, r()), k: lerp(0.86, 0.96, r()), cx: A.cx, cy: A.cy + lerp(0, 2.5, r()) };
        return contrast(EYE_DARK, mix(B.color.hex, g.tint, g.k * 0.92)) < 3 ? { fail: 'eyes', face: g } : g; },
      draw(B, g, ctx) { const id = ctx.id + 'g', under = mix(B.color.hex, g.tint, g.k * 0.92);
        return { defs: `<radialGradient id="${id}"><stop offset="0" stop-color="${g.tint}" stop-opacity="${g.k.toFixed(2)}"/><stop offset=".55" stop-color="${g.tint}" stop-opacity="${(g.k * 0.82).toFixed(2)}"/><stop offset="1" stop-color="${g.tint}" stop-opacity="0"/></radialGradient>`,
          inBody: `<ellipse cx="${f2(g.cx)}" cy="${f2(g.cy)}" rx="${f2(g.rx)}" ry="${f2(g.ry)}" transform="rotate(${B.anchor.tilt.toFixed(1)} ${f2(g.cx)} ${f2(g.cy)})" fill="url(#${id})"/>`,
          over: drawEyes(B, eyeSpots(B), eyeOn(under), under), noCore: true }; } },
    mitosis: { zh: '分裂中的脸', en: 'face mid-division: two cream half-plates on a pinched neck, one eye each',
      face(B, r) { const e = B.eye, g = { tint: tintFrom(r), push: lerp(1, 3.5, r()), lift: lerp(-2.5, 2.5, r()), rx: lerp(e.w / 2 + 4.5, e.w / 2 + 7, r()), ry: lerp(e.h / 2 + 3, e.h / 2 + 4.8, r()), neck: lerp(0.45, 0.65, r()) };
        for (let k = 0; k < 40; k++) { if (insideBody(B.cells, mitosisPts(B, g), MEMBRANE)) return g;
          if (g.push > 0) g.push = Math.max(0, g.push - 0.5); else if (g.rx > e.w / 2 + 2.5) g.rx = Math.max(e.w / 2 + 2.5, g.rx - 0.5); else if (g.ry > e.h / 2 + 2.5) g.ry = Math.max(e.h / 2 + 2.5, g.ry - 0.4); else break; }
        return { fail: 'plate', face: g }; },
      draw(B, g) { return { over: mitosisLobes(B, g).map((q) => `<ellipse cx="${f2(q.cx)}" cy="${f2(q.cy)}" rx="${f2(q.a)}" ry="${f2(q.b)}" transform="rotate(${q.tilt.toFixed(1)} ${f2(q.cx)} ${f2(q.cy)})" fill="${g.tint}"/>`).join('') + drawEyes(B, mitosisSpots(B, g), EYE_DARK, g.tint) }; } },
    nucleus: { zh: '细胞核', en: 'cream nucleus holding the eyes, organelle freckles',
      face(B, r) { const e = B.eye, A = B.anchor, R0 = e.gap + e.w / 2 + lerp(4, 7, r());
        const g = fitPlate(B, { kind: 'round', a: R0, b: Math.max(e.h / 2 + 4, R0 * lerp(0.82, 0.95, r())), cx: A.cx + lerp(-1.5, 1.5, r()), cy: A.cy + lerp(-1, 2, r()), tilt: A.tilt, tint: tintFrom(r) });
        if (!g) return { fail: 'plate' };
        const dots = [], want = 3 + Math.floor(r() * 3), pts = shapePts(g, 48);
        for (let k = 0; k < 200 && dots.length < want; k++) { const x = lerp(10, 90, r()), y = lerp(20, 96, r()), rr = lerp(2.2, 3.2, r());
          if (insideBody(B.cells, circ(x, y, rr, 8), 4.5) && !inPoly(pts, x, y) && !pts.some(([px, py]) => Math.hypot(px - x, py - y) < rr + 3) && dots.every((q) => Math.hypot(q.x - x, q.y - y) > q.r + rr + 4)) dots.push({ x, y, r: rr }); }
        return { ...g, dots }; },
      draw(B, g) { const base = B.color.hex, dotC = mix(base, '#FFFFFF', 0.45);
        return { inBody: g.dots.map((q) => `<circle cx="${f2(q.x)}" cy="${f2(q.y)}" r="${f2(q.r)}" fill="${dotC}"/>`).join(''),
          over: `<path d="${ptsPath(shapePts(g))}" fill="${g.tint}" stroke="${mix(base, g.tint, 0.45)}" stroke-width="1.8"/>` + drawEyes(B, eyeSpots(B), EYE_DARK, g.tint) }; } },
    line: { zh: '线描脸', en: 'face as one cream contour line, eyes on the colour',
      face(B, r) { const g0 = plateFace(B, r, B.paint ? ['band', 'oval'] : ['band', 'oval', 'rrect', 'bean']), sw = lerp(3.2, 4, r()), g = fitPlate(B, g0); if (!g) return { fail: 'plate' };
        return !eyeOK(B) ? { fail: 'eyes', face: g } : { ...g, sw }; },
      draw(B, g) { return { over: `<path d="${ptsPath(shapePts(g))}" fill="none" stroke="${g.tint}" stroke-width="${f2(g.sw)}"/>` + drawEyes(B, eyeSpots(B), eyeColor(B), B.color.hex) }; } },
    sticker: { zh: '贴纸', en: 'thick cream outline round the whole body, eyes on the colour',
      face(B, r) { const g = { tint: tintFrom(r), sw: lerp(8, 10, r()) }; return !eyeOK(B) ? { fail: 'eyes', face: g } : g; },
      draw(B, g) { return { sticker: g, over: drawEyes(B, eyeSpots(B), eyeColor(B), B.color.hex), flatBody: true }; } },
  };

  // ---------- render ----------
  function budSVG(B, flat, rim, budC) {
    const main = B.cells[0], a = (B.bud.ang * Math.PI) / 180, ux = Math.sin(a), uy = -Math.cos(a); let s = 0;
    while (field(B.cells, main.x + ux * s, main.y + uy * s) > 0 && s < 80) s += 0.25;
    const bx = main.x + ux * (s - 1.5), by = main.y + uy * (s - 1.5);
    if (B.bud.leaf) { const L = B.bud.len, cx = bx + ux * (L - 1.5), cy = by + uy * (L - 1.5), rot = (Math.atan2(uy, ux) * 180) / Math.PI;
      const e = (rx, ry, f, dx = 0) => `<ellipse cx="${f2(cx + dx)}" cy="${f2(cy)}" rx="${f2(rx)}" ry="${f2(ry)}" transform="rotate(${rot.toFixed(1)} ${f2(cx)} ${f2(cy)})" fill="${f}"/>`;
      return { svg: flat ? e(L, L * 0.52, budC) : e(L, L * 0.52, rim) + e(L - 2.4, L * 0.52 - 2.2, budC, 0.6), shape: e(L, L * 0.52, '#000') }; }
    const rr = B.bud.len * 0.5, cx = bx + ux * rr * 0.75, cy = by + uy * rr * 0.75, c = (r0, f) => `<circle cx="${f2(cx)}" cy="${f2(cy)}" r="${f2(r0)}" fill="${f}"/>`;
    return { svg: flat ? c(rr, budC) : c(rr, rim) + c(rr - 2.2, budC), shape: c(rr, '#000') };
  }
  function render(G, opt = {}) {
    const B = G.body, F = G.face, S = STYLES[G.style], mode = opt.render || 'jelly';
    const id = 'mav' + hash(String(B.seed) + G.style + mode + (opt.d ? opt.d.length : '')).toString(36);
    const base = B.color.hex, d = opt.d || outline(B.cells), deep = mix(base, '#000000', 0.3), rim = mix(base, deep, 0.6), core = mix(base, '#FFFFFF', 0.22), budC = mix(base, '#FFFFFF', 0.28);
    const part = S.draw(B, F, { id }), main = B.cells[0], A = B.anchor, flat = mode === 'flat' || part.flatBody, bud = budSVG(B, flat, rim, budC);
    let fill = base, pdef = '';
    if (B.paint) { const P = B.paint, a = (P.ang * Math.PI) / 180, dx = Math.cos(a) / 2, dy = Math.sin(a) / 2;
      pdef = `<linearGradient id="${id}p" x1="${(0.5 - dx).toFixed(3)}" y1="${(0.5 - dy).toFixed(3)}" x2="${(0.5 + dx).toFixed(3)}" y2="${(0.5 + dy).toFixed(3)}"><stop offset="0" stop-color="${P.c0}"/><stop offset="1" stop-color="${P.c1}"/></linearGradient>`; fill = `url(#${id}p)`; }
    let body;
    if (flat) body = `<path d="${d}" fill="${fill}"/>` + (part.inBody ? `<clipPath id="${id}"><path d="${d}"/></clipPath><g clip-path="url(#${id})">${part.inBody}</g>` : '');
    else { const hx = main.x - main.r * 0.6, hy = main.y - main.r * 0.6, hi = field(B.cells, hx, hy) > 0.02 && G.style !== 'line'
        ? `<ellipse cx="${f2(hx)}" cy="${f2(hy)}" rx="5.6" ry="3.6" transform="rotate(-40 ${f2(hx)} ${f2(hy)})" fill="#FFFFFF" fill-opacity=".75"/>` : '';
      body = `<clipPath id="${id}"><path d="${d}"/></clipPath><path d="${d}" fill="${fill}"/><g clip-path="url(#${id})">`
        + (part.noCore ? '' : `<ellipse cx="${f2(A.cx)}" cy="${f2(A.cy + 4)}" rx="26" ry="24" fill="${core}"${B.paint ? ' fill-opacity=".35"' : ''}/>`) + (part.inBody || '')
        + `<path d="${d}" fill="none" stroke="${rim}" stroke-width="7"/></g>${hi}`; }
    let inner = bud.svg + body + (part.over || '');
    if (part.sticker) { const g = part.sticker, sil = `<path d="${d}"/>` + bud.shape.replace(' fill="#000"', '');
      inner = `<g transform="translate(50 55) scale(.86) translate(-50 -55)"><g fill="#000" fill-opacity=".14" stroke="#000" stroke-opacity=".14" stroke-width="${f2(g.sw + 3)}" stroke-linejoin="round" transform="translate(0 1.6)">${sil}</g>`
        + `<g fill="${g.tint}" stroke="${g.tint}" stroke-width="${f2(g.sw)}" stroke-linejoin="round">${sil}</g>${inner}</g>`; }
    const label = opt.title ? ` role="img" aria-label="${opt.title}"` : '';
    return `<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 100 100"${label} data-seed="${String(B.seed).replace(/"/g, '')}" data-style="${G.style}"><defs>${pdef}${part.defs || ''}</defs>${inner}</svg>`;
  }

  // ---------- public API ----------
  const MAX_TRIES = 40, DEFAULT_STYLE = 'plate';
  function generateBody(seed) { const rejects = [];
    for (let k = 0; k < MAX_TRIES; k++) { const B = bodyCandidate(k ? `${seed}#${k}` : String(seed)); if (B.ok) return { body: B, rejects }; rejects.push(B); }
    throw new Error('no valid body for seed ' + seed); }
  function faceFor(B, style, seed) { const rejects = [];
    for (let k = 0; k < MAX_TRIES; k++) { const s = `${seed}|${style}` + (k ? `#${k}` : ''), f = STYLES[style].face(B, rng(s)); if (!f.fail) return { face: f, rejects }; rejects.push({ ...f, seed: s, why: RULES[f.fail] }); }
    throw new Error(`no valid ${style} face for seed ${seed}`); }
  function paint(B, palette, seed) { // hue from the body's colour draw; tone and angle from their own stream (seed|tone)
    const P = PALETTES[palette], h = P.hues[Math.floor(B.cu * P.hues.length)], r = rng(seed + '|tone'), t = lerp(-1, 1, r()), ang = 45 + lerp(-35, 35, r());
    const tone = (c) => (t < 0 ? mix(c, '#FFFFFF', -t * 0.16) : mix(c, '#14231C', t * 0.14)), c0 = tone(h.c0), c1 = tone(h.c1);
    return { ...B, color: { id: h.id, hex: mix(c0, c1, 0.5), token: h.src }, paint: { palette, hue: h.id, c0, c1, ang, t } };
  }
  function generate(seed, opt = {}) { // same body for every style; only if a style cannot place any face on it, move on to the next body
    const style = opt.style || DEFAULT_STYLE, key = String(seed), rejects = [], palette = opt.palette && opt.palette !== 'multi' ? opt.palette : null;
    if (!STYLES[style]) throw new Error('unknown style ' + style); if (palette && !PALETTES[palette]) throw new Error('unknown palette ' + palette);
    const brand = opt.forms ? opt.forms === 'brand' : !!palette;
    for (let k = 0; k < MAX_TRIES; k++) { let B = bodyCandidate(k ? `${key}#${k}` : key, brand); if (!B.ok) { rejects.push(B); continue; }
      if (palette) B = paint(B, palette, key);
      try { const F = faceFor(B, style, key); return { seed: key, style, palette: palette || 'multi', body: B, face: F.face, rejects, faceRejects: F.rejects }; } catch (e) { rejects.push(fail(B, 'face')); } }
    throw new Error('no valid avatar for seed ' + key); }
  function avatar(seed, opt = {}) { return render(generate(seed, opt), opt); }
  // Mitosis animation sketch: the main cell splits under the face in three steps (idle / "thinking").
  function mitosis(seed, opt = {}) {
    const G = generate(seed, opt), B = G.body, m0 = B.cells[0], rest = B.cells.slice(1);
    return [[0, 1], [0.2, 0.86], [0.46, 0.76]].map(([off, sc]) => { const cells = off ? [{ ...m0, x: m0.x - m0.r * off, r: m0.r * sc }, { ...m0, x: m0.x + m0.r * off, r: m0.r * sc }, ...rest] : B.cells;
      return render({ ...G, body: { ...B, cells } }, { ...opt, d: outline(cells) }); });
  }
  const api = { PALETTES, FORMS, avatar, generate, generateBody, bodyCandidate, faceFor, render, mitosis, outline, RULES, STYLES, COLORS, TINTS, hash, contrast, DEFAULT_STYLE };
  root.MobeAvatar = api;
  if (typeof module !== 'undefined' && module.exports) module.exports = api;
})(typeof globalThis !== 'undefined' ? globalThis : this);
