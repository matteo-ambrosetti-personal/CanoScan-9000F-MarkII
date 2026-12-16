// Canvas: scan area, preview image and the marked frames.
// The view can be rotated (0/90/180/270) so strips can be read horizontally;
// everything is stored in scanner millimetres and converted for display.
// Tools: select (move / resize), series (mark frames), area (holder's useful
// area), base (sample the film base).

import {
  state, emit, on, holder, select, selected, filmArea, defaultParams, seriesNumber, findSeries, checkpoint, holderProfile, frameNo,
  shortLabel, twoRolls, slitFilm, windowIndexOf,
} from './state.js';

// "Slit 2", or "Slit 2 · R02 B&W" when the slits hold different rolls.
function slitLabel(i) {
  if (!twoRolls()) return `Slit ${i + 1}`;
  const f = slitFilm(i);
  return `Slit ${i + 1} · R${f.roll} ${{ color_negative: 'colour', bw_negative: 'B&W', slide: 'slide' }[f.filmType] || ''}`;
}
import {
  hitFrame, newSeries, newFrame, nextFrameRect, moveFrame, moveSeries, resizeFrame, cx, cy,
  setViewRotation,
} from './planner.js';
import { api } from './api.js';
import { windowsBox } from './page-preview.js';
import { windowEnds, isSlit } from './scanner-map.js';

const HANDLE = 8; // px
// Calibration samples (Calibration page): pictures, bare glass, the gap between frames.
const PICKS = { film: ['film', '#e0893a'], bare: ['no film', '#4fa3ff'], gap: ['gap', '#57b67a'] };

export class CanvasView {
  constructor(canvas) {
    this.canvas = canvas;
    this.ctx = canvas.getContext('2d');
    this.scale = 2;
    this.ox = 20;
    this.oy = 20;
    this.rotation = 0;
    this.img = null;
    this.imgKey = '';
    this.mouse = null;
    this.drag = null;
    this.status = document.getElementById('stage-status');
    new ResizeObserver(() => this.resize()).observe(canvas);
    canvas.addEventListener('pointerdown', (e) => this.onDown(e));
    canvas.addEventListener('pointermove', (e) => this.onMove(e));
    canvas.addEventListener('pointerup', (e) => this.onUp(e));
    canvas.addEventListener('pointerleave', () => { this.mouse = null; this.draw(); });
    canvas.addEventListener('wheel', (e) => this.onWheel(e), { passive: false });
    canvas.addEventListener('dblclick', (e) => {
      if (state.tool !== 'select') return;
      const p = this.toMM(e);
      const hit = p.outside ? null : hitFrame(state.series, p.x, p.y);
      if (hit && this.shown(hit.frame.rect)) { select(hit.series, hit.frame); emit('goto', 'adjust'); } else this.fit();
    });
    canvas.addEventListener('contextmenu', (e) => e.preventDefault());
    for (const evt of ['change', 'selection', 'tool', 'geometry', 'holder-profile']) on(evt, () => this.draw());
    on('overview', () => this.loadImage(true));
    on('viewmode', () => this.loadImage(false));
    on('page', () => requestAnimationFrame(() => this.resize()));
    this.resize();
  }

  // -- coordinates --------------------------------------------------------
  rot(x, y) {
    switch (this.rotation) {
      case 90: return [-y, x];
      case 180: return [-x, -y];
      case 270: return [y, -x];
      default: return [x, y];
    }
  }

  unrot(u, v) {
    switch (this.rotation) {
      case 90: return [v, -u];
      case 180: return [-u, -v];
      case 270: return [-v, u];
      default: return [u, v];
    }
  }

