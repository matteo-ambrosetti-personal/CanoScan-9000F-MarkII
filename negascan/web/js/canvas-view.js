// Canvas: scan area, preview image and the marked frames.
// Tools: select (move / resize), series (mark frames one after another),
// base (sample the film base).

import {
  state, emit, on, holder, select, selected, filmArea, defaultParams, seriesNumber, findSeries, checkpoint,
} from './state.js';
import {
  hitFrame, newSeries, newFrame, nextFrameRect, moveFrame, moveSeries, resizeFrame, cx, cy,
} from './planner.js';
import { api } from './api.js';

const HANDLE = 8; // px

export class CanvasView {
  constructor(canvas) {
    this.canvas = canvas;
    this.ctx = canvas.getContext('2d');
    this.scale = 2;
    this.ox = 20;
    this.oy = 20;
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
      const hit = hitFrame(state.series, p.x, p.y);
      if (hit) { select(hit.series, hit.frame); emit('open-editor'); } else this.fit();
    });
    canvas.addEventListener('contextmenu', (e) => e.preventDefault());
    for (const evt of ['change', 'selection', 'tool', 'geometry']) on(evt, () => this.draw());
    on('overview', () => this.loadImage(true));
    on('viewmode', () => this.loadImage(false));
    this.resize();
  }

  resize() {
    const r = this.canvas.getBoundingClientRect();
    const dpr = window.devicePixelRatio || 1;
    this.canvas.width = Math.max(1, Math.round(r.width * dpr));
    this.canvas.height = Math.max(1, Math.round(r.height * dpr));
    this.dpr = dpr;
    if (!this.fitted) this.fit();
    this.draw();
  }

  fit() {
    const area = state.overview.available ? state.overview.area : filmArea();
    const w = this.canvas.width / this.dpr;
    const h = this.canvas.height / this.dpr;
    if (w < 10 || h < 10) return;
    this.scale = Math.min((w - 30) / area.w, (h - 30) / area.h);
    this.ox = (w - area.w * this.scale) / 2 - area.x * this.scale;
    this.oy = (h - area.h * this.scale) / 2 - area.y * this.scale;
    this.fitted = true;
    this.draw();
  }

  zoom(factor, sx, sy) {
    const w = this.canvas.width / this.dpr;
    const h = this.canvas.height / this.dpr;
    sx ??= w / 2; sy ??= h / 2;
    const mx = (sx - this.ox) / this.scale;
    const my = (sy - this.oy) / this.scale;
    this.scale = Math.max(0.3, Math.min(80, this.scale * factor));
    this.ox = sx - mx * this.scale;
    this.oy = sy - my * this.scale;
    this.draw();
  }

  // Centre the view on a frame (used by the filmstrip).
  reveal(rect) {
    const w = this.canvas.width / this.dpr;
    const h = this.canvas.height / this.dpr;
    const sx = this.ox + cx(rect) * this.scale;
    const sy = this.oy + cy(rect) * this.scale;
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
    const key = `${ov.stamp}|${mode}`;
    if (key === this.imgKey) return;
    this.imgKey = key;
    const img = new Image();
    img.onload = () => {
      if (this.imgKey !== key) return;
      this.img = img;
      if (refit) this.fit(); else this.draw();
    };
    img.src = api.overviewUrl(mode, ov.stamp);
  }

  toMM(e) {
    const r = this.canvas.getBoundingClientRect();
    const sx = e.clientX - r.left;
    const sy = e.clientY - r.top;
    return { x: (sx - this.ox) / this.scale, y: (sy - this.oy) / this.scale, sx, sy };
  }

  addingSeries() {
    return state.tool === 'series' && state.addingTo ? findSeries(state.addingTo) : null;
  }

  // Which corner handle of the selected frame is under the pointer.
  hitHandle(p) {
    const sel = selected();
    if (!sel) return null;
    const r = sel.frame.rect;
    const tol = HANDLE / this.scale;
    const corners = [[r.x, r.y], [r.x + r.w, r.y], [r.x, r.y + r.h], [r.x + r.w, r.y + r.h]];
    for (let i = 0; i < 4; i++) {
      const [hx, hy] = corners[i];
      if (Math.abs(p.x - hx) <= tol && Math.abs(p.y - hy) <= tol) {
        const [ax, ay] = corners[3 - i]; // opposite corner stays put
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
    if (state.tool === 'base') { this.drag = { type: 'base', start: p, cur: p }; return; }
    const h = this.hitHandle(p);
    if (h) {
      checkpoint();
      this.drag = { type: 'resize', ...h };
      return;
    }
    const hit = hitFrame(state.series, p.x, p.y);
    if (hit) {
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
      this.ox = d.ox + (p.sx - d.sx);
      this.oy = d.oy + (p.sy - d.sy);
      if (Math.abs(p.sx - d.sx) + Math.abs(p.sy - d.sy) > 3) d.click = false;
    } else if (d?.type === 'place' || d?.type === 'base') {
      d.cur = p;
    } else if (d?.type === 'move') {
      const dx = p.x - d.last.x;
      const dy = p.y - d.last.y;
      if (d.whole) moveSeries(d.series, dx, dy);
      else moveFrame(d.series, d.frame, dx, dy, d.free);
      d.last = p;
      emit('geometry');
    } else if (d?.type === 'resize') {
      const r = normRect(d.anchor, p);
      resizeFrame(d.series, d.frame, r);
      emit('geometry');
    } else {
      this.canvas.style.cursor = this.cursorFor(p);
    }
    this.updateStatus();
    this.draw();
  }

  cursorFor(p) {
    if (state.tool !== 'select') return 'crosshair';
    const h = this.hitHandle(p);
    if (h) return (h.anchor.x < p.x) === (h.anchor.y < p.y) ? 'nwse-resize' : 'nesw-resize';
    const hit = hitFrame(state.series, p.x, p.y);
    if (hit) return hit.series.lockAxis ? (hit.series.axis === 'vertical' ? 'ns-resize' : 'ew-resize') : 'move';
    return 'grab';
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
    } else if (d.type === 'move' || d.type === 'resize') {
      emit('change');
      emit('frame-edited');
    } else if (d.type === 'pan' && d.click && state.sel) {
      select(null);
    }
    this.draw();
  }

  // Series tool: the first frame is drawn (or placed at the holder's size),
  // every next click adds a frame of the same size.
  placeFrame(a, b) {
    let series = this.addingSeries();
    const drawn = normRect(a, b);
    checkpoint();
    if (!series || !series.frames.length) {
      const hd = holder();
      let rect;
      if (drawn.w > 3 && drawn.h > 3) rect = roundRect(drawn);
      else rect = roundRect({ x: a.x - hd.frame_w / 2, y: a.y - hd.frame_h / 2, w: hd.frame_w, h: hd.frame_h });
      if (!series) {
        series = newSeries({ colorIndex: state.series.length, axis: rect.h >= rect.w ? 'vertical' : 'horizontal' });
        state.series.push(series);
        state.addingTo = series.id;
      }
      const f = newFrame(rect, defaultParams(), state.newFrameDefaults);
      series.frames.push(f);
      select(series, f);
    } else {
      const rect = nextFrameRect(series, b);
      const proto = series.frames[series.frames.length - 1];
      const f = newFrame(rect, proto.params, proto);
      series.frames.push(f);
      select(series, f);
    }
    emit('change');
    emit('frame-added', series);
  }

  updateStatus() {
    const m = this.mouse;
    let s = m ? `x ${m.x.toFixed(1)} mm  y ${m.y.toFixed(1)} mm` : '';
    const sel = selected();
    if (sel) {
      const r = sel.frame.rect;
      s += `   ·   selected ${r.w.toFixed(1)} × ${r.h.toFixed(1)} mm`;
    }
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

  rectToScreen(r) {
    return [this.ox + r.x * this.scale, this.oy + r.y * this.scale, r.w * this.scale, r.h * this.scale];
  }

  paint() {
    const ctx = this.ctx;
    const W = this.canvas.width / this.dpr;
    const H = this.canvas.height / this.dpr;
    ctx.setTransform(this.dpr, 0, 0, this.dpr, 0, 0);
    ctx.fillStyle = '#0f1012';
    ctx.fillRect(0, 0, W, H);

    const area = filmArea();
    const [ax, ay, aw, ah] = this.rectToScreen(area);
    ctx.fillStyle = '#17191c';
    ctx.fillRect(ax, ay, aw, ah);
    if (this.img && state.overview.available) {
      const [ix, iy, iw, ih] = this.rectToScreen(state.overview.area);
      ctx.imageSmoothingQuality = 'high';
      ctx.drawImage(this.img, ix, iy, iw, ih);
    } else {
      ctx.strokeStyle = '#23262b';
      ctx.lineWidth = 1;
      ctx.beginPath();
      for (let x = Math.ceil(area.x / 10) * 10; x <= area.x + area.w; x += 10) {
        const sx = this.ox + x * this.scale; ctx.moveTo(sx, ay); ctx.lineTo(sx, ay + ah);
      }
      for (let y = Math.ceil(area.y / 10) * 10; y <= area.y + area.h; y += 10) {
        const sy = this.oy + y * this.scale; ctx.moveTo(ax, sy); ctx.lineTo(ax + aw, sy);
      }
      ctx.stroke();
      ctx.fillStyle = '#7d848d';
      ctx.font = '14px sans-serif';
      ctx.textAlign = 'center';
      ctx.fillText('Step 1: load the film holder and press Preview', ax + aw / 2, ay + Math.min(ah / 2, 60));
      ctx.textAlign = 'left';
    }
    ctx.strokeStyle = '#3d424a';
    ctx.lineWidth = 1;
    ctx.strokeRect(ax + 0.5, ay + 0.5, aw, ah);

    const sel = selected();
    for (const series of state.series) this.paintSeries(ctx, series, sel);
    if (state.tool === 'series') this.paintPlacement(ctx);
    if (this.drag?.type === 'base') {
      const [x, y, w, h] = this.rectToScreen(normRect(this.drag.start, this.drag.cur));
      ctx.strokeStyle = '#fff';
      ctx.setLineDash([3, 3]);
      ctx.strokeRect(x, y, w, h);
      ctx.setLineDash([]);
    }
  }

  // Ghost of the frame the next click will create.
  paintPlacement(ctx) {
    const series = this.addingSeries();
    const d = this.drag;
    if (d?.type === 'place' && (!series || !series.frames.length)) {
      const r = normRect(d.start, d.cur);
      if (r.w > 3 && r.h > 3) { this.paintGhost(ctx, r, `${r.w.toFixed(1)} × ${r.h.toFixed(1)} mm`); return; }
    }
    if (!this.mouse) return;
    let r;
    if (series && series.frames.length) {
      r = nextFrameRect(series, this.mouse);
      if (series.lockAxis) {
        // Guide line along the locked column / row.
        const prev = series.frames[series.frames.length - 1].rect;
        ctx.strokeStyle = series.color;
        ctx.globalAlpha = 0.45;
        ctx.setLineDash([6, 6]);
        ctx.beginPath();
        if (series.axis === 'vertical') {
          const sx = this.ox + cx(prev) * this.scale;
          ctx.moveTo(sx, 0); ctx.lineTo(sx, this.canvas.height);
        } else {
          const sy = this.oy + cy(prev) * this.scale;
          ctx.moveTo(0, sy); ctx.lineTo(this.canvas.width, sy);
        }
        ctx.stroke();
        ctx.setLineDash([]);
        ctx.globalAlpha = 1;
      }
    } else {
      const hd = holder();
      r = { x: this.mouse.x - hd.frame_w / 2, y: this.mouse.y - hd.frame_h / 2, w: hd.frame_w, h: hd.frame_h };
    }
    const n = series ? series.frames.length + 1 : 1;
    this.paintGhost(ctx, r, `${n}`);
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
    const n = seriesNumber(series);
    series.frames.forEach((f, i) => {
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
      this.paintTop(ctx, series, f.up || series.up, x, y, w, h, isSel);
      const label = `${n}·${i + 1}`;
      ctx.font = `${Math.max(10, Math.min(14, this.scale * 3))}px sans-serif`;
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

  // Bar and "TOP" on the edge that is the top of the photo.
  paintTop(ctx, series, up, x, y, w, h, isSel) {
    const t = Math.max(3, Math.min(6, this.scale * 0.8));
    ctx.fillStyle = isSel ? '#ffffff' : series.color;
    ctx.globalAlpha = 0.9;
    if (up === 'top') ctx.fillRect(x, y, w, t);
    else if (up === 'bottom') ctx.fillRect(x, y + h - t, w, t);
    else if (up === 'left') ctx.fillRect(x, y, t, h);
    else ctx.fillRect(x + w - t, y, t, h);
    ctx.globalAlpha = 1;
    if (Math.min(w, h) < 40) return;
    ctx.save();
    ctx.font = 'bold 10px sans-serif';
    ctx.fillStyle = isSel ? '#ffffff' : series.color;
    ctx.textAlign = 'center';
    if (up === 'top') ctx.fillText('TOP', x + w / 2, y + t + 11);
    else if (up === 'bottom') ctx.fillText('TOP', x + w / 2, y + h - t - 4);
    else {
      ctx.translate(up === 'left' ? x + t + 11 : x + w - t - 11, y + h / 2);
      ctx.rotate(up === 'left' ? -Math.PI / 2 : Math.PI / 2);
      ctx.fillText('TOP', 0, 0);
    }
    ctx.restore();
  }
}

function normRect(a, b) {
  return { x: Math.min(a.x, b.x), y: Math.min(a.y, b.y), w: Math.abs(b.x - a.x), h: Math.abs(b.y - a.y) };
}

function roundRect(r) {
  const q = (v) => Math.round(v * 10) / 10;
  return { x: q(r.x), y: q(r.y), w: q(r.w), h: q(r.h) };
}
