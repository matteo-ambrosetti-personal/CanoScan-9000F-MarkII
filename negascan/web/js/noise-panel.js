// Export page: how noise removal went, frame by frame.
// - "Noise by pass": the random noise left after each pass, measured from how
//   the passes differ (odd against even), with a fit a/sqrt(n), the goal and
//   the passes the fit says the goal needs.
// - The same 3 mm of the frame at 100% after each pass (a slider).
// - The matrix export: one cell per quality and noise level.

import { info } from './state.js';

const SERIES = '#3987e5'; // dark categorical slot 1 (validated against the panel surface)
const pct = (v, d = 2) => `${(v * 100).toFixed(d)}%`;
let tableHidden = false; // the noise table shows unless the user hides it (kept across redraws)

// Least-squares a in noise(n) = a / sqrt(n), over the measured passes.
export function fitNoise(points) {
  const pts = points.filter((p) => p.n >= 2 && Number.isFinite(p.v));
  if (!pts.length) return null;
  const a = pts.reduce((s, p) => s + p.v / Math.sqrt(p.n), 0) / pts.reduce((s, p) => s + 1 / p.n, 0);
  return a > 0 ? a : null;
}

export function passesFor(a, goal) {
  return a && goal ? Math.max(1, Math.ceil((a / goal) ** 2)) : null;
}

function points(item) {
  return (item.noise_log || []).filter((e) => !e.rejected && e.measured != null).map((e) => ({ n: e.pass, v: e.measured }));
}

function niceStep(max) {
  const raw = max / 4;
  const mag = 10 ** Math.floor(Math.log10(raw));
  return [1, 2, 2.5, 5, 10].map((m) => m * mag).find((s) => s >= raw) || raw;
}