  // -- panels ---------------------------------------------------------------
  // The view shows one or more parts of the scan ("panels") with a shared
  // scale and rotation. Normally one panel holds the whole scanned area; for
  // the 35mm holder the two film slits are stacked one above the other
  // without the plastic between them (Preview), or one slit is shown alone
  // (Select). Each panel has a source rect in mm and a shift (in rotated mm)
  // that places it on screen.
  layoutPanels() {
    const p = holderProfile();
    const wins = p.windows || [];
    const strips = state.holderId === '35mm' && wins.length >= 2 && state.tool !== 'area';
    let show = null;
    if (strips && state.page === 'preview') show = wins.slice(0, 2);
    else if (strips && state.page === 'select') {
      const f = state.windowFocus ?? 0;
      show = f === 'all' ? wins.slice(0, 2) : [wins[Math.min(+f, wins.length - 1)]];
    }
    if (!show) return [{ src: this.baseArea(), su: 0, sv: 0, label: null }];
    const GAP = 6; // mm between stacked windows (room for the label)
    const boxes = show.map((w) => {
      const pts = [[w.x, w.y], [w.x + w.w, w.y + w.h]].map(([x, y]) => this.rot(x, y));
      return { u0: Math.min(pts[0][0], pts[1][0]), v0: Math.min(pts[0][1], pts[1][1]), vh: Math.abs(pts[1][1] - pts[0][1]) };
    });
    const U0 = Math.min(...boxes.map((b) => b.u0));
    let V = boxes[0].v0;
    return show.map((w, i) => {
      const b = boxes[i];
      const panel = { src: w, su: U0 - b.u0, sv: V - b.v0, label: slitLabel(wins.indexOf(w)) };
      V += b.vh + GAP;
      return panel;
    });
  }

  baseArea() {
    const p = holderProfile();
    return state.overview.available ? state.overview.area : (windowsBox(p.windows) || p.area || filmArea());
  }

  panelFor(x, y) {
    const ps = this.panels || [{ src: this.baseArea(), su: 0, sv: 0 }];
    if (ps.length === 1) return ps[0];
    let best = ps[0], bd = Infinity;
    for (const p of ps) {
      const r = p.src;
      const dx = Math.max(r.x - x, 0, x - (r.x + r.w));
      const dy = Math.max(r.y - y, 0, y - (r.y + r.h));
      const d = dx * dx + dy * dy;
      if (d < bd) { bd = d; best = p; }
    }
    return best;
  }

  toScreenIn(p, x, y) {
    const [u, v] = this.rot(x, y);
    return [this.ox + (u + p.su) * this.scale, this.oy + (v + p.sv) * this.scale];
  }

  toScreen(x, y) { return this.toScreenIn(this.panelFor(x, y), x, y); }

  rectToScreen(r) {
    const p = this.panelFor(r.x + r.w / 2, r.y + r.h / 2);
    const [ax, ay] = this.toScreenIn(p, r.x, r.y);
    const [bx, by] = this.toScreenIn(p, r.x + r.w, r.y + r.h);
    return [Math.min(ax, bx), Math.min(ay, by), Math.abs(bx - ax), Math.abs(by - ay)];
  }

  toMM(e) {
    const r = this.canvas.getBoundingClientRect();
    const sx = e.clientX - r.left;
    const sy = e.clientY - r.top;
    const ps = this.panels || [{ src: this.baseArea(), su: 0, sv: 0 }];
    let best = ps[0], bd = Infinity;
    for (const p of ps) {
      const [x0, y0, w, h] = this.rectToScreenIn(p, p.src);
      const dx = Math.max(x0 - sx, 0, sx - (x0 + w));
      const dy = Math.max(y0 - sy, 0, sy - (y0 + h));
      if (dx * dx + dy * dy < bd) { bd = dx * dx + dy * dy; best = p; }
    }
    const [x, y] = this.unrot((sx - this.ox) / this.scale - best.su, (sy - this.oy) / this.scale - best.sv);
    return { x, y, sx, sy, outside: !!best.label && bd > 4 };
  }

  // In the window views only frames inside a shown window are drawn and clickable.
  shown(rect) {
    const ps = this.panels;
    if (!ps?.[0]?.label) return true;
    const x = rect.x + rect.w / 2, y = rect.y + rect.h / 2;
    return ps.some(({ src: r }) => x >= r.x - 1 && x <= r.x + r.w + 1 && y >= r.y - 1 && y <= r.y + r.h + 1);
  }

  rectToScreenIn(p, r) {
    const [ax, ay] = this.toScreenIn(p, r.x, r.y);
    const [bx, by] = this.toScreenIn(p, r.x + r.w, r.y + r.h);
    return [Math.min(ax, bx), Math.min(ay, by), Math.abs(bx - ax), Math.abs(by - ay)];
  }

