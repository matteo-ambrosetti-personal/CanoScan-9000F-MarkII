// Frame geometry. Frames are independent rectangles (mm) grouped into series,
// one series per strip of film. Nothing is spaced automatically: "Fill
// between", "Even spacing" and "Snap to gaps" are actions the user chooses.

let seq = 0;
export const uid = (p = 'f') => `${p}${Date.now().toString(36)}${(seq++).toString(36)}`;

export const SERIES_COLORS = ['#e0893a', '#4fa3ff', '#57b67a', '#c678dd', '#e5c07b', '#56b6c2', '#e06c75'];

// Where the top of the photos is in the scan -> clockwise rotation on export.
export const UP_ROTATION = { top: 0, right: 270, bottom: 180, left: 90 };

// The scanner edge shown at the top of the screen for a view rotation
// (clockwise degrees): new frames take it as the top of the picture, so
// exports come out the way the turned preview shows them.
export const EDGE_AT_TOP = { 0: 'top', 90: 'left', 180: 'bottom', 270: 'right' };
export const planDefaults = { up: 'top' };
export function setViewRotation(r) { planDefaults.up = EDGE_AT_TOP[((r % 360) + 360) % 360] || 'top'; }

// Arrow for a frame edge (the top of the picture) as seen in the view turned by ``rotation``.
const EDGE_NORMALS = { top: [0, -1], right: [1, 0], bottom: [0, 1], left: [-1, 0] };
export function edgeArrow(up, rotation = 0) {
  const [x, y] = EDGE_NORMALS[up || 'top'];
  const r = ((rotation % 360) + 360) % 360;
  const [u, v] = r === 90 ? [-y, x] : r === 180 ? [-x, -y] : r === 270 ? [y, -x] : [x, y];
  if (Math.abs(u) > Math.abs(v)) return u > 0 ? '▶' : '◀';
  return v > 0 ? '▼' : '▲';
}

// The four edges in screen order (up, right, down, left) for the view turned by ``rotation``.
export function edgesOnScreen(rotation = 0) {
  const order = ['▲', '▶', '▼', '◀'];
  return ['top', 'right', 'bottom', 'left'].sort((a, b) => order.indexOf(edgeArrow(a, rotation)) - order.indexOf(edgeArrow(b, rotation)));
}

export const cx = (r) => r.x + r.w / 2;
export const cy = (r) => r.y + r.h / 2;
const round = (v) => Math.round(v * 100) / 100;

export function newSeries({ colorIndex = 0, axis = 'vertical' } = {}) {
  return {
    id: uid('s'),
    color: SERIES_COLORS[colorIndex % SERIES_COLORS.length],
    axis, // direction the strip runs: 'vertical' | 'horizontal'
    lockAxis: true, // frames move only along the axis, so they stay in line
    syncSize: false, // resizing one frame resizes all
    up: planDefaults.up, // which edge of the frames is the top of the photos
    mirror: false,
    frames: [],
  };
}

// quality: 'default' (the Export page settings) | a preset name | 'custom' (scan_dpi, passes, dpi, format below)
export const DEFAULT_EXPORT = { quality: 'default', scan_dpi: 4800, passes: 1, dpi: 2400, format: 'tiff16', name: '' };

// A new frame copies orientation, settings and export choices from `proto`
// (the previous frame of the series) when given.
export function newFrame(rect, params, proto = null) {
  return {
    id: uid('f'), rect: { ...rect }, enabled: true,
    params: structuredClone(params),
    up: proto?.up || planDefaults.up,
    mirror: !!proto?.mirror,
    number: '',
    export: { ...structuredClone(proto?.export || DEFAULT_EXPORT), name: '' },
  };
}

// Rotating the picture clockwise makes the edge on the left the new top.
export const ROTATE_CW = { top: 'left', left: 'bottom', bottom: 'right', right: 'top' };
export const ROTATE_CCW = { top: 'right', right: 'bottom', bottom: 'left', left: 'top' };

// Value shared by all frames of a series, or null when they differ.
export function common(series, get) {
  const vals = new Set(series.frames.map(get));
  return vals.size === 1 ? [...vals][0] : null;
}

// Make sure a frame has every field (sessions from older versions).
export function normalizeFrame(frame, series) {
  frame.up ??= series?.up || 'top';
  frame.mirror ??= !!series?.mirror;
  const ex = frame.export || {};
  if (ex.useDefaults !== undefined && ex.quality === undefined) {
    // 0.4 sessions: own settings become a custom quality.
    ex.quality = ex.useDefaults ? 'default' : 'custom';
    ex.scan_dpi = ex.dpi;
    delete ex.useDefaults;
    delete ex.depth;
  }
  frame.export = { ...DEFAULT_EXPORT, ...ex };
  frame.number ??= '';
  frame.enabled ??= true;
  return frame;
}

// Rectangle for the next frame of a series, placed where the user clicked:
// same size as the previous frame and, when locked, in the same column/row.
export function nextFrameRect(series, at) {
  const prev = series.frames[series.frames.length - 1];
  if (!prev) return null;
  const { w, h } = prev.rect;
  let x = at.x - w / 2;
  let y = at.y - h / 2;
  if (series.lockAxis) {
    if (series.axis === 'vertical') x = prev.rect.x;
    else y = prev.rect.y;
  }
  return { x: round(x), y: round(y), w, h };
}

// Constrain a move to the series axis when it is locked.
export function constrain(series, dx, dy, free = false) {
  if (free || !series.lockAxis) return [dx, dy];
  return series.axis === 'vertical' ? [0, dy] : [dx, 0];
}

