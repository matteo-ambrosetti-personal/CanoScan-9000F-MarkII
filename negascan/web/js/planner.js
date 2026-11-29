// Pure frame planning geometry (mirrors negascan/planner.py).
// A strip stores the centres of its first and last frame, a frame size and a
// count; frames in between are spaced evenly. Each frame may carry a small
// manual offset (dx, dy) on top of the interpolated position.

let seq = 0;
export const uid = (p = 'f') => `${p}${Date.now().toString(36)}${(seq++).toString(36)}`;

export const STRIP_COLORS = ['#e0893a', '#4fa3ff', '#57b67a', '#c678dd', '#e5c07b', '#56b6c2', '#e06c75'];

export function baseCenter(strip, i) {
  const n = strip.count;
  const t = n > 1 ? i / (n - 1) : 0;
  return {
    cx: strip.first.cx + (strip.last.cx - strip.first.cx) * t,
    cy: strip.first.cy + (strip.last.cy - strip.first.cy) * t,
  };
}

export function frameRect(strip, i) {
  const c = baseCenter(strip, i);
  const f = strip.frames[i] || { dx: 0, dy: 0 };
  return { x: c.cx + f.dx - strip.w / 2, y: c.cy + f.dy - strip.h / 2, w: strip.w, h: strip.h };
}

export function frameRects(strip) {
  return strip.frames.map((_, i) => frameRect(strip, i));
}

export function pitch(strip) {
  if (strip.count < 2) return 0;
  return Math.hypot(strip.last.cx - strip.first.cx, strip.last.cy - strip.first.cy) / (strip.count - 1);
}

export function newFrame(params) {
  return { id: uid('f'), dx: 0, dy: 0, enabled: true, params: structuredClone(params) };
}

export function makeStrip({ first, last, w, h, count, params, colorIndex = 0 }) {
  const strip = { id: uid('s'), first, last, w, h, count: 0, frames: [], color: STRIP_COLORS[colorIndex % STRIP_COLORS.length] };
  setCount(strip, count, params);
  return strip;
}

// Change the number of frames; existing frames (and their settings) are kept.
export function setCount(strip, count, params) {
  count = Math.max(1, Math.min(60, Math.round(count)));
  const proto = strip.frames.length ? strip.frames[strip.frames.length - 1].params : params;
  while (strip.frames.length < count) strip.frames.push(newFrame(proto));
  strip.frames.length = count;
  strip.count = count;
}

// Re-anchor a strip on given absolute frame centres, keeping every frame where it is.
export function rebase(strip, centers) {
  strip.count = centers.length;
  strip.first = { ...centers[0] };
  strip.last = { ...centers[centers.length - 1] };
  centers.forEach((c, i) => {
    const b = baseCenter(strip, i);
    strip.frames[i].dx = c.cx - b.cx;
    strip.frames[i].dy = c.cy - b.cy;
  });
}

export function centers(strip) {
  return strip.frames.map((_, i) => {
    const r = frameRect(strip, i);
    return { cx: r.x + r.w / 2, cy: r.y + r.h / 2 };
  });
}

// Split so that frame `at` starts a new strip. Returns the new strip.
export function splitStrip(strip, at, colorIndex) {
  if (at <= 0 || at >= strip.count) return null;
  const cs = centers(strip);
  const tail = {
    id: uid('s'), w: strip.w, h: strip.h, color: STRIP_COLORS[colorIndex % STRIP_COLORS.length],
    frames: strip.frames.slice(at), count: 0, first: null, last: null,
  };
  rebase(tail, cs.slice(at));
  strip.frames = strip.frames.slice(0, at);
  rebase(strip, cs.slice(0, at));
  return tail;
}

// Clear manual offsets so frames are evenly spaced again.
export function resetOffsets(strip) {
  for (const f of strip.frames) { f.dx = 0; f.dy = 0; }
}

export function hitFrame(strips, x, y) {
  for (let s = strips.length - 1; s >= 0; s--) {
    const strip = strips[s];
    for (let i = strip.frames.length - 1; i >= 0; i--) {
      const r = frameRect(strip, i);
      if (x >= r.x && x <= r.x + r.w && y >= r.y && y <= r.y + r.h) return { strip, index: i };
    }
  }
  return null;
}