  layoutKey() {
    const p = holderProfile();
    return JSON.stringify([state.page, state.holderId, state.tool === 'area', state.windowFocus ?? 0, p.windows, this.rotation,
      state.overview.available ? state.overview.area : null]);
  }

  // Screen direction (e.g. an arrow key) as a movement in millimetres.
  screenDeltaToMM(dx, dy) { return this.unrot(dx, dy); }

  setRotation(deg) {
    this.rotation = ((deg % 360) + 360) % 360;
    setViewRotation(this.rotation);
    this.fit();
  }

  resize() {
    const r = this.canvas.getBoundingClientRect();
    if (r.width < 2 || r.height < 2) return;
    const dpr = window.devicePixelRatio || 1;
    this.canvas.width = Math.max(1, Math.round(r.width * dpr));
    this.canvas.height = Math.max(1, Math.round(r.height * dpr));
    this.dpr = dpr;
    if (!this.userMoved) this.fit();
    this.draw();
  }

  viewArea() { return this.baseArea(); }

  fit() {
    this.fitNow();
    this.draw();
  }

  // Scale and centre so all panels fill the canvas.
  fitNow() {
    this.panels = this.layoutPanels();
    this._layoutKey = this.layoutKey();
    const w = this.canvas.width / (this.dpr || 1);
    const h = this.canvas.height / (this.dpr || 1);
    if (w < 10 || h < 10) return;
    let u0 = Infinity, v0 = Infinity, u1 = -Infinity, v1 = -Infinity;
    for (const p of this.panels) {
      const a = p.src;
      for (const [x, y] of [[a.x, a.y], [a.x + a.w, a.y + a.h]]) {
        const [u, v] = this.rot(x, y);
        u0 = Math.min(u0, u + p.su); u1 = Math.max(u1, u + p.su);
        v0 = Math.min(v0, v + p.sv); v1 = Math.max(v1, v + p.sv);
      }
    }
    const top = this.panels.length > 1 || this.panels[0].label ? 18 : 0; // room for the first label
    const uw = u1 - u0, vh = v1 - v0;
    this.scale = Math.min((w - 30) / uw, (h - 30 - top) / vh);
    this.ox = (w - uw * this.scale) / 2 - u0 * this.scale;
    this.oy = (h - vh * this.scale + top) / 2 - v0 * this.scale;
    this.fitted = true;
    this.userMoved = false;
  }

  zoom(factor, sx, sy) {
    const w = this.canvas.width / this.dpr;
    const h = this.canvas.height / this.dpr;
    sx ??= w / 2; sy ??= h / 2;
    const mu = (sx - this.ox) / this.scale;
    const mv = (sy - this.oy) / this.scale;
    this.userMoved = true;
    this.scale = Math.max(0.3, Math.min(80, this.scale * factor));
    this.ox = sx - mu * this.scale;
    this.oy = sy - mv * this.scale;
    this.draw();
  }

  reveal(rect) {
    const w = this.canvas.width / this.dpr;
    const h = this.canvas.height / this.dpr;
    const [sx, sy] = this.toScreen(cx(rect), cy(rect));
    if (sx < 40 || sx > w - 40 || sy < 40 || sy > h - 40) {
      this.ox += w / 2 - sx;
      this.oy += h / 2 - sy;
      this.draw();
    }
  }

  loadImage(refit) {
    const ov = state.overview;
    if (!ov.available) { this.img = null; this.imgKey = ''; this.draw(); return; }
    const mode = state.viewMode === 'raw' ? 'raw' : state.filmType;
    // Two rolls in the holder: each slit is shown as its own film.
    const modes = twoRolls() && mode !== 'raw' ? (holderProfile().windows || []).map((_, i) => slitFilm(i).filmType).join(',') : '';
    const key = `${ov.stamp}|${mode}|${modes}`;
    if (key === this.imgKey) { if (refit) this.fit(); return; }
    this.imgKey = key;
    const img = new Image();
    img.onload = () => {
      if (this.imgKey !== key) return;
      this.img = img;
      if (refit) this.fit(); else this.draw();
    };
    img.src = api.overviewUrl(mode, ov.stamp) + (modes ? `&modes=${modes}&holder_id=${encodeURIComponent(state.holderId)}` : '');
  }

  addingSeries() {
    return state.tool === 'series' && state.addingTo ? findSeries(state.addingTo) : null;
  }