// The chart for one frame's item. Returns an element. The chart is drawn at the
// width it gets on screen (and again when that changes), so its text stays 11 px.
export function noiseChart(item) {
  const pts = points(item);
  const a = fitNoise(pts);
  const goal = item.noise_goal || null;
  const need = passesFor(a, goal);
  const last = Math.max(1, ...pts.map((p) => p.n), item.passes || 1);
  const xmax = Math.max(last, Math.min(16, need || 0), item.max_passes || 0, 4);
  const ymaxData = Math.max(a || 0, goal || 0, ...pts.map((p) => p.v)) * 1.12 || 0.01;
  const step = niceStep(ymaxData);
  const ymax = Math.ceil(ymaxData / step) * step;
  const lastPt = pts[pts.length - 1];
  const H = 240, L = 48, R = 24, T = 26, B = 30;
  let W = 600;
  const x = (n) => L + ((n - 1) / Math.max(1, xmax - 1)) * (W - L - R);
  const y = (v) => T + (1 - v / ymax) * (H - T - B);

  function plot() {
    // Every point gets its value (asked for); one decimal when the points are close together.
    const spacing = (W - L - R) / Math.max(1, xmax - 1);
    const short = (v) => pct(v, spacing >= 46 ? 2 : 1);
    let grid = '';
    for (let v = 0; v <= ymax + 1e-9; v += step) {
      grid += `<line class="nc-grid" x1="${L}" x2="${W - R}" y1="${y(v)}" y2="${y(v)}"/><text class="nc-tick" x="${L - 6}" y="${y(v) + 4}" text-anchor="end">${(v * 100).toFixed(step * 100 < 1 ? 1 : 0)}%</text>`;
    }
    const every = spacing < 22 ? 2 : 1;
    for (let n = 1; n <= xmax; n += every) grid += `<text class="nc-tick" x="${x(n)}" y="${H - B + 16}" text-anchor="middle">${n}</text>`;
    let fit = '';
    if (a) {
      const d = [];
      for (let k = 0; k <= 80; k++) {
        const n = 1 + (k / 80) * (xmax - 1);
        d.push(`${k ? 'L' : 'M'}${x(n).toFixed(1)},${y(a / Math.sqrt(n)).toFixed(1)}`);
      }
      fit = `<path class="nc-fit" d="${d.join(' ')}" stroke="${SERIES}"/>`;
    }
    // The goal's label sits at the left, where the curve is well above it (the last points end near the goal).
    const goalLine = goal ? `<line class="nc-goal" x1="${L}" x2="${W - R}" y1="${y(goal)}" y2="${y(goal)}"/>
      <text class="nc-label" x="${L + 6}" y="${y(goal) + 14 > H - B - 3 ? y(goal) - 6 : y(goal) + 14}">goal ${pct(goal, 1)}</text>` : '';
    const right = need && x(need) > W - R - 70;
    const needMark = need && need <= xmax ? `<line class="nc-need" x1="${x(need)}" x2="${x(need)}" y1="${T - 10}" y2="${H - B}"/>
      <text class="nc-label" x="${x(need) + (right ? -4 : 4)}" y="${T - 12}" text-anchor="${right ? 'end' : 'start'}">${need} passes</text>` : '';
    const dots = pts.map((p) => `<circle class="nc-dot" cx="${x(p.n)}" cy="${y(p.v)}" r="4.5" fill="${SERIES}"/>`).join('');
    // Values above the points (the curve falls to the right, so above is clear of the line);
    // when the points are close, every other one below, so neighbours don't run into each other.
    const alternate = spacing < 38;
    const labels = pts.map((p) => {
      const px = x(p.n);
      const anchor = px > W - R - 18 ? 'end' : 'middle';
      const below = alternate && p.n % 2 === 0;
      return `<text class="nc-label${p === lastPt ? ' strong' : ''}" x="${anchor === 'end' ? px + 6 : px}" y="${below ? y(p.v) + 19 : y(p.v) - 10}" text-anchor="${anchor}">${short(p.v)}</text>`;
    }).join('');
    return `${grid}
      <line class="nc-axis" x1="${L}" x2="${W - R}" y1="${H - B}" y2="${H - B}"/>
      <text class="nc-tick" x="${(L + W - R) / 2}" y="${H - 2}" text-anchor="middle">passes</text>
      ${goalLine}${needMark}${fit}${dots}${labels}
      <line class="nc-cross hidden" x1="0" x2="0" y1="${T}" y2="${H - B}"/>
      <rect class="nc-hit" x="${L}" y="${T}" width="${W - L - R}" height="${H - T - B}"/>`;
  }

  const wrap = document.createElement('div');
  wrap.className = 'noise-chart';
  wrap.innerHTML = `
    <div class="nc-head">
      <span class="nc-legend"><svg width="14" height="10"><circle cx="7" cy="5" r="4" fill="${SERIES}"/></svg> measured after each pass</span>
      <span class="nc-legend"><svg width="18" height="10"><line x1="1" x2="17" y1="5" y2="5" stroke="${SERIES}" stroke-width="2"/></svg> fit a/√n${a ? ` (one pass ${pct(a, 1)})` : ''}</span>
      ${info('Random noise left in the average, in the noisiest colour, on 2400 ppi pixels of film. Measured by averaging the odd and the even passes separately: they differ only by noise. The fit is how noise from independent passes falls (1/√n); where it meets the goal is how many passes the goal needs.')}
      <button class="small" data-act="table">Hide table</button>
    </div>
    <div class="nc-main">
      <div class="nc-plot">
        <svg viewBox="0 0 ${W} ${H}" role="img" aria-label="Noise left after each pass" tabindex="0">${plot()}</svg>
        <div class="nc-tip hidden"></div>
      </div>
      <div class="nc-table-wrap"><table class="nc-table"><thead><tr><th scope="col">Passes</th><th scope="col">Measured</th><th scope="col">Fit</th></tr></thead><tbody></tbody></table></div>
    </div>
    <div class="nc-summary"></div>`;
  const summary = wrap.querySelector('.nc-summary');
  const most = item.max_passes || null;
  summary.textContent = !pts.length ? 'Measured from the second pass on.'
    : !need ? `${pct(lastPt.v)} after ${lastPt.n} passes.`
      : need <= last ? `Goal reached (${pct(goal, 1)}): ${pct(lastPt.v)} after ${lastPt.n} passes.`
        : most && need > most ? `The goal (${pct(goal, 1)}) needs about ${need} passes, more than the ${most} allowed: ${pct(lastPt.v)} after ${lastPt.n}. Allow more passes (Custom) or accept a higher goal.`
          : `About ${need} passes reach the goal (${pct(goal, 1)}): ${pct(lastPt.v)} after ${lastPt.n} passes.`;
  // The table beside the chart, one row per pass (predicted passes greyed), shown unless hidden.
  const body = wrap.querySelector('tbody');
  const upto = Math.max(last, need && need <= 16 ? need : 0);
  for (let n = 1; n <= upto; n++) {
    const m = pts.find((p) => p.n === n);
    const tr = document.createElement('tr');
    if (n > last) tr.className = 'muted';
    const th = document.createElement('th'); th.scope = 'row'; th.textContent = String(n); tr.appendChild(th);
    for (const t of [m ? pct(m.v) : '–', a ? pct(a / Math.sqrt(n)) : '–']) {
      const td = document.createElement('td'); td.textContent = t; tr.appendChild(td);
    }
    body.appendChild(tr);
  }
  const tableBtn = wrap.querySelector('[data-act=table]');
  const tableBox = wrap.querySelector('.nc-table-wrap');
  if (tableHidden) { tableBox.classList.add('hidden'); tableBtn.textContent = 'Show table'; }
  tableBtn.addEventListener('click', () => {
    tableHidden = tableBox.classList.toggle('hidden');
    tableBtn.textContent = tableHidden ? 'Show table' : 'Hide table';
  });
  // Hover / keyboard: a crosshair that snaps to a pass, with both values.
  const svg = wrap.querySelector('.nc-plot svg'); // (the legend has little svgs too)
  const tip = wrap.querySelector('.nc-tip');
  let cur = null;
  const show = (n) => {
    cur = Math.max(1, Math.min(xmax, n));
    const cross = svg.querySelector('.nc-cross');
    cross.setAttribute('x1', x(cur)); cross.setAttribute('x2', x(cur)); cross.classList.remove('hidden');
    const m = pts.find((p) => p.n === cur);
    tip.replaceChildren();
    const head = document.createElement('div'); head.className = 'nc-tip-head'; head.textContent = `After ${cur} pass${cur === 1 ? '' : 'es'}`;
    tip.appendChild(head);
    for (const [label, v, key] of [['measured', m?.v, 'dot'], ['fit', a ? a / Math.sqrt(cur) : null, 'line']]) {
      if (v == null) continue;
      const row = document.createElement('div');
      row.innerHTML = `<span class="nc-key ${key}" style="--c:${SERIES}"></span><b></b> <span class="muted"></span>`;
      row.querySelector('b').textContent = pct(v);
      row.querySelector('.muted').textContent = label;
      tip.appendChild(row);
    }
    const r = svg.getBoundingClientRect();
    const px = (x(cur) / W) * r.width;
    tip.style.left = `${Math.max(0, Math.min(r.width - 140, px + 10))}px`;
    tip.classList.remove('hidden');
  };
  const hide = () => { svg.querySelector('.nc-cross')?.classList.add('hidden'); tip.classList.add('hidden'); };
  svg.addEventListener('pointermove', (e) => {
    const r = svg.getBoundingClientRect();
    const sx = ((e.clientX - r.left) / r.width) * W;
    show(Math.round(1 + ((sx - L) / (W - L - R)) * (xmax - 1)));
  });
  svg.addEventListener('pointerleave', hide);
  svg.addEventListener('blur', hide);
  svg.addEventListener('keydown', (e) => {
    if (e.key === 'ArrowRight' || e.key === 'ArrowLeft') { e.preventDefault(); show((cur ?? 1) + (e.key === 'ArrowRight' ? 1 : -1)); }
  });
  svg.addEventListener('focus', () => show(cur ?? last));
  // Redraw at the real width (1 unit = 1 px), so labels neither shrink nor collide.
  if (typeof ResizeObserver !== 'undefined') {
    let seen = false;
    const ro = new ResizeObserver(([entry]) => {
      const w = Math.round(entry.contentRect.width);
      if (!wrap.isConnected) { if (seen) ro.disconnect(); return; } // redrawn: this chart is gone
      seen = true;
      if (w < 200 || Math.abs(w - W) < 2) return;
      W = w;
      svg.setAttribute('viewBox', `0 0 ${W} ${H}`);
      svg.innerHTML = plot();
    });
    ro.observe(wrap.querySelector('.nc-plot')); // a box (an <svg> reports its drawing's size, not its own)
  }
  return wrap;
}