export function moveFrame(series, frame, dx, dy, free = false) {
  const [mx, my] = constrain(series, dx, dy, free);
  frame.rect.x = round(frame.rect.x + mx);
  frame.rect.y = round(frame.rect.y + my);
}

export function moveSeries(series, dx, dy) {
  for (const f of series.frames) {
    f.rect.x = round(f.rect.x + dx);
    f.rect.y = round(f.rect.y + dy);
  }
}

// Apply a new size to one frame (anchored rect already computed by the
// caller), and to the others only if the series keeps sizes in sync.
export function resizeFrame(series, frame, rect) {
  const w = Math.max(2, round(rect.w));
  const h = Math.max(2, round(rect.h));
  frame.rect = { x: round(rect.x), y: round(rect.y), w, h };
  if (series.syncSize) matchSize(series, frame);
}

// Give every frame the size of `frame`, each keeping its own centre.
export function matchSize(series, frame) {
  const { w, h } = frame.rect;
  for (const f of series.frames) {
    if (f === frame) continue;
    const c = { x: cx(f.rect), y: cy(f.rect) };
    f.rect = { x: round(c.x - w / 2), y: round(c.y - h / 2), w, h };
  }
}

// Replace the frames between the first and the last with `count` evenly
// spaced frames in total (first and last included), all the first's size.
export function fillBetween(series, count) {
  const n = Math.max(2, Math.min(60, Math.round(count)));
  const fr = series.frames;
  if (fr.length < 2) return false;
  const first = fr[0];
  const last = fr[fr.length - 1];
  const { w, h } = first.rect;
  const a = { x: cx(first.rect), y: cy(first.rect) };
  const b = { x: cx(last.rect), y: cy(last.rect) };
  if (series.lockAxis) {
    if (series.axis === 'vertical') b.x = a.x;
    else b.y = a.y;
  }
  const middle = [];
  for (let i = 1; i < n - 1; i++) {
    const t = i / (n - 1);
    const old = fr[i] && fr[i] !== last ? fr[i] : null;
    const f = old || newFrame(first.rect, first.params, first);
    f.rect = { x: round(a.x + (b.x - a.x) * t - w / 2), y: round(a.y + (b.y - a.y) * t - h / 2), w, h };
    middle.push(f);
  }
  last.rect = { x: round(b.x - w / 2), y: round(b.y - h / 2), w, h };
  series.frames = [first, ...middle, last];
  return true;
}

// Keep first and last where they are and space the others evenly between.
export function evenOut(series) {
  const fr = series.frames;
  if (fr.length < 3) return false;
  const a = { x: cx(fr[0].rect), y: cy(fr[0].rect) };
  const b = { x: cx(fr[fr.length - 1].rect), y: cy(fr[fr.length - 1].rect) };
  fr.forEach((f, i) => {
    const t = i / (fr.length - 1);
    f.rect.x = round(a.x + (b.x - a.x) * t - f.rect.w / 2);
    f.rect.y = round(a.y + (b.y - a.y) * t - f.rect.h / 2);
  });
  return true;
}

export function pitch(series) {
  const fr = series.frames;
  if (fr.length < 2) return 0;
  let sum = 0;
  for (let i = 1; i < fr.length; i++) sum += Math.hypot(cx(fr[i].rect) - cx(fr[i - 1].rect), cy(fr[i].rect) - cy(fr[i - 1].rect));
  return sum / (fr.length - 1);
}

// Processing parameters as exported, with the frame's own orientation.
export function effectiveParams(series, frame) {
  const up = frame.up || series?.up || 'top';
  const mirror = frame.mirror ?? series?.mirror ?? false;
  return { ...frame.params, rotate: UP_ROTATION[up] ?? 0, flip_h: !!mirror, flip_v: false };
}

export function hitFrame(seriesList, x, y) {
  for (let s = seriesList.length - 1; s >= 0; s--) {
    const series = seriesList[s];
    for (let i = series.frames.length - 1; i >= 0; i--) {
      const r = series.frames[i].rect;
      if (x >= r.x && x <= r.x + r.w && y >= r.y && y <= r.y + r.h) return { series, frame: series.frames[i], index: i };
    }
  }
  return null;
}

// Sessions saved by 0.1/0.2 stored strips as first/last centres + count + offsets.
export function migrateStrip(strip, colorIndex) {
  const s = newSeries({ colorIndex });
  s.color = strip.color || s.color;
  const n = strip.count || strip.frames?.length || 0;
  const vertical = Math.abs(strip.last.cy - strip.first.cy) >= Math.abs(strip.last.cx - strip.first.cx);
  s.axis = vertical ? 'vertical' : 'horizontal';
  s.syncSize = true;
  (strip.frames || []).slice(0, n).forEach((f, i) => {
    const t = n > 1 ? i / (n - 1) : 0;
    const c = {
      x: strip.first.cx + (strip.last.cx - strip.first.cx) * t + (f.dx || 0),
      y: strip.first.cy + (strip.last.cy - strip.first.cy) * t + (f.dy || 0),
    };
    const params = { ...(f.params || {}) };
    delete params.rotate; delete params.flip_h; delete params.flip_v;
    s.frames.push(normalizeFrame({
      id: f.id || uid('f'), enabled: f.enabled !== false, params,
      rect: { x: round(c.x - strip.w / 2), y: round(c.y - strip.h / 2), w: strip.w, h: strip.h },
    }, s));
  });
  return s;
}