  hitHandle(p) {
    const sel = selected();
    if (!sel) return null;
    const r = sel.frame.rect;
    const corners = [[r.x, r.y], [r.x + r.w, r.y], [r.x, r.y + r.h], [r.x + r.w, r.y + r.h]];
    for (let i = 0; i < 4; i++) {
      const [hx, hy] = this.toScreen(...corners[i]);
      if (Math.abs(p.sx - hx) <= HANDLE && Math.abs(p.sy - hy) <= HANDLE) {
        const [ax, ay] = corners[3 - i];
        return { ...sel, anchor: { x: ax, y: ay } };
      }
    }
    return null;
  }

  // -- pointer -------------------------------------------------------------
  onDown(e) {
    const p = this.toMM(e);
    this.canvas.setPointerCapture(e.pointerId);
    if (e.button === 1 || e.button === 2 || this.spaceDown) {
      this.drag = { type: 'pan', sx: p.sx, sy: p.sy, ox: this.ox, oy: this.oy };
      return;
    }
    if (state.tool === 'series') { this.drag = { type: 'place', start: p, cur: p }; return; }
    if (state.tool === 'base' || state.tool === 'area' || state.tool === 'pick') { this.drag = { type: state.tool, start: p, cur: p }; return; }
    const h = p.outside ? null : this.hitHandle(p);
    if (h && this.shown(h.frame?.rect || { x: p.x, y: p.y, w: 0, h: 0 })) {
      checkpoint();
      this.drag = { type: 'resize', ...h };
      return;
    }
    const hit = p.outside ? null : hitFrame(state.series, p.x, p.y);
    if (hit && this.shown(hit.frame.rect)) {
      select(hit.series, hit.frame);
      checkpoint();
      this.drag = { type: 'move', series: hit.series, frame: hit.frame, last: p, whole: e.shiftKey, free: e.altKey };
      return;
    }
    this.drag = { type: 'pan', sx: p.sx, sy: p.sy, ox: this.ox, oy: this.oy, click: true };
  }

  onMove(e) {
    const p = this.toMM(e);
    this.mouse = p;
    const d = this.drag;
    if (d?.type === 'pan') {
      if (Math.abs(p.sx - d.sx) + Math.abs(p.sy - d.sy) > 3) this.userMoved = true;
      this.ox = d.ox + (p.sx - d.sx);
      this.oy = d.oy + (p.sy - d.sy);
      if (Math.abs(p.sx - d.sx) + Math.abs(p.sy - d.sy) > 3) d.click = false;
    } else if (d?.type === 'place' || d?.type === 'base' || d?.type === 'area' || d?.type === 'pick') {
      d.cur = p;
    } else if (d?.type === 'move') {
      const dx = p.x - d.last.x;
      const dy = p.y - d.last.y;
      if (d.whole) moveSeries(d.series, dx, dy);
      else moveFrame(d.series, d.frame, dx, dy, d.free);
      d.last = p;
      emit('geometry');
    } else if (d?.type === 'resize') {
      resizeFrame(d.series, d.frame, normRect(d.anchor, p));
      emit('geometry');
    } else {
      this.canvas.style.cursor = this.cursorFor(p);
    }
    this.updateStatus();
    this.draw();
  }

  cursorFor(p) {
    if (state.tool !== 'select') return 'crosshair';
    if (this.hitHandle(p)) return 'nwse-resize';
    return hitFrame(state.series, p.x, p.y) ? 'move' : 'grab';
  }

  onUp(e) {
    const d = this.drag;
    this.drag = null;
    if (!d) return;
    const p = this.toMM(e);
    if (d.type === 'place') this.placeFrame(d.start, p);
    else if (d.type === 'base') {
      const r = normRect(d.start, p);
      if (r.w < 0.3 || r.h < 0.3) { r.x -= 0.75; r.y -= 0.75; r.w = 1.5; r.h = 1.5; }
      emit('base-picked', r);
    } else if (d.type === 'area') {
      const r = normRect(d.start, p);
      if (r.w > 5 && r.h > 5) emit('area-drawn', roundRect(r));
    } else if (d.type === 'pick' && state.pickKind) {
      const r = normRect(d.start, p);
      if (r.w < 0.5 || r.h < 0.5) { r.x -= 1; r.y -= 1; r.w = 2; r.h = 2; } // a click: a 2 mm box
      emit('sample-picked', { kind: state.pickKind, rect: roundRect(r) });
    } else if (d.type === 'move' || d.type === 'resize') {
      emit('change');
      emit('frame-edited');
    } else if (d.type === 'pan' && d.click && state.sel) {
      select(null);
    }
    this.draw();
  }

