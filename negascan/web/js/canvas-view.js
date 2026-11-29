// Canvas showing the scan area, the preview image and the planned frames.
// Handles zoom/pan, adding strips (first frame, last frame), dragging and
// resizing frames, and picking the film base.

import { state, emit, on, holder, select, selected, filmArea, defaultParams, stripNumber } from './state.js';
import { frameRect, hitFrame, makeStrip, baseCenter } from './planner.js';
import { api } from './api.js';

const HANDLE = 7; // px

export class CanvasView {
  constructor(canvas) {
    this.canvas = canvas;
    this.ctx = canvas.getContext('2d');
    this.scale = 2; // px per mm
    this.ox = 20;
    this.oy = 20;
    this.img = null;
    this.imgKey = '';
    this.mouse = null; // mm
    this.drag = null;
    this.baseRect = null;
    this.status = document.getElementById('stage-status');
    new ResizeObserver(() => this.resize()).observe(canvas);
    canvas.addEventListener('pointerdown', (e) => this.onDown(e));
    canvas.addEventListener('pointermove', (e) => this.onMove(e));
    canvas.addEventListener('pointerup', (e) => this.onUp(e));
    canvas.addEventListener('pointerleave', () => { this.mouse = null; this.draw(); });
    canvas.addEventListener('wheel', (e) => this.onWheel(e), { passive: false });
    canvas.addEventListener('dblclick', () => this.fit());
    on('change', () => this.draw());
    on('selection', () => this.draw());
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

  // Fit the preview (or the scan area) into the canvas.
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

  loadImage(refit) {
    const ov = state.overview;
    if (!ov.available) { this.img = null; this.draw(); return; }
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

  // -- interaction ---------------------------------------------------------
  hitHandle(p) {
    const sel = selected();
    if (!sel) return null;
    const r = frameRect(sel.strip, sel.index);
    const tol = HANDLE / this.scale;
    for (const [cx, cy] of [[r.x, r.y], [r.x + r.w, r.y], [r.x, r.y + r.h], [r.x + r.w, r.y + r.h]]) {
      if (Math.abs(p.x - cx) <= tol && Math.abs(p.y - cy) <= tol) return sel;
    }
    return null;
  }

  onDown(e) {
    const p = this.toMM(e);
    this.canvas.setPointerCapture(e.pointerId);
    if (e.button === 1 || e.button === 2 || e.altKey) {
      this.drag = { type: 'pan', sx: p.sx, sy: p.sy, ox: this.ox, oy: this.oy };
      return;
    }
    if (state.tool === 'add') {
      this.drag = { type: 'draw', start: p, cur: p };
      return;
    }
    if (state.tool === 'base') {
      this.drag = { type: 'base', start: p, cur: p };
      return;
    }
    const h = this.hitHandle(p);
    if (h) {
      this.drag = { type: 'resize', strip: h.strip, index: h.index };
      return;
    }
    const hit = hitFrame(state.strips, p.x, p.y);
    if (hit) {
      select(hit.strip, hit.index);
      const s = hit.strip;
      const f = s.frames[hit.index];
      this.drag = {
        type: 'move', strip: s, index: hit.index, start: p, moved: false, whole: e.shiftKey,
        first: { ...s.first }, last: { ...s.last }, dx: f.dx, dy: f.dy,
      };
      return;
    }
    this.drag = { type: 'pan', sx: p.sx, sy: p.sy, ox: this.ox, oy: this.oy };
  }

  onMove(e) {
    const p = this.toMM(e);
    this.mouse = p;
    const d = this.drag;
    if (d?.type === 'pan') {
      this.ox = d.ox + (p.sx - d.sx);
      this.oy = d.oy + (p.sy - d.sy);
    } else if (d?.type === 'draw' || d?.type === 'base') {
      d.cur = p;
    } else if (d?.type === 'move') {
      const dx = p.x - d.start.x;
      const dy = p.y - d.start.y;
      if (Math.abs(dx) + Math.abs(dy) > 0.05) d.moved = true;
      const s = d.strip;
      const last = s.count - 1;
      if (d.whole) {
        s.first = { cx: d.first.cx + dx, cy: d.first.cy + dy };
        s.last = { cx: d.last.cx + dx, cy: d.last.cy + dy };
      } else if (d.index === 0) {
        s.first = { cx: d.first.cx + dx, cy: d.first.cy + dy };
        if (s.count === 1) s.last = { ...s.first };
      } else if (d.index === last) {
        s.last = { cx: d.last.cx + dx, cy: d.last.cy + dy };
      } else {
        s.frames[d.index].dx = d.dx + dx;
        s.frames[d.index].dy = d.dy + dy;
      }
      emit('geometry');
    } else if (d?.type === 'resize') {
      const s = d.strip;
      const c = baseCenter(s, d.index);
      const f = s.frames[d.index];
      s.w = Math.max(2, Math.round(2 * Math.abs(p.x - (c.cx + f.dx)) * 10) / 10);
      s.h = Math.max(2, Math.round(2 * Math.abs(p.y - (c.cy + f.dy)) * 10) / 10);
      emit('geometry');
    } else {
      this.canvas.style.cursor = this.cursorFor(p);
    }
    this.updateStatus();
    this.draw();
  }

  cursorFor(p) {
    if (state.tool === 'add' || state.tool === 'base') return 'crosshair';
    if (this.hitHandle(p)) return 'nwse-resize';
    if (hitFrame(state.strips, p.x, p.y)) return 'move';
    return 'grab';
  }

  onUp(e) {
    const d = this.drag;
    this.drag = null;
    if (!d) return;
    const p = this.toMM(e);
    if (d.type === 'draw') this.placeFrame(d.start, p);
    else if (d.type === 'base') {
      const r = normRect(d.start, p);
      if (r.w < 0.3 || r.h < 0.3) { r.x -= 0.75; r.y -= 0.75; r.w = 1.5; r.h = 1.5; }
      emit('base-picked', r);
    } else if (d.type === 'move' || d.type === 'resize') {
      emit('change');
      emit('frame-edited');
    }
    this.draw();
  }

  // First click: first frame. Second click: last frame -> create strip.
  placeFrame(a, b) {
    const hd = holder();
    let w = hd.frame_w;
    let h = hd.frame_h;
    let c = { cx: a.x, cy: a.y };
    const r = normRect(a, b);
    if (r.w > 3 && r.h > 3) { // drew a custom size
      w = Math.round(r.w * 10) / 10; h = Math.round(r.h * 10) / 10;
      c = { cx: r.x + r.w / 2, cy: r.y + r.h / 2 };
    } else if (state.pendingFirst) {
      w = state.pendingFirst.w; h = state.pendingFirst.h;
    }
    if (!state.pendingFirst) {
      state.pendingFirst = { ...c, w, h };
      emit('tool');
      return;
    }
    const first = state.pendingFirst;
    state.pendingFirst = null;
    const dist = Math.hypot(c.cx - first.cx, c.cy - first.cy);
    const guess = dist < 1 ? 1 : Math.max(2, Math.round(dist / hd.pitch) + 1);
    const strip = makeStrip({
      first: { cx: first.cx, cy: first.cy }, last: c, w: first.w, h: first.h,
      count: guess, params: defaultParams(), colorIndex: state.strips.length,
    });
    state.strips.push(strip);
    state.tool = 'select';
    emit('tool');
    select(strip, 0);
    emit('change');
    emit('strip-added', strip);
  }

  updateStatus() {
    const m = this.mouse;
    let s = m ? `x ${m.x.toFixed(1)} mm  y ${m.y.toFixed(1)} mm` : '';
    if (state.overview.available) s += `   ·   preview ${state.overview.dpi} dpi`;
    s += `   ·   zoom ${(this.scale * 25.4 / 96 * 100).toFixed(0)}%`;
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
      // 10 mm grid helps planning before the first preview.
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
      ctx.fillStyle = '#5d636b';
      ctx.font = '13px sans-serif';
      ctx.textAlign = 'center';
      ctx.fillText('Press Preview to scan the film holder', ax + aw / 2, ay + Math.min(ah / 2, 60));
      ctx.textAlign = 'left';
    }
    ctx.strokeStyle = '#3d424a';
    ctx.lineWidth = 1;
    ctx.strokeRect(ax + 0.5, ay + 0.5, aw, ah);

    const sel = selected();
    for (const strip of state.strips) this.paintStrip(ctx, strip, sel);

    // Ghost frame while adding a strip.
    const hd = holder();
    if (state.tool === 'add' && hd) {
      if (state.pendingFirst) {
        const f = state.pendingFirst;
        this.paintGhost(ctx, { x: f.cx - f.w / 2, y: f.cy - f.h / 2, w: f.w, h: f.h }, '1');
      }
      const d = this.drag;
      if (d?.type === 'draw') {
        const r = normRect(d.start, d.cur);
        if (r.w > 3 && r.h > 3) this.paintGhost(ctx, r, '');
      } else if (this.mouse) {
        const w = state.pendingFirst?.w ?? hd.frame_w;
        const h = state.pendingFirst?.h ?? hd.frame_h;
        this.paintGhost(ctx, { x: this.mouse.x - w / 2, y: this.mouse.y - h / 2, w, h }, state.pendingFirst ? 'last' : '1');
        if (state.pendingFirst) {
          ctx.setLineDash([4, 4]);
          ctx.strokeStyle = '#e0893a';
          ctx.beginPath();
          ctx.moveTo(this.ox + state.pendingFirst.cx * this.scale, this.oy + state.pendingFirst.cy * this.scale);
          ctx.lineTo(this.mouse.sx, this.mouse.sy);
          ctx.stroke();
          ctx.setLineDash([]);
        }
      }
    }
    if (this.drag?.type === 'base') {
      const [x, y, w, h] = this.rectToScreen(normRect(this.drag.start, this.drag.cur));
      ctx.strokeStyle = '#fff';
      ctx.setLineDash([3, 3]);
      ctx.strokeRect(x, y, w, h);
      ctx.setLineDash([]);
    }
  }

  paintGhost(ctx, r, label) {
    const [x, y, w, h] = this.rectToScreen(r);
    ctx.fillStyle = 'rgba(224,137,58,0.12)';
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

  paintStrip(ctx, strip, sel) {
    const n = stripNumber(strip);
    // Axis line through the frame centres.
    ctx.strokeStyle = strip.color;
    ctx.globalAlpha = 0.5;
    ctx.setLineDash([2, 4]);
    ctx.beginPath();
    ctx.moveTo(this.ox + strip.first.cx * this.scale, this.oy + strip.first.cy * this.scale);
    ctx.lineTo(this.ox + strip.last.cx * this.scale, this.oy + strip.last.cy * this.scale);
    ctx.stroke();
    ctx.setLineDash([]);
    ctx.globalAlpha = 1;
    strip.frames.forEach((f, i) => {
      const r = frameRect(strip, i);
      const [x, y, w, h] = this.rectToScreen(r);
      const isSel = sel && sel.strip === strip && sel.index === i;
      const endpoint = i === 0 || i === strip.count - 1;
      ctx.lineWidth = isSel ? 2.5 : endpoint ? 2 : 1.25;
      ctx.strokeStyle = isSel ? '#ffffff' : strip.color;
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
      // Label
      const label = `${n}·${i + 1}`;
      ctx.font = `${Math.max(10, Math.min(14, this.scale * 3))}px sans-serif`;
      const tw = ctx.measureText(label).width;
      ctx.fillStyle = isSel ? '#ffffff' : strip.color;
      ctx.fillRect(x, y, tw + 8, 16);
      ctx.fillStyle = '#111';
      ctx.fillText(label, x + 4, y + 12);
      if (isSel) {
        ctx.fillStyle = '#fff';
        for (const [hx, hy] of [[x, y], [x + w, y], [x, y + h], [x + w, y + h]]) {
          ctx.fillRect(hx - HANDLE / 2, hy - HANDLE / 2, HANDLE, HANDLE);
        }
      }
    });
  }
}

function normRect(a, b) {
  return { x: Math.min(a.x, b.x), y: Math.min(a.y, b.y), w: Math.abs(b.x - a.x), h: Math.abs(b.y - a.y) };
}