// Where a spot of the frame (fractions, scanner orientation) shows on the rendered
// picture (rotated, mirrored, inset), and back. ``p``: the frame's effective params.
function geom(p) {
  const inset = Math.min(0.45, Math.max(0, (p?.crop_inset || 0) / 100));
  const k = (((p?.rotate || 0) / 90) % 4 + 4) % 4;
  return { inset, k, fh: !!p?.flip_h, fv: !!p?.flip_v };
}
export function toPicture(p, fx, fy) {
  const g = geom(p);
  let x = (fx - g.inset) / (1 - 2 * g.inset), y = (fy - g.inset) / (1 - 2 * g.inset);
  for (let i = 0; i < g.k; i++) [x, y] = [1 - y, x]; // a quarter turn clockwise
  if (g.fh) x = 1 - x;
  if (g.fv) y = 1 - y;
  return [x, y];
}
export function fromPicture(p, u, v) {
  const g = geom(p);
  let x = g.fh ? 1 - u : u, y = g.fv ? 1 - v : v;
  for (let i = 0; i < g.k; i++) [x, y] = [y, 1 - x];
  return [g.inset + x * (1 - 2 * g.inset), g.inset + y * (1 - 2 * g.inset)];
}

// Query string for the chosen spot (none: the centre pictures made during the scan).
export function spotQuery(spot) {
  return spot ? `?fx=${spot.fx.toFixed(4)}&fy=${spot.fy.toFixed(4)}` : '';
}