  // The rectangle the next click/drag will create, depending on the mode.
  nextRect(start, end) {
    const series = this.addingSeries();
    const drawn = normRect(start, end);
    const hd = holder();
    const prev = series?.frames[series.frames.length - 1];
    if (drawn.w > 3 && drawn.h > 3 && (!prev || state.selectMode === 'free')) return roundRect(drawn);
    if (prev && state.selectMode !== 'free') return nextFrameRect(series, end);
    const w = prev?.rect.w ?? hd.frame_w;
    const h = prev?.rect.h ?? hd.frame_h;
    return roundRect({ x: end.x - w / 2, y: end.y - h / 2, w, h });
  }

  placeFrame(a, b) {
    let series = this.addingSeries();
    const rect = this.nextRect(a, b);
    checkpoint();
    if (!series) {
      series = newSeries({ colorIndex: state.series.length, axis: 'vertical' });
      series.reverse = !!state.export.number_reverse;
      state.series.push(series);
      state.addingTo = series.id;
      if (state.selectMode === 'free') series.lockAxis = false;
    }
    const proto = series.frames[series.frames.length - 1] || state.newFrameDefaults || null;
    const f = newFrame(rect, proto?.params || defaultParams(windowIndexOf(rect)), proto);
    series.frames.push(f);
    select(series, f);
    emit('change');
    emit('frame-added', series);
  }

  updateStatus() {
    const m = this.mouse;
    let s = m ? `x ${m.x.toFixed(1)} mm  y ${m.y.toFixed(1)} mm` : '';
    const sel = selected();
    if (sel) s += `   ·   selected ${sel.frame.rect.w.toFixed(1)} × ${sel.frame.rect.h.toFixed(1)} mm`;
    if (state.overview.available) s += `   ·   preview ${state.overview.dpi} dpi`;
    this.status.textContent = s;
  }

  onWheel(e) {
    e.preventDefault();
    const p = this.toMM(e);
    if (e.ctrlKey || e.metaKey || Math.abs(e.deltaY) >= Math.abs(e.deltaX)) {
      this.zoom(Math.exp(-e.deltaY * (e.ctrlKey ? 0.01 : 0.0015)), p.sx, p.sy);
    } else {
      this.ox -= e.deltaX; this.draw();
    }
  }

  // -- drawing ---------------------------------------------------------------
  draw() {
    if (this._raf) return;
    this._raf = requestAnimationFrame(() => { this._raf = null; this.paint(); });
  }

  line(ctx, x0, y0, x1, y1) {
    const p = this.panelFor((x0 + x1) / 2, (y0 + y1) / 2);
    const [a, b] = this.toScreenIn(p, x0, y0);
    const [c, d] = this.toScreenIn(p, x1, y1);
    ctx.moveTo(a, b); ctx.lineTo(c, d);
  }

