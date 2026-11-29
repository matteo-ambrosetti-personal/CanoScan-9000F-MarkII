// Right panel, "Adjust" tab: per-frame processing settings with live preview.

import { state, emit, on, selected, frameLabel, DEFAULT_PARAMS, toast } from './state.js';
import { frameRect, frameRects } from './planner.js';
import { api, watchJob } from './api.js';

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
      root.innerHTML = '<div class="empty">Select a frame on the preview to adjust it.</div>';
      return;
    }
    const p = s.frame.params;
    root.innerHTML = `
      <div class="row"><h3 style="margin:0;flex:1">${frameLabel(s.strip, s.index)}</h3>
        <label class="row"><input type="checkbox" id="adj-enabled" ${s.frame.enabled ? 'checked' : ''}> scan</label></div>
      <div class="frame-view" id="adj-view"><span class="mono">${state.overview.available ? 'Rendering…' : 'Run a preview to see this frame'}</span></div>
      <canvas class="histo" id="adj-histo"></canvas>
      <div class="grid2">
        <select id="adj-film">
          <option value="color_negative">Colour negative</option>
          <option value="bw_negative">B&amp;W negative</option>
          <option value="slide">Slide (positive)</option>
        </select>
        <select id="adj-output"><option value="color">Colour output</option><option value="bw">B&amp;W output</option></select>
      </div>
      <div class="section">
        <div class="title">Film base &amp; levels <span id="adj-state" class="mono"></span></div>
        <div class="row">
          <button id="adj-auto" class="primary" title="Measure film base from the gaps between frames and set black/white points">Auto</button>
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
        <div class="title">Orientation</div>
        <div class="row">
          <button id="rot-l" title="Rotate left">&#x27F2; 90°</button>
          <button id="rot-r" title="Rotate right">&#x27F3; 90°</button>
          <button id="flip-h" title="Mirror horizontally">&#x21C6; Flip</button>
          <button id="flip-v" title="Mirror vertically">&#x21C5; Flip</button>
          <span class="mono" id="orient"></span>
        </div>
      </div>
      <div class="section">
        <div class="title">Sharper preview</div>
        <div class="row">
          <select id="fp-dpi"><option>600</option><option>1200</option></select>
          <button id="fp-go" title="Scan just this frame at a higher resolution for judging focus and grain">Scan this frame</button>
        </div>
      </div>
      <div class="section">
        <div class="title">Apply settings</div>
        <div class="row">
          <button id="copy-strip">To this strip</button>
          <button id="copy-all">To all frames</button>
          <button id="auto-strip" title="Run Auto on every frame of this strip, keeping other settings">Auto each frame</button>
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
      input.addEventListener('input', () => { p[key] = +input.value; out.textContent = fmt(+input.value); schedule(); });
      const reset = () => { p[key] = DEFAULT_PARAMS[key]; input.value = p[key]; out.textContent = fmt(p[key]); schedule(); };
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
    $('#adj-enabled').addEventListener('change', (e) => { s.frame.enabled = e.target.checked; emit('change'); });
    $('#adj-film').addEventListener('change', (e) => {
      p.film_type = e.target.value;
      if (p.film_type === 'bw_negative') p.output = 'bw';
      // Levels and film base belong to the previous film type: measure again.
      p.levels_low = p.levels_high = null;
      p.film_base = null;
      $('#adj-output').value = p.output;
      showMeta(p); schedule();
    });
    $('#adj-output').addEventListener('change', (e) => { p.output = e.target.value; schedule(); });
    $('#adj-auto').addEventListener('click', () => autoFrame(s.strip, s.index).then(() => { showMeta(p); schedule(0); }));
    $('#adj-pick').addEventListener('click', () => {
      if (!state.overview.available) return toast('Run a preview first.');
      state.tool = 'base';
      emit('tool');
    });
    $('#adj-reset').addEventListener('click', () => {
      for (const k of ADJUST_KEYS) p[k] = DEFAULT_PARAMS[k];
      build();
    });
    $('#rot-l').addEventListener('click', () => { p.rotate = (p.rotate + 270) % 360; showMeta(p); schedule(0); });
    $('#rot-r').addEventListener('click', () => { p.rotate = (p.rotate + 90) % 360; showMeta(p); schedule(0); });
    $('#flip-h').addEventListener('click', () => { p.flip_h = !p.flip_h; showMeta(p); schedule(0); });
    $('#flip-v').addEventListener('click', () => { p.flip_v = !p.flip_v; showMeta(p); schedule(0); });
    $('#copy-strip').addEventListener('click', () => copyTo(s, [s.strip]));
    $('#copy-all').addEventListener('click', () => copyTo(s, state.strips));
    $('#auto-strip').addEventListener('click', async () => {
      for (let i = 0; i < s.strip.frames.length; i++) await autoFrame(s.strip, i);
      showMeta(p); schedule(0);
      toast(`Auto levels set on ${s.strip.frames.length} frames.`);
    });
    $('#fp-go').addEventListener('click', () => framePreview(s, +$('#fp-dpi').value));
  }

  function copyTo(s, strips) {
    let n = 0;
    for (const st of strips) {
      for (const f of st.frames) {
        if (f === s.frame) continue;
        f.params = structuredClone(s.frame.params);
        n++;
      }
    }
    toast(`Settings copied to ${n} frame${n === 1 ? '' : 's'}.`);
    emit('change');
  }

  function showMeta(p) {
    const st = root.querySelector('#adj-state');
    if (!st) return;
    const locked = p.levels_low && p.levels_high;
    st.textContent = locked ? 'locked' : 'auto per frame';
    const sw = root.querySelector('#adj-swatch');
    if (p.film_base) {
      const c = p.film_base.map((v) => Math.round(255 * Math.pow(Math.min(1, v), 1 / 2.2)));
      sw.style.background = `rgb(${c.join(',')})`;
      sw.style.visibility = 'visible';
    } else sw.style.visibility = 'hidden';
    const lv = root.querySelector('#adj-levels');
    const fmt = (a) => (a ? a.map((v) => v.toFixed(3)).join(' / ') : 'auto');
    lv.textContent = `base ${p.film_base ? fmt(p.film_base) : 'not measured'} · low ${fmt(p.levels_low)} · high ${fmt(p.levels_high)}`;
    root.querySelector('#orient').textContent = `${p.rotate}°${p.flip_h ? ' ⇆' : ''}${p.flip_v ? ' ⇅' : ''}`;
  }

  async function autoFrame(strip, index) {
    if (!state.overview.available) { toast('Run a preview first.'); return; }
    const f = strip.frames[index];
    try {
      const res = await api.analyze({
        rect: frameRect(strip, index), params: f.params, frame_id: f.id, strip_rects: frameRects(strip),
      });
      f.params.film_base = res.film_base;
      f.params.levels_low = res.levels_low;
      f.params.levels_high = res.levels_high;
    } catch (e) { toast(e.message, true); }
  }

  async function framePreview(s, dpi) {
    if (!state.device) return toast('No scanner selected.', true);
    const btn = root.querySelector('#fp-go');
    btn.disabled = true;
    try {
      const job = await api.framePreview({
        device: state.device, frame_id: s.frame.id, rect: frameRect(s.strip, s.index), dpi,
        color: s.frame.params.film_type !== 'bw_negative',
      });
      const fin = await watchJob(job.id, (j) => { btn.textContent = `Scanning ${Math.round(j.progress * 100)}%`; });
      if (fin.status === 'error') toast(fin.error, true);
      schedule(0);
    } catch (e) { toast(e.message, true); }
    finally { btn.disabled = false; btn.textContent = 'Scan this frame'; }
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
        rect: frameRect(s.strip, s.index), params: s.frame.params, frame_id: s.frame.id, max_px: 900,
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

  // Film base picked on the canvas.
  on('base-picked', async (rect) => {
    const s = selected();
    state.tool = 'select';
    emit('tool');
    if (!s) return;
    try {
      const res = await api.analyze({ rect: frameRect(s.strip, s.index), params: { ...s.frame.params, film_base: null }, frame_id: s.frame.id, base_rect: rect });
      for (const f of s.strip.frames) {
        f.params.film_base = res.film_base;
        if (f === s.frame) { f.params.levels_low = res.levels_low; f.params.levels_high = res.levels_high; }
        else { f.params.levels_low = null; f.params.levels_high = null; }
      }
      toast('Film base sampled and applied to the whole strip.');
      showMeta(s.frame.params);
      schedule(0);
    } catch (e) { toast(e.message, true); }
  });

  on('selection', build);
  on('overview', () => build());
  on('frame-edited', () => schedule());
  on('params-replaced', build);
  build();
}
