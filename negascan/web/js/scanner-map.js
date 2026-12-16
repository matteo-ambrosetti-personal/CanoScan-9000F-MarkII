// "Where is what": the scanner seen from above, with the user's laptop in
// front of them, the film holder in the middle of the glass and its slits.
// The slit(s) on screen are highlighted, with an arrow from the end shown
// first on screen (Start) to the other end (End). The canvas draws the same
// Start/End chips at the ends of each slit (canvas-view.js), so the map and
// the screen can be matched at a glance.
//
// The 9000F Mark II stands with its short side towards you: hinge at the
// back, buttons at the front, the glass (216 mm across, 297 mm deep) in the
// back part. The platen's origin (the arrow mark on the glass) is its back
// right corner: scanner x (0..216 mm) runs from right to left across the
// glass, y (0..297 mm) from the hinge towards you. So on the 35mm holder,
// slit 1 (smaller x) is the right-hand one and the film's y runs from the
// hinge end to the front end. "Align" flips either axis for another scanner.

import { state, emit, holderProfile, twoRolls, slitFilm } from './state.js';

const BODY = { w: 270, d: 480 }; // scanner body, mm (width across the front x depth)
const GLASS = { w: 216, d: 297 }; // platen: x across, y deep
const GLASS_AT = { u: (270 - 216) / 2, v: 36 }; // its back left corner on the body
const POSITIONS = [['left', 'Left'], ['behind', 'Behind'], ['right', 'Right']];
export const MAP_VERSION = 2; // 1 drew the scanner sideways: its saved Align/turn settings are reset

export const MAP_DEFAULTS = { map_pos: 'right', map_rot: 0, map_flip_lr: false, map_flip_fb: false };

function prefs() {
  const e = state.export;
  return {
    pos: e.map_pos || MAP_DEFAULTS.map_pos,
    rot: +(e.map_rot ?? 0),
    lr: !!e.map_flip_lr,
    fb: !!e.map_flip_fb,
  };
}

// Slits on screen: both on Preview (stacked), the focused one on Select.
export function slitsOnScreen() {
  const wins = holderProfile().windows || [];
  if (state.page === 'select' && state.holderId === '35mm' && wins.length >= 2) {
    const f = state.windowFocus ?? 0;
    return f === 'all' ? [0, 1] : [Math.min(+f, wins.length - 1)];
  }
  return wins.map((_, i) => i);
}

// A film slit (long and narrow) has a start and an end; a slide slot doesn't.
export function isSlit(w) { return Math.max(w.w, w.h) >= 2.5 * Math.min(w.w, w.h); }

// Which end of a window is shown first on screen (left, or top): its long
// axis in scanner mm, ordered [start, end], for the view's rotation.
export function windowEnds(w, rot) {
  const along = w.h >= w.w;
  const a = along ? [w.x + w.w / 2, w.y] : [w.x, w.y + w.h / 2];
  const b = along ? [w.x + w.w / 2, w.y + w.h] : [w.x + w.w, w.y + w.h / 2];
  const [ua, va] = rot(...a);
  const [ub, vb] = rot(...b);
  const horizontal = Math.abs(ub - ua) >= Math.abs(vb - va);
  const aFirst = horizontal ? ua <= ub : va <= vb;
  return aFirst ? [a, b] : [b, a];
}