  paint() {
    const ctx = this.ctx;
    const W = this.canvas.width / this.dpr;
    const H = this.canvas.height / this.dpr;
    ctx.setTransform(this.dpr, 0, 0, this.dpr, 0, 0);
    ctx.fillStyle = '#0f1012';
    ctx.fillRect(0, 0, W, H);
    if (this.layoutKey() !== this._layoutKey) {
      // Page, holder windows, focus or rotation changed: lay the panels out again.
      this.fitNow();
    }
    const area = this.viewArea();
    const [ax, ay, aw, ah] = this.rectToScreen(area);
    ctx.fillStyle = '#17191c';
    for (const p of this.panels) ctx.fillRect(...this.rectToScreenIn(p, p.src));
    if (this.img && state.overview.available) {
      const a = state.overview.area;
      for (const p of this.panels) {
        ctx.save();
        ctx.beginPath();
        ctx.rect(...this.rectToScreenIn(p, p.src));
        ctx.clip();
        ctx.translate(this.ox + p.su * this.scale, this.oy + p.sv * this.scale);
        ctx.rotate((this.rotation * Math.PI) / 180);
        ctx.scale(this.scale, this.scale);
        ctx.imageSmoothingQuality = 'high';
        ctx.drawImage(this.img, a.x, a.y, a.w, a.h);
        ctx.restore();
      }
    } else {
      ctx.strokeStyle = '#23262b';
      ctx.lineWidth = 1;
      ctx.beginPath();
      for (const { src: g } of this.panels) {
        for (let x = Math.ceil(g.x / 10) * 10; x <= g.x + g.w; x += 10) this.line(ctx, x, g.y, x, g.y + g.h);
        for (let y = Math.ceil(g.y / 10) * 10; y <= g.y + g.h; y += 10) this.line(ctx, g.x, y, g.x + g.w, y);
      }
      ctx.stroke();
      ctx.fillStyle = '#7d848d';
      ctx.font = '14px sans-serif';
      ctx.textAlign = 'center';
      ctx.fillText(state.overview?.available ? 'Loading the preview…' : 'Load the film holder and press Preview', ax + aw / 2, ay + Math.min(ah / 2, 60));
      ctx.textAlign = 'left';
    }
    ctx.strokeStyle = '#3d424a';
    ctx.lineWidth = 1;
    for (const p of this.panels) {
      const [px, py, pw, ph] = this.rectToScreenIn(p, p.src);
      ctx.strokeRect(px + 0.5, py + 0.5, pw, ph);
      if (p.label) {
        ctx.fillStyle = '#9aa0a6';
        ctx.font = 'bold 12px sans-serif';
        ctx.fillText(p.label, px, py - 6);
      }
    }
    this.paintWindows(ctx);
    this.paintEnds(ctx);
    const sel = selected();
    if (state.page !== 'preview' && state.page !== 'calibration') for (const series of state.series) this.paintSeries(ctx, series, sel);
    if (state.tool === 'series') this.paintPlacement(ctx);
    if (state.page === 'calibration') this.paintPicks(ctx);
    for (const t of ['base', 'area', 'pick']) {
      if (this.drag?.type !== t) continue;
      const [x, y, w, h] = this.rectToScreen(normRect(this.drag.start, this.drag.cur));
      ctx.strokeStyle = t === 'area' ? '#57b67a' : t === 'pick' ? (PICKS[state.pickKind]?.[1] || '#fff') : '#fff';
      ctx.setLineDash([4, 3]);
      ctx.lineWidth = 1.5;
      ctx.strokeRect(x, y, w, h);
      ctx.setLineDash([]);
    }
  }

  // Start / End chips at the ends of each slit on screen, matching the map
  // on the Preview page (scanner-map.js): Start is the end shown first.
  paintEnds(ctx) {
    if (state.page !== 'preview' && state.page !== 'select') return;
    const labelled = this.panels?.[0]?.label;
    const wins = (labelled ? this.panels.map((p) => p.src) : (state.page === 'preview' ? holderProfile().windows || [] : [])).filter(isSlit);
    if (!wins.length) return;
    ctx.font = 'bold 10px sans-serif';
    for (const w of wins) {
      const ends = windowEnds(w, (x, y) => this.rot(x, y));
      ends.forEach(([x, y], k) => {
        const [sx, sy] = this.toScreen(x, y);
        const [ox, oy] = this.toScreen(...ends[1 - k]);
        const len = Math.hypot(sx - ox, sy - oy) || 1;
        const nx = (sx - ox) / len, ny = (sy - oy) / len; // outwards
        const text = k === 0 ? 'START' : 'END';
        const tw = ctx.measureText(text).width + 8;
        const along = Math.abs(nx) > Math.abs(ny);
        // Just inside the slit's end, so it never covers the next slit's label.
        const cxp = sx - nx * (along ? tw / 2 + 4 : 0);
        const cyp = sy - ny * (along ? 0 : 12);
        ctx.fillStyle = k === 0 ? '#4fa3ff' : 'rgba(15,16,18,0.8)';
        ctx.strokeStyle = '#4fa3ff';
        ctx.lineWidth = 1;
        ctx.fillRect(cxp - tw / 2, cyp - 8, tw, 16);
        ctx.strokeRect(cxp - tw / 2 + 0.5, cyp - 7.5, tw - 1, 15);
        ctx.fillStyle = k === 0 ? '#0d1520' : '#9cc8ff';
        ctx.textAlign = 'center';
        ctx.fillText(text, cxp, cyp + 4);
        ctx.textAlign = 'left';
      });
    }
  }