// The 100% crops after each pass, with a slider. ``state`` keeps the chosen pass, zoom and
// spot across redraws. ``frame``: { thumb, params, rect } of the frame, to choose the spot on.
export function passViewer(jobId, item, state, frame = null) {
  const crops = item.crops || [];
  const el = document.createElement('div');
  el.className = 'pass-viewer';
  if (!crops.length) { el.innerHTML = '<div class="muted">The picture after each pass appears here as the passes come in.</div>'; return el; }
  const n = state.n && crops.includes(state.n) ? state.n : crops[crops.length - 1];
  const canPick = !!(item.spot && frame?.thumb && frame.rect);
  const spot = canPick ? state.spot : null;
  const url = (k) => `/api/jobs/${jobId}/passes/${encodeURIComponent(item.frame_id)}/${k}.jpg${spotQuery(spot)}`;
  const noiseAt = (k) => (item.noise_log || []).find((e) => e.pass === k)?.measured;
  const where = canPick ? (spot ? 'the spot you chose' : 'the centre of the frame') : 'the centre of the frame';
  el.innerHTML = `
    <div class="pv-head">
      <span>After <b class="pv-n">${n}</b> pass${n === 1 ? '' : 'es'} <span class="muted pv-noise">${noiseAt(n) != null ? `· noise ${pct(noiseAt(n))}` : ''}</span></span>
      <input type="range" min="0" max="${crops.length - 1}" value="${crops.indexOf(n)}" class="pv-slider" aria-label="Number of passes averaged">
      <button class="small ${state.actual ? 'on' : ''}" data-act="zoom" title="Show at 100% (every scanned pixel) or fitted">100%</button>
      ${info(`3 mm of the frame (${where}) after 1, 2, 3... passes. Between passes NegaScan only: scans the frame again, lines the new pass up with the first (to a fraction of a pixel), measures how it differs from the others, and adds it to the running average. Nothing else is done to the picture.`)}
    </div>
    <div class="pv-body">
      <div class="pv-pic ${state.actual ? 'actual' : ''}"><img alt="The frame after the chosen number of passes" src="${url(n)}"></div>
      ${canPick ? `<div class="pv-where">
        <div class="muted">Where to look</div>
        <div class="pv-map" tabindex="0" role="button" aria-label="Choose the part of the frame to look at: click or drag"><img src="${frame.thumb}" alt="" draggable="false"><span class="pv-box"></span></div>
        <button class="link" data-act="centre" ${spot ? '' : 'disabled'}>Centre</button>
      </div>` : (item.spot === false ? '<div class="muted pv-where">Not enough free disk to keep this frame\'s passes: only the centre can be shown.</div>' : '')}
    </div>
    <div class="pv-thumbs">${crops.map((k) => `<button class="${k === n ? 'sel' : ''}" data-k="${k}" title="After ${k} pass${k === 1 ? '' : 'es'}"><img src="${url(k)}" alt=""><span>${k}</span></button>`).join('')}</div>`;
  const pick = (k) => {
    state.n = k;
    el.querySelector('.pv-pic img').src = url(k);
    el.querySelector('.pv-n').textContent = k;
    el.querySelector('.pv-noise').textContent = noiseAt(k) != null ? `· noise ${pct(noiseAt(k))}` : '';
    for (const b of el.querySelectorAll('.pv-thumbs button')) b.classList.toggle('sel', +b.dataset.k === k);
  };
  el.querySelector('.pv-slider').addEventListener('input', (e) => pick(crops[+e.target.value]));
  for (const b of el.querySelectorAll('.pv-thumbs button')) b.addEventListener('click', () => { pick(+b.dataset.k); el.querySelector('.pv-slider').value = crops.indexOf(+b.dataset.k); });
  el.querySelector('[data-act=zoom]').addEventListener('click', (e) => {
    state.actual = !state.actual;
    e.target.classList.toggle('on', state.actual);
    el.querySelector('.pv-pic').classList.toggle('actual', state.actual);
  });
  if (canPick) wireSpot(el, state, frame, () => {
    el.querySelector('.pv-pic img').src = url(state.n || n);
    for (const b of el.querySelectorAll('.pv-thumbs button')) b.querySelector('img').src = url(+b.dataset.k);
    el.querySelector('[data-act=centre]').disabled = !state.spot;
    state.onSpot?.();
  });
  return el;
}

