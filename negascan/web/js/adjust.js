// Right panel, "Adjust" tab: per-frame processing settings with live preview.

import { state, emit, on, selected, frameLabel, DEFAULT_PARAMS, toast, checkpoint } from './state.js';
import { effectiveParams } from './planner.js';
import { api, watchJob } from './api.js';
import { scanFrames } from './export-panel.js';

const SLIDERS = [
  ['exposure', 'Exposure', -3, 3, 0.05, (v) => (v > 0 ? '+' : '') + v.toFixed(2)],
  ['brightness', 'Brightness', -1, 1, 0.01, (v) => Math.round(v * 100)],
  ['contrast', 'Contrast', -1, 1, 0.01, (v) => Math.round(v * 100)],
  ['gamma', 'Gamma', 0.3, 3, 0.01, (v) => v.toFixed(2)],
  ['black', 'Black point', 0, 0.4, 0.005, (v) => Math.round(v * 100)],
  ['white', 'White point', 0.6, 1, 0.005, (v) => Math.round(v * 100)],
  ['temperature', 'Temperature', -1, 1, 0.01, (v) => Math.round(v * 100)],
  ['tint', 'Tint', -1, 1, 0.01, (v) => Math.round(v * 100)],
  ['saturation', 'Saturation', 0, 2, 0.01, (v) => Math.round(v * 100) + '%'],
  ['sharpen', 'Sharpen', 0, 2, 0.05, (v) => v.toFixed(2)],
  ['crop_inset', 'Crop inset', 0, 15, 0.5, (v) => v.toFixed(1) + '%'],
];
const ADJUST_KEYS = SLIDERS.map((s) => s[0]);
const UP_LABELS = [['top', '▲'], ['right', '▶'], ['bottom', '▼'], ['left', '◀']];