  // Calibration samples picked so far, each in its colour with its name.
  paintPicks(ctx) {
    ctx.lineWidth = 2;
    ctx.font = 'bold 12px sans-serif';
    for (const [kind, r] of Object.entries(state.picks || {})) {
      if (!r || !PICKS[kind]) continue;
      const [name, color] = PICKS[kind];
      const [x, y, w, h] = this.rectToScreen(r);
      ctx.strokeStyle = color;
      ctx.fillStyle = color + '33';
      ctx.fillRect(x, y, w, h);
      ctx.strokeRect(x, y, w, h);
      const tw = ctx.measureText(name).width;
      ctx.fillStyle = color;
      ctx.fillRect(x, y - 16, tw + 8, 16);
      ctx.fillStyle = '#111';
      ctx.fillText(name, x + 4, y - 4);
    }
  }

  // The holder's film windows: everything else is dimmed (strongly on the
  // Preview page, lightly elsewhere) so only the rows of pictures stand out.
  // On the Calibration page nothing is dimmed: bare glass may be picked anywhere.
  paintWindows(ctx) {
    const p = holderProfile();
    const wins = p.windows?.length ? p.windows : (state.page === 'preview' && p.area ? [p.area] : []);
    if (!wins.length) return;
    if (this.panels?.[0]?.label) return; // the windows are the panels: nothing around them is shown
    const outline = state.page === 'preview' || state.page === 'calibration';
    if (state.page !== 'calibration') {
      const [vx, vy, vw, vh] = this.rectToScreen(this.viewArea());
      ctx.fillStyle = state.page === 'preview' ? 'rgba(0,0,0,0.55)' : 'rgba(0,0,0,0.35)';
      ctx.beginPath();
      ctx.rect(vx, vy, vw, vh);
      for (const w of wins) ctx.rect(...this.rectToScreen(w));
      ctx.fill('evenodd');
    }
    if (!outline) return;
    ctx.strokeStyle = '#57b67a';
    ctx.setLineDash([6, 4]);
    ctx.lineWidth = 1.5;
    ctx.fillStyle = '#57b67a';
    ctx.font = 'bold 12px sans-serif';
    wins.forEach((w, i) => {
      const [x, y, ww, hh] = this.rectToScreen(w);
      ctx.strokeRect(x, y, ww, hh);
      ctx.fillText(p.windows?.length ? `window ${i + 1}` : 'useful area', Math.min(x, x + ww) + 6, Math.min(y, y + hh) + 16);
    });
    ctx.setLineDash([]);
  }

  paintPlacement(ctx) {
    const series = this.addingSeries();
    const d = this.drag;
    if (d?.type === 'place') {
      const r = normRect(d.start, d.cur);
      if (r.w > 3 && r.h > 3 && (!series?.frames.length || state.selectMode === 'free')) {
        this.paintGhost(ctx, r, `${r.w.toFixed(1)} × ${r.h.toFixed(1)} mm`);
        return;
      }
    }
    if (!this.mouse) return;
    const r = this.nextRect(this.mouse, this.mouse);
    if (series?.frames.length && series.lockAxis && state.selectMode !== 'free') {
      const prev = series.frames[series.frames.length - 1].rect;
      ctx.strokeStyle = series.color;
      ctx.globalAlpha = 0.45;
      ctx.setLineDash([6, 6]);
      ctx.beginPath();
      if (series.axis === 'vertical') this.line(ctx, cx(prev), -2000, cx(prev), 2000);
      else this.line(ctx, -2000, cy(prev), 2000, cy(prev));
      ctx.stroke();
      ctx.setLineDash([]);
      ctx.globalAlpha = 1;
    }
    const n = series ? series.frames.length + 1 : 1;
    const label = state.selectMode === 'firstlast' && series?.frames.length === 1 ? 'last' : `${n}`;
    this.paintGhost(ctx, r, label);
  }