// The little frame picture with a 3 mm box: click or drag to move it, arrow keys to nudge.
function wireSpot(el, state, frame, changed) {
  const map = el.querySelector('.pv-map');
  const box = el.querySelector('.pv-box');
  const p = frame.params || {};
  const turned = ((p.rotate || 0) / 90) % 2 === 1;
  const inset = 1 - 2 * Math.min(0.45, (p.crop_inset || 0) / 100);
  const wmm = (turned ? frame.rect.h : frame.rect.w) * inset, hmm = (turned ? frame.rect.w : frame.rect.h) * inset;
  const bw = Math.min(1, 3 / wmm), bh = Math.min(1, 3 / hmm);
  const clamp = (v, half) => Math.min(1 - half, Math.max(half, v));
  let uv = state.spot ? toPicture(p, state.spot.fx, state.spot.fy) : [0.5, 0.5];
  const place = () => {
    uv = [clamp(uv[0], bw / 2), clamp(uv[1], bh / 2)];
    Object.assign(box.style, { left: `${(uv[0] - bw / 2) * 100}%`, top: `${(uv[1] - bh / 2) * 100}%`, width: `${bw * 100}%`, height: `${bh * 100}%` });
  };
  const commit = () => {
    const [fx, fy] = fromPicture(p, uv[0], uv[1]);
    state.spot = Math.abs(uv[0] - 0.5) < 1e-3 && Math.abs(uv[1] - 0.5) < 1e-3 ? null : { fx, fy };
    changed();
  };
  const at = (e) => {
    const r = map.getBoundingClientRect();
    uv = [(e.clientX - r.left) / r.width, (e.clientY - r.top) / r.height];
    place();
  };
  let dragging = false;
  map.addEventListener('pointerdown', (e) => { dragging = true; map.setPointerCapture(e.pointerId); at(e); });
  map.addEventListener('pointermove', (e) => { if (dragging) at(e); });
  map.addEventListener('pointerup', () => { if (dragging) { dragging = false; commit(); } });
  map.addEventListener('keydown', (e) => {
    const d = { ArrowLeft: [-1, 0], ArrowRight: [1, 0], ArrowUp: [0, -1], ArrowDown: [0, 1] }[e.key];
    if (!d) return;
    e.preventDefault();
    uv = [uv[0] + d[0] * bw / 2, uv[1] + d[1] * bh / 2];
    place(); commit();
  });
  el.querySelector('[data-act=centre]').addEventListener('click', () => { uv = [0.5, 0.5]; place(); commit(); });
  place();
}