export function initAdjust() {
  const root = document.getElementById('tab-adjust');
  let reqSeq = 0;
  let timer = null;
  let shownFrame = null;

  function build() {
    const s = selected();
    if (s?.frame !== shownFrame) root.scrollTop = 0;
    shownFrame = s?.frame || null;
    if (!s) {
      root.innerHTML = `<div class="empty">${state.series.length
        ? 'Select a frame (on the preview or in the filmstrip) to adjust it.'
        : 'Mark frames first: press <b>+ Series</b> on the left.'}</div>`;
      return;
    }
    const p = s.frame.params;
    root.innerHTML = `
      <div class="row"><h3 style="margin:0;flex:1">${frameLabel(s.series, s.index)}</h3>
        <label class="row" title="Include this frame when scanning everything"><input type="checkbox" id="adj-enabled" ${s.frame.enabled ? 'checked' : ''}> include</label></div>
      <div class="frame-view" id="adj-view"><span class="mono">${state.overview.available ? 'Rendering…' : 'Run a preview to see this frame'}</span></div>
      <canvas class="histo" id="adj-histo"></canvas>
      <button class="primary" id="adj-export" title="Scan and save just this frame with the settings of the Scan & export tab">Export this frame</button>
      <div class="grid2">
        <select id="adj-film">
          <option value="color_negative">Colour negative</option>
          <option value="bw_negative">B&amp;W negative</option>
          <option value="slide">Slide (positive)</option>
        </select>
        <select id="adj-output"><option value="color">Colour output</option><option value="bw">B&amp;W output</option></select>
      </div>
      <div class="section">
        <div class="title">Orientation of Series ${state.series.indexOf(s.series) + 1}</div>
        <div class="row">
          <span class="muted">Top of photos</span>
          <div class="seg mini" id="adj-up">${UP_LABELS.map(([v, t]) => `<button data-up="${v}" class="${s.series.up === v ? 'on' : ''}">${t}</button>`).join('')}</div>
          <label class="row"><input type="checkbox" id="adj-mirror" ${s.series.mirror ? 'checked' : ''}> Mirror</label>
        </div>
      </div>
      <div class="section">
        <div class="title">Film base &amp; levels <span id="adj-state" class="mono"></span></div>
        <div class="row">
          <button id="adj-auto" title="Measure the film base between frames and set black and white points">Auto</button>
          <button id="adj-pick" title="Drag a box over unexposed film on the preview">Pick film base</button>
          <span class="swatch" id="adj-swatch" title="Film base colour"></span>
        </div>
        <div class="mono" id="adj-levels"></div>
      </div>
      <div class="section">
        <div class="title">Tone &amp; colour <button class="small" id="adj-reset">Reset</button></div>
        <div id="adj-sliders"></div>
      </div>
      <div class="section">
        <div class="title">Sharper preview</div>
        <div class="row">
          <select id="fp-dpi"><option>600</option><option>1200</option></select>
          <button id="fp-go" title="Scan just this frame at a higher resolution to judge focus and grain">Scan preview of this frame</button>
        </div>
      </div>
      <div class="section">
        <div class="title">Use these settings for</div>
        <div class="row">
          <button id="copy-strip">This series</button>
          <button id="copy-all">All frames</button>
          <button id="auto-strip" title="Run Auto on every frame of this series">Auto each frame</button>
        </div>
      </div>`;
    root.querySelector('#adj-film').value = p.film_type;
    root.querySelector('#adj-output').value = p.output;
    const sl = root.querySelector('#adj-sliders');
    for (const [key, label, min, max, step, fmt] of SLIDERS) {
      const row = document.createElement('div');
      row.className = 'slider';
      row.innerHTML = `<label for="sl-${key}">${label}</label><input type="range" id="sl-${key}" min="${min}" max="${max}" step="${step}" value="${p[key]}"><output title="Click to reset">${fmt(+p[key])}</output>`;
      const input = row.querySelector('input');
      const out = row.querySelector('output');
      input.addEventListener('pointerdown', checkpoint);
      input.addEventListener('input', () => { p[key] = +input.value; out.textContent = fmt(+input.value); schedule(); });
      input.addEventListener('change', () => emit('params-changed'));
      const reset = () => { checkpoint(); p[key] = DEFAULT_PARAMS[key]; input.value = p[key]; out.textContent = fmt(p[key]); schedule(); emit('params-changed'); };
      out.addEventListener('click', reset);
      input.addEventListener('dblclick', reset);
      sl.appendChild(row);
    }
    wire(s);
    showMeta(p);
    schedule(0);
  }

  function wire(s) {
    const p = s.frame.params;
    const $ = (id) => root.querySelector(id);
    $('#adj-enabled').addEventListener('change', (e) => { checkpoint(); s.frame.enabled = e.target.checked; emit('change'); });
    $('#adj-export').addEventListener('click', () => scanFrames([s], $('#adj-export')));
    $('#adj-film').addEventListener('change', (e) => {
      checkpoint();
      p.film_type = e.target.value;
      if (p.film_type === 'bw_negative') p.output = 'bw';
      // Levels and film base belong to the previous film type: measure again.
      p.levels_low = p.levels_high = null;
      p.film_base = null;
      $('#adj-output').value = p.output;
      showMeta(p); schedule(); emit('params-changed');
    });
    $('#adj-output').addEventListener('change', (e) => { checkpoint(); p.output = e.target.value; schedule(); emit('params-changed'); });
    for (const b of root.querySelectorAll('#adj-up [data-up]')) {
      b.addEventListener('click', () => { checkpoint(); s.series.up = b.dataset.up; emit('change'); build(); emit('frame-edited'); });
    }
    $('#adj-mirror').addEventListener('change', (e) => { checkpoint(); s.series.mirror = e.target.checked; emit('change'); schedule(0); emit('frame-edited'); });
    $('#adj-auto').addEventListener('click', () => autoFrame(s.series, s.frame, true).then(() => { showMeta(p); schedule(0); emit('params-changed'); }));
    $('#adj-pick').addEventListener('click', () => {
      if (!state.overview.available) return toast('Run a preview first.');
      state.tool = 'base';
      emit('tool');
    });
    $('#adj-reset').addEventListener('click', () => {
      checkpoint();
      for (const k of ADJUST_KEYS) p[k] = DEFAULT_PARAMS[k];
      build(); emit('params-changed');
    });
    $('#copy-strip').addEventListener('click', () => copyTo(s, [s.series]));
    $('#copy-all').addEventListener('click', () => copyTo(s, state.series));
    $('#auto-strip').addEventListener('click', async () => {
      checkpoint();
      for (const f of s.series.frames) await autoFrame(s.series, f, false);
      showMeta(p); schedule(0); emit('params-changed');
      toast(`Auto levels set on ${s.series.frames.length} frames.`);
    });
    $('#fp-go').addEventListener('click', () => framePreview(s, +$('#fp-dpi').value));
  }

  function copyTo(s, seriesList) {
    checkpoint();
    let n = 0;
    for (const st of seriesList) {
      for (const f of st.frames) {
        if (f === s.frame) continue;
        f.params = structuredClone(s.frame.params);
        n++;
      }
    }
    toast(`Settings copied to ${n} frame${n === 1 ? '' : 's'}.`);
    emit('change');
    emit('params-changed');
  }

  function showMeta(p) {
    const st = root.querySelector('#adj-state');
    if (!st) return;
    const locked = p.levels_low && p.levels_high;
    st.textContent = locked ? 'set by Auto' : 'automatic';
    const sw = root.querySelector('#adj-swatch');
    if (p.film_base) {
      const c = p.film_base.map((v) => Math.round(255 * Math.pow(Math.min(1, v), 1 / 2.2)));
      sw.style.background = `rgb(${c.join(',')})`;
      sw.style.visibility = 'visible';
    } else sw.style.visibility = 'hidden';
    const fmt = (a) => (a ? a.map((v) => v.toFixed(3)).join(' / ') : 'auto');
    root.querySelector('#adj-levels').textContent = `base ${p.film_base ? fmt(p.film_base) : 'not measured'} · low ${fmt(p.levels_low)} · high ${fmt(p.levels_high)}`;
  }

  async function autoFrame(series, frame, verbose) {
    if (!state.overview.available) { toast('Run a preview first.'); return; }
    try {
      const res = await api.analyze({
        rect: frame.rect, params: frame.params, frame_id: frame.id, strip_rects: series.frames.map((f) => f.rect),
      });
      frame.params.film_base = res.film_base;
      frame.params.levels_low = res.levels_low;
      frame.params.levels_high = res.levels_high;
      if (verbose && res.base_source === 'rejected') {
        toast('The film between the frames looks too dark to be clear film base, so it was ignored. Check that the frames sit on the film, or use Pick film base.', true);
      }
    } catch (e) { toast(e.message, true); }
  }

  async function framePreview(s, dpi) {
    if (!state.device) return toast('No scanner selected.', true);
    const btn = root.querySelector('#fp-go');
    btn.disabled = true;
    try {
      const job = await api.framePreview({
        device: state.device, frame_id: s.frame.id, rect: s.frame.rect, dpi,
        color: s.frame.params.film_type !== 'bw_negative',
      });
      const fin = await watchJob(job.id, (j) => { btn.textContent = `Scanning ${Math.round(j.progress * 100)}%`; });
      if (fin.status === 'error') toast(fin.error, true);
      schedule(0);
    } catch (e) { toast(e.message, true); }
    finally { btn.disabled = false; btn.textContent = 'Scan preview of this frame'; }
  }

  function schedule(delay = 120) {
    clearTimeout(timer);
    timer = setTimeout(renderPreview, delay);
  }

  async function renderPreview() {
    const s = selected();
    if (!s || !state.overview.available) return;
    const view = root.querySelector('#adj-view');
    if (!view) return;
    const id = ++reqSeq;
    view.classList.add('loading');
    try {
      const res = await api.render({
        rect: s.frame.rect, params: effectiveParams(s.series, s.frame), frame_id: s.frame.id, max_px: 900,
      });
      if (id !== reqSeq) return;
      let img = view.querySelector('img');
      if (!img) { view.innerHTML = '<img alt="frame preview"><span class="badge"></span>'; img = view.querySelector('img'); }
      img.src = res.image;
      view.querySelector('.badge').textContent = `${res.source === 'frame' ? 'frame scan' : 'preview'} ${res.source_dpi} dpi`;
      drawHisto(res.histogram);
    } catch (e) {
      if (id === reqSeq) view.innerHTML = `<span class="mono">${e.message}</span>`;
    } finally {
      if (id === reqSeq) view.classList.remove('loading');
    }
  }

  function drawHisto(h) {
    const c = root.querySelector('#adj-histo');
    if (!c || !h) return;
    const dpr = window.devicePixelRatio || 1;
    const W = (c.width = c.clientWidth * dpr);
    const H = (c.height = c.clientHeight * dpr);
    const ctx = c.getContext('2d');
    ctx.clearRect(0, 0, W, H);
    const max = Math.max(1, ...['r', 'g', 'b'].flatMap((k) => h[k].slice(1, -1)));
    ctx.globalCompositeOperation = 'lighter';
    for (const [k, col] of [['r', '#c0392b'], ['g', '#27ae60'], ['b', '#2e6fd8']]) {
      ctx.fillStyle = col;
      ctx.beginPath();
      ctx.moveTo(0, H);
      h[k].forEach((v, i) => ctx.lineTo((i / (h[k].length - 1)) * W, H - Math.min(1, v / max) * H * 0.95));
      ctx.lineTo(W, H);
      ctx.fill();
    }
    ctx.globalCompositeOperation = 'source-over';
  }

  // Film base picked on the canvas: applies to the whole series.
  on('base-picked', async (rect) => {
    const s = selected();
    state.tool = 'select';
    emit('tool');
    if (!s) return;
    try {
      const res = await api.analyze({ rect: s.frame.rect, params: { ...s.frame.params, film_base: null }, frame_id: s.frame.id, base_rect: rect });
      if (res.base_source === 'rejected' || !res.film_base) {
        toast('That spot is too dark (or too bright) to be clear film. Pick a box on the unexposed film between two frames.', true);
        return;
      }
      checkpoint();
      for (const f of s.series.frames) {
        f.params.film_base = res.film_base;
        if (f === s.frame) { f.params.levels_low = res.levels_low; f.params.levels_high = res.levels_high; }
        else { f.params.levels_low = null; f.params.levels_high = null; }
      }
      toast('Film base sampled and applied to the whole series.');
      showMeta(s.frame.params);
      schedule(0);
      emit('params-changed');
    } catch (e) { toast(e.message, true); }
  });

  // Orientation may also be changed from the series card: keep the buttons in step.
  on('change', () => {
    const s = selected();
    if (!s) return;
    for (const b of root.querySelectorAll('#adj-up [data-up]')) b.classList.toggle('on', b.dataset.up === s.series.up);
    const m = root.querySelector('#adj-mirror');
    if (m) m.checked = !!s.series.mirror;
    const en = root.querySelector('#adj-enabled');
    if (en) en.checked = s.frame.enabled;
  });
  on('selection', build);
  on('overview', () => build());
  on('frame-edited', () => schedule());
  build();
}