export function mountScannerMap(el, view, { compact = false } = {}) {
  if (!el) return null;

  function draw() {
    const p = prefs();
    const wins = holderProfile().windows || [];
    const shown = new Set(slitsOnScreen());
    // Scanner-local mm: u left -> right as you face the front, v back (hinge) -> front.
    const toLocal = (x, y) => {
      const u = p.lr ? x : GLASS.w - x;
      const v = p.fb ? GLASS.d - y : y;
      return [GLASS_AT.u + u, GLASS_AT.v + v];
    };
    // World millimetres: the laptop's centre at (0, 0), you sitting below it.
    const LAP = { w: 320, d: 220 };
    const rotated = p.rot % 180 !== 0;
    const fw = rotated ? BODY.d : BODY.w, fd = rotated ? BODY.w : BODY.d;
    const GAP = 60;
    let cx = 0, cy = -(LAP.d / 2 + GAP + fd / 2); // behind the laptop
    if (p.pos === 'left') { cx = -(LAP.w / 2 + GAP + fw / 2); cy = LAP.d / 2 - fd / 2; }
    if (p.pos === 'right') { cx = LAP.w / 2 + GAP + fw / 2; cy = LAP.d / 2 - fd / 2; }
    const x0 = Math.min(-LAP.w / 2, cx - fw / 2) - 20, x1 = Math.max(LAP.w / 2, cx + fw / 2) + 20;
    const y0 = Math.min(-LAP.d / 2, cy - fd / 2) - 20, y1 = Math.max(LAP.d / 2, cy + fd / 2) + 40;
    const g = (body) => `<g transform="translate(${cx} ${cy}) rotate(${p.rot}) translate(${-BODY.w / 2} ${-BODY.d / 2})">${body}</g>`;
    const gx = GLASS_AT.u, gy = GLASS_AT.v, front = gy + GLASS.d + 14;
    const [ox, oy] = toLocal(0, 0); // the platen's origin mark
    const sx = ox > gx + GLASS.w / 2 ? -1 : 1, sy = oy > gy + GLASS.d / 2 ? -1 : 1;
    const buttons = [0, 1, 2, 3, 4, 5, 6].map((i) => `<rect class="m-button" x="${66 + i * 24}" y="${front + 70}" width="18" height="11" rx="5"/>`).join('');
    let inner = `
      <rect class="m-body" x="0" y="0" width="${BODY.w}" height="${BODY.d}" rx="16"/>
      <rect class="m-hinge" x="18" y="5" width="${BODY.w - 36}" height="12" rx="4"/>
      <rect class="m-glass" x="${gx}" y="${gy}" width="${GLASS.w}" height="${GLASS.d}"/>
      <path class="m-origin" d="M ${ox + sx * 16} ${oy} L ${ox} ${oy} L ${ox} ${oy + sy * 16}"/>
      <line class="m-front" x1="10" y1="${front}" x2="${BODY.w - 10}" y2="${front}"/>
      <circle class="m-power" cx="40" cy="${front + 76}" r="8"/>${buttons}
      <text class="m-label" x="${BODY.w / 2}" y="${BODY.d - 22}" text-anchor="middle">front</text>`;
    // The holder: the box around its windows (or its saved area), in the middle of the glass.
    const box = wins.length ? bbox(wins, 4) : holderProfile().area;
    if (box) {
      const [hx0, hy0] = toLocal(box.x, box.y);
      const [hx1, hy1] = toLocal(box.x + box.w, box.y + box.h);
      inner += `<rect class="m-holder" x="${Math.min(hx0, hx1)}" y="${Math.min(hy0, hy1)}" width="${Math.abs(hx1 - hx0)}" height="${Math.abs(hy1 - hy0)}" rx="3"/>`;
    }
    const twoFilms = twoRolls();
    wins.forEach((w, i) => {
      const [wx0, wy0] = toLocal(w.x, w.y);
      const [wx1, wy1] = toLocal(w.x + w.w, w.y + w.h);
      const on = shown.has(i);
      inner += `<rect class="m-slit ${on ? 'on' : ''}" x="${Math.min(wx0, wx1)}" y="${Math.min(wy0, wy1)}" width="${Math.abs(wx1 - wx0)}" height="${Math.abs(wy1 - wy0)}"/>`;
      const [lx, ly] = toLocal(w.x + w.w / 2, w.y + w.h / 2);
      inner += `<text class="m-num ${on ? 'on' : ''}" x="${lx}" y="${ly + 7}" text-anchor="middle">${i + 1}</text>`;
      if (twoFilms) {
        const f = slitFilm(i);
        const kind = { color_negative: 'colour', bw_negative: 'B&amp;W', slide: 'slide' }[f.filmType] || '';
        inner += `<text class="m-roll" x="${lx}" y="${ly + 30}" text-anchor="middle">R${String(f.roll).replace(/[<&"]/g, '')}</text>
          <text class="m-roll" x="${lx}" y="${ly + 46}" text-anchor="middle">${kind}</text>`;
      }
      if (on && view && isSlit(w)) {
        const [a, b] = windowEnds(w, (x, y) => view.rot(x, y));
        const [ax, ay] = toLocal(...a);
        const [bx, by] = toLocal(...b);
        const k = 0.06; // keep the arrow inside the slit, clear of its number
        const ax2 = ax + (bx - ax) * k, ay2 = ay + (by - ay) * k, ex = bx - (bx - ax) * k, ey = by - (by - ay) * k;
        const mx = (ax2 + ex) / 2, my = (ay2 + ey) / 2;
        const gap = twoFilms ? 0.2 : 0.12;
        inner += `<line class="m-arrow" x1="${ax2}" y1="${ay2}" x2="${mx - (ex - ax2) * gap}" y2="${my - (ey - ay2) * gap}"/>
          <line class="m-arrow" x1="${mx + (ex - ax2) * gap}" y1="${my + (ey - ay2) * gap}" x2="${ex}" y2="${ey}" marker-end="url(#m-head)"/>
          <circle class="m-start" cx="${ax2}" cy="${ay2}" r="5"/>`;
      }
    });
    const laptop = `
      <g class="m-laptop">
        <rect x="${-LAP.w / 2 + 14}" y="${-LAP.d / 2}" width="${LAP.w - 28}" height="14" rx="4"/>
        <path d="M ${-LAP.w / 2 + 6} ${-LAP.d / 2 + 22} L ${LAP.w / 2 - 6} ${-LAP.d / 2 + 22} L ${LAP.w / 2} ${LAP.d / 2} L ${-LAP.w / 2} ${LAP.d / 2} Z"/>
        <text class="m-label" x="0" y="${LAP.d / 2 - 30}" text-anchor="middle">your laptop</text>
      </g>
      <text class="m-label" x="0" y="${LAP.d / 2 + 30}" text-anchor="middle">you</text>`;
    el.innerHTML = `
      <svg class="scanner-map ${compact ? 'compact' : ''}" viewBox="${x0} ${y0} ${x1 - x0} ${y1 - y0}" role="img" aria-label="The scanner seen from above: hinge at the back, buttons at the front, the film holder on the glass with its slits numbered; the slit on screen is highlighted">
        <defs><marker id="m-head" viewBox="0 0 10 10" refX="8" refY="5" markerWidth="5" markerHeight="5" orient="auto-start-reverse"><path d="M0,0 L10,5 L0,10 z" class="m-head"/></marker></defs>
        ${g(inner)}${laptop}
      </svg>
      <div class="map-legend"><span class="chip start">Start</span> the end shown first on screen (left or top) <span class="chip end">End</span></div>
      ${compact ? '' : `<div class="map-controls">
        <span class="muted">Scanner</span>
        <div class="seg mini">${POSITIONS.map(([k, t]) => `<button data-pos="${k}" class="${p.pos === k ? 'on' : ''}">${t}</button>`).join('')}</div>
        <button class="small" data-rot="-90" title="Turn the scanner left">⟲</button><button class="small" data-rot="90" title="Turn the scanner right">⟳</button>
        <span class="muted">Align</span>
        <button class="small ${p.lr ? 'on' : ''}" data-flip="lr" title="Swap the slits left and right">⇆</button>
        <button class="small ${p.fb ? 'on' : ''}" data-flip="fb" title="Swap the hinge end and the front end of the slits">⇅</button>
      </div>`}`;
    for (const b of el.querySelectorAll('[data-pos]')) b.addEventListener('click', () => set({ map_pos: b.dataset.pos }));
    for (const b of el.querySelectorAll('[data-rot]')) b.addEventListener('click', () => set({ map_rot: (((p.rot + +b.dataset.rot) % 360) + 360) % 360 }));
    for (const b of el.querySelectorAll('[data-flip]')) {
      b.addEventListener('click', () => set(b.dataset.flip === 'lr' ? { map_flip_lr: !p.lr } : { map_flip_fb: !p.fb }));
    }
  }

  function set(patch) {
    Object.assign(state.export, patch);
    emit('prefs-map');
    draw();
  }

  draw();
  return { draw };
}

function bbox(ws, pad) {
  const x0 = Math.min(...ws.map((w) => w.x)) - pad, y0 = Math.min(...ws.map((w) => w.y)) - pad;
  const x1 = Math.max(...ws.map((w) => w.x + w.w)) + pad, y1 = Math.max(...ws.map((w) => w.y + w.h)) + pad;
  return { x: x0, y: y0, w: x1 - x0, h: y1 - y0 };
}