// Matrix export: quality rises from left to right, noise removal from bottom to top,
// so the top right cell is the best of both. Each cell: the same 3 mm of film.
// ``labels``: { quality(k), level(k), qualityOrder: [...], levelOrder: [...] }.
export function matrixGrid(jobId, items, labels, spot = null) {
  const cols = items.filter((it) => it.matrix?.length);
  const el = document.createElement('div');
  el.className = 'matrix';
  if (!cols.length) return el;
  const rank = (order, k) => { const i = (order || []).indexOf(k); return i < 0 ? 999 : i; };
  cols.sort((a, b) => rank(labels.qualityOrder, a.matrix[0].quality) - rank(labels.qualityOrder, b.matrix[0].quality));
  const levels = [];
  for (const it of cols) for (const c of it.matrix) if (!levels.includes(c.level)) levels.push(c.level);
  levels.sort((a, b) => rank(labels.levelOrder, b) - rank(labels.levelOrder, a)); // strongest on top
  const table = document.createElement('table');
  const head = document.createElement('tr');
  const corner = document.createElement('th');
  corner.className = 'mx-axes';
  corner.innerHTML = '<span>quality →</span><span>noise removal ↑</span>';
  head.appendChild(corner);
  for (const it of cols) { const th = document.createElement('th'); th.textContent = labels.quality(it.matrix[0].quality); head.appendChild(th); }
  table.appendChild(head);
  for (const level of levels) {
    const tr = document.createElement('tr');
    const th = document.createElement('th');
    th.textContent = labels.level(level);
    tr.appendChild(th);
    for (const it of cols) {
      const td = document.createElement('td');
      const c = it.matrix.find((m) => m.level === level);
      if (c) {
        const img = document.createElement('img');
        img.src = `/api/jobs/${jobId}/passes/${encodeURIComponent(it.frame_id)}/${c.passes}.jpg${it.spot ? spotQuery(spot) : ''}`;
        img.alt = `${labels.quality(c.quality)}, ${labels.level(c.level)}`;
        img.title = c.file;
        const cap = document.createElement('div');
        cap.className = 'mono';
        cap.textContent = `${c.passes} pass${c.passes === 1 ? '' : 'es'}${c.noise_left != null ? ` · ${pct(c.noise_left, 1)}` : ''} · ${Math.floor(c.seconds / 60)}:${String(c.seconds % 60).padStart(2, '0')} · ${c.mb} MB`;
        td.append(img, cap);
      } else td.textContent = it.status === 'done' ? '–' : '…';
      tr.appendChild(td);
    }
    table.appendChild(tr);
  }
  el.appendChild(table);
  return el;
}