  paintGhost(ctx, r, label) {
    const [x, y, w, h] = this.rectToScreen(r);
    ctx.fillStyle = 'rgba(224,137,58,0.14)';
    ctx.fillRect(x, y, w, h);
    ctx.strokeStyle = '#e0893a';
    ctx.setLineDash([5, 4]);
    ctx.lineWidth = 1.5;
    ctx.strokeRect(x, y, w, h);
    ctx.setLineDash([]);
    if (label) {
      ctx.fillStyle = '#e0893a';
      ctx.font = 'bold 12px sans-serif';
      ctx.fillText(label, x + 4, y + 14);
    }
  }

  paintSeries(ctx, series, sel) {
    series.frames.forEach((f, i) => {
      if (!this.shown(f.rect)) return;
      const [x, y, w, h] = this.rectToScreen(f.rect);
      const isSel = sel && sel.frame === f;
      ctx.lineWidth = isSel ? 2.5 : 1.5;
      ctx.strokeStyle = isSel ? '#ffffff' : series.color;
      if (!f.enabled) {
        ctx.fillStyle = 'rgba(0,0,0,0.55)';
        ctx.fillRect(x, y, w, h);
        ctx.setLineDash([4, 4]);
      } else if (isSel) {
        ctx.fillStyle = 'rgba(79,163,255,0.10)';
        ctx.fillRect(x, y, w, h);
      }
      ctx.strokeRect(x, y, w, h);
      ctx.setLineDash([]);
      this.paintTop(ctx, f, isSel ? '#ffffff' : series.color);
      const label = shortLabel(series, i);
      ctx.font = `${Math.max(10, Math.min(13, this.scale * 3))}px sans-serif`;
      const tw = ctx.measureText(label).width;
      ctx.fillStyle = isSel ? '#ffffff' : series.color;
      ctx.fillRect(x, y + h - 16, tw + 8, 16);
      ctx.fillStyle = '#111';
      ctx.fillText(label, x + 4, y + h - 4);
      if (isSel) {
        ctx.fillStyle = '#fff';
        for (const [hx, hy] of [[x, y], [x + w, y], [x, y + h], [x + w, y + h]]) {
          ctx.fillRect(hx - HANDLE / 2, hy - HANDLE / 2, HANDLE, HANDLE);
        }
      }
    });
  }

  // Bar and "TOP" on the edge of the frame that is the top of the photo.
  paintTop(ctx, f, color) {
    const r = f.rect;
    const edges = {
      top: [r.x, r.y, r.x + r.w, r.y],
      bottom: [r.x, r.y + r.h, r.x + r.w, r.y + r.h],
      left: [r.x, r.y, r.x, r.y + r.h],
      right: [r.x + r.w, r.y, r.x + r.w, r.y + r.h],
    };
    const [x0, y0, x1, y1] = edges[f.up || 'top'];
    const [a, b] = this.toScreen(x0, y0);
    const [c, d] = this.toScreen(x1, y1);
    const [mx, my] = this.toScreen(cx(r), cy(r));
    const ex = (a + c) / 2;
    const ey = (b + d) / 2;
    const len = Math.hypot(mx - ex, my - ey) || 1;
    const nx = (mx - ex) / len;
    const ny = (my - ey) / len;
    const t = Math.max(3, Math.min(6, this.scale * 0.8));
    ctx.strokeStyle = color;
    ctx.globalAlpha = 0.9;
    ctx.lineWidth = t;
    ctx.beginPath();
    ctx.moveTo(a + nx * t / 2, b + ny * t / 2);
    ctx.lineTo(c + nx * t / 2, d + ny * t / 2);
    ctx.stroke();
    ctx.globalAlpha = 1;
    if (len < 18) return;
    ctx.fillStyle = color;
    ctx.font = 'bold 10px sans-serif';
    ctx.textAlign = 'center';
    ctx.fillText('TOP', ex + nx * (t + 9), ey + ny * (t + 9) + 4);
    ctx.textAlign = 'left';
  }
}

function normRect(a, b) {
  return { x: Math.min(a.x, b.x), y: Math.min(a.y, b.y), w: Math.abs(b.x - a.x), h: Math.abs(b.y - a.y) };
}

function roundRect(r) {
  const q = (v) => Math.round(v * 10) / 10;
  return { x: q(r.x), y: q(r.y), w: q(r.w), h: q(r.h) };
}
