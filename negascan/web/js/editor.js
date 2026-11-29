// Full-screen frame editor: a large picture on the left, every setting of the
// frame on the right, so you never have to choose between seeing the picture
// and seeing the controls.

import { state, emit, on, selected, select, frameLabel, seriesNumber, allFrames, DEFAULT_PARAMS, toast, checkpoint } from './state.js';
import { effectiveParams, ROTATE_CW, ROTATE_CCW, matchSize, resizeFrame, DEFAULT_EXPORT, cx, cy } from './planner.js';
import { api, watchJob } from './api.js';
import { scanFrames } from './export-panel.js';

export const SLIDERS = [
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
const NOISE_SLIDERS = [
  ['denoise_chroma', 'Colour noise', 0, 1, 0.05, (v) => (v === 0 ? 'off' : Math.round(v * 100) + '%')],
  ['denoise_luma', 'Smoothing', 0, 1, 0.05, (v) => (v === 0 ? 'off' : Math.round(v * 100) + '%')],
];
const COLOUR_KEYS = ['film_type', 'output', 'film_base', 'levels_low', 'levels_high', ...SLIDERS.map((s) => s[0])];
const NOISE_KEYS = ['denoise_chroma', 'denoise_luma', 'despeckle'];
const UP_NAMES = { top: 'top edge', right: 'right edge', bottom: 'bottom edge', left: 'left edge' };
const FORMATS = [['tiff16', 'TIFF 16-bit'], ['tiff8', 'TIFF 8-bit'], ['jpeg', 'JPEG'], ['png', 'PNG']];

export function initEditor() {
  const root = document.getElementById('editor');
  let cur = null; // { series, frame, index }
  let timer = null;
  let reqSeq = 0;
  let showRaw = false;
  let actual = false; // 100% view

  function open() {
    const s = selected();
    if (!s) return toast('Select a frame first.');
    cur = s;
    root.classList.remove('hidden');
    document.body.classList.add('editing');
    build();
  }

  function close() {
    root.classList.add('hidden');
    document.body.classList.remove('editing');
    cur = null;
    emit('change');
  }

  function go(delta) {
    const all = allFrames();
    const k = all.findIndex((x) => x.frame === cur?.frame);
    const nx = all[(k + delta + all.length) % all.length];
    if (!nx) return;
    select(nx.series, nx.frame);
    cur = { series: nx.series, frame: nx.frame, index: nx.series.frames.indexOf(nx.frame) };
    build();
  }

  function build() {
    const { series, frame, index } = cur;
    const p = frame.params;
    const ex = frame.export;
    const r = frame.rect;
    const dpis = state.caps?.resolutions?.filter((d) => d >= 300) || [300, 600, 1200, 2400, 4800];
    const total = allFrames().length;
    const pos = allFrames().findIndex((x) => x.frame === frame) + 1;
    root.innerHTML = `
      <header class="ed-bar">
        <button id="ed-prev" title="Previous frame (←)">◀</button>
        <div class="ed-title"><b>${frameLabel(series, index)}</b> <span class="muted">${pos} of ${total}</span></div>
        <button id="ed-next" title="Next frame (→)">▶</button>
        <div class="spacer"></div>
        <div class="seg"><button id="ed-after" class="${showRaw ? '' : 'on'}">Positive</button><button id="ed-before" class="${showRaw ? 'on' : ''}" title="The scanned negative, before inversion">Negative</button></div>
        <div class="seg"><button id="ed-fit" class="${actual ? '' : 'on'}">Fit</button><button id="ed-100" class="${actual ? 'on' : ''}">100%</button></div>
        <select id="ed-fp-dpi" title="Resolution for a sharper preview of this frame"><option>600</option><option>1200</option></select>
        <button id="ed-fp" title="Scan just this frame at a higher resolution, to judge focus, grain and noise">Sharper preview</button>
        <button id="ed-export" class="primary" title="Scan and save this frame now">Export this frame</button>
        <button id="ed-close" title="Back to the overview (Esc)">Close</button>
      </header>
      <div class="ed-body">
        <div class="ed-view">
          <div class="ed-pic ${actual ? 'actual' : ''}" id="ed-pic"><span class="mono">${state.overview.available ? 'Rendering…' : 'Run a preview first'}</span></div>
          <div class="ed-under">
            <canvas class="histo" id="ed-histo"></canvas>
            <div class="mono" id="ed-src"></div>
          </div>
        </div>
        <aside class="ed-side">
          <section>
            <div class="title">Frame</div>
            <label class="row"><input type="checkbox" id="ed-enabled" ${frame.enabled ? 'checked' : ''}> Include when scanning all frames</label>
            <div class="grid4">
              <label>W <input type="number" step="0.1" min="2" data-k="w" value="${r.w}"></label>
              <label>H <input type="number" step="0.1" min="2" data-k="h" value="${r.h}"></label>
              <label>X <input type="number" step="0.1" data-k="x" value="${r.x}"></label>
              <label>Y <input type="number" step="0.1" data-k="y" value="${r.y}"></label>
            </div>
            <div class="row"><button class="small" id="ed-match" title="Give every frame of Series ${seriesNumber(series)} this size">Use this size for the whole series</button></div>
          </section>
          <section>
            <div class="title">Orientation</div>
            <div class="row">
              <button id="ed-rotl" title="Rotate left">⟲ 90°</button>
              <button id="ed-rotr" title="Rotate right">⟳ 90°</button>
              <label class="row"><input type="checkbox" id="ed-mirror" ${frame.mirror ? 'checked' : ''}> Mirror</label>
            </div>
            <div class="muted">Top of the picture: ${UP_NAMES[frame.up]} of the scanned frame.</div>
          </section>
          <section>
            <div class="title">Film &amp; colour <span class="mono" id="ed-levels-state"></span></div>
            <div class="grid2">
              <select id="ed-film">
                <option value="color_negative">Colour negative</option>
                <option value="bw_negative">B&amp;W negative</option>
                <option value="slide">Slide (positive)</option>
              </select>
              <select id="ed-output"><option value="color">Colour</option><option value="bw">Black &amp; white</option></select>
            </div>
            <div class="row">
              <button id="ed-auto" title="Measure the film base between frames and set black and white points">Auto</button>
              <button id="ed-reset" title="Reset tone and colour sliders">Reset sliders</button>
            </div>
            <div id="ed-sliders"></div>
          </section>
          <section>
            <div class="title">Noise</div>
            <div id="ed-noise"></div>
            <label class="row" title="Removes isolated dots (dust, hot pixels, single coloured specks)"><input type="checkbox" id="ed-despeckle" ${p.despeckle !== false ? 'checked' : ''}> Remove isolated dots</label>
            <div class="muted">Noise reduction is scaled to the resolution, so it shows fully on the export and on a Sharper preview, less on the low-resolution preview.</div>
          </section>
          <section>
            <div class="title">Export</div>
            <label class="row"><input type="checkbox" id="ed-defaults" ${ex.useDefaults ? 'checked' : ''}> Use the settings of Scan &amp; export</label>
            <div class="form ${ex.useDefaults ? 'disabled' : ''}" id="ed-exform">
              <label>Format</label><select id="ed-format" ${ex.useDefaults ? 'disabled' : ''}>${FORMATS.map(([v, t]) => `<option value="${v}">${t}</option>`).join('')}</select>
              <label>Resolution</label><select id="ed-dpi" ${ex.useDefaults ? 'disabled' : ''}>${dpis.map((d) => `<option value="${d}">${d} dpi</option>`).join('')}</select>
            </div>
            <label class="block">File name <input type="text" id="ed-name" value="${esc(ex.name || '')}" placeholder="${esc(state.scan.filename_template)}" spellcheck="false"></label>
            <div class="mono" id="ed-fname"></div>
            <div class="muted">Fields: {roll} {strip} {frame} {n} {label} {dpi} {format} {depth} {film} {color} {width} {height} {wmm} {hmm} {date} {time}. Empty = the pattern in Scan &amp; export.</div>
          </section>
          <section>
            <div class="title">Copy settings of this frame</div>
            <div class="row wrap">
              <label><input type="checkbox" data-g="orient" checked> Orientation</label>
              <label><input type="checkbox" data-g="colour" checked> Colour</label>
              <label><input type="checkbox" data-g="noise" checked> Noise</label>
              <label><input type="checkbox" data-g="export"> Export</label>
              <label><input type="checkbox" data-g="size"> Size</label>
            </div>
            <div class="row"><button id="ed-copy-series">To Series ${seriesNumber(series)}</button><button id="ed-copy-all">To all frames</button></div>
          </section>
        </aside>
      </div>`;
    const $ = (id) => root.querySelector(id);
    $('#ed-film').value = p.film_type;
    $('#ed-output').value = p.output;
    $('#ed-format').value = ex.format;
    $('#ed-dpi').value = String(ex.dpi);
    addSliders($('#ed-sliders'), SLIDERS, p);
    addSliders($('#ed-noise'), NOISE_SLIDERS, p);
    wire($);
    showLevels();
    schedule(0);
    fileName();
  }

  function addSliders(box, list, p) {
    for (const [key, label, min, max, step, fmt] of list) {
      const v = p[key] ?? DEFAULT_PARAMS[key];
      const row = document.createElement('div');
      row.className = 'slider';
      row.innerHTML = `<label>${label}</label><input type="range" min="${min}" max="${max}" step="${step}" value="${v}"><output title="Click to reset">${fmt(+v)}</output>`;
      const input = row.querySelector('input');
      const out = row.querySelector('output');
      input.addEventListener('pointerdown', checkpoint);
      input.addEventListener('input', () => { p[key] = +input.value; out.textContent = fmt(+input.value); schedule(); });
      input.addEventListener('change', changed);
      const reset = () => { checkpoint(); p[key] = DEFAULT_PARAMS[key]; input.value = p[key]; out.textContent = fmt(p[key]); schedule(); changed(); };
      out.addEventListener('click', reset);
      input.addEventListener('dblclick', reset);
      box.appendChild(row);
    }
  }

  function changed() {
    emit('params-changed');
    emit('frame-edited');
  }

  function wire($) {
    const { series, frame } = cur;
    const p = frame.params;
    const ex = frame.export;
    $('#ed-prev').addEventListener('click', () => go(-1));
    $('#ed-next').addEventListener('click', () => go(1));
    $('#ed-close').addEventListener('click', close);
    $('#ed-after').addEventListener('click', () => { showRaw = false; build(); });
    $('#ed-before').addEventListener('click', () => { showRaw = true; build(); });
    $('#ed-fit').addEventListener('click', () => { actual = false; build(); });
    $('#ed-100').addEventListener('click', () => { actual = true; build(); });
    $('#ed-fp').addEventListener('click', () => framePreview(+$('#ed-fp-dpi').value));
    $('#ed-export').addEventListener('click', () => scanFrames([{ series, frame, index: series.frames.indexOf(frame) }], $('#ed-export')));
    $('#ed-enabled').addEventListener('change', (e) => { checkpoint(); frame.enabled = e.target.checked; emit('change'); });
    for (const input of root.querySelectorAll('.grid4 input')) {
      input.addEventListener('change', () => {
        checkpoint();
        const k = input.dataset.k;
        const v = +input.value;
        if (k === 'w' || k === 'h') {
          // Resize around the centre so the frame stays where it is.
          const nr = { ...frame.rect, [k]: Math.max(2, v) };
          nr.x = cx(frame.rect) - nr.w / 2;
          nr.y = cy(frame.rect) - nr.h / 2;
          resizeFrame(series, frame, nr);
        } else frame.rect = { ...frame.rect, [k]: v };
        changed(); emit('change'); build();
      });
    }
    $('#ed-match').addEventListener('click', () => { checkpoint(); matchSize(series, frame); changed(); emit('change'); toast(`All frames of Series ${seriesNumber(series)} now ${frame.rect.w} × ${frame.rect.h} mm.`); });
    $('#ed-rotl').addEventListener('click', () => { checkpoint(); frame.up = ROTATE_CCW[frame.up]; changed(); emit('change'); build(); });
    $('#ed-rotr').addEventListener('click', () => { checkpoint(); frame.up = ROTATE_CW[frame.up]; changed(); emit('change'); build(); });
    $('#ed-mirror').addEventListener('change', (e) => { checkpoint(); frame.mirror = e.target.checked; changed(); emit('change'); schedule(0); });
    $('#ed-film').addEventListener('change', (e) => {
      checkpoint();
      p.film_type = e.target.value;
      if (p.film_type === 'bw_negative') p.output = 'bw';
      p.levels_low = p.levels_high = null;
      p.film_base = null;
      $('#ed-output').value = p.output;
      showLevels(); schedule(0); changed(); fileName();
    });
    $('#ed-output').addEventListener('change', (e) => { checkpoint(); p.output = e.target.value; schedule(0); changed(); fileName(); });
    $('#ed-auto').addEventListener('click', async () => {
      if (!state.overview.available) return toast('Run a preview first.');
      try {
        const res = await api.analyze({ rect: frame.rect, params: p, frame_id: frame.id, strip_rects: series.frames.map((f) => f.rect) });
        checkpoint();
        p.film_base = res.film_base; p.levels_low = res.levels_low; p.levels_high = res.levels_high;
        if (res.base_source === 'rejected') toast('The film between the frames looks too dark to be clear film base, so it was ignored.', true);
        showLevels(); schedule(0); changed();
      } catch (e) { toast(e.message, true); }
    });
    $('#ed-reset').addEventListener('click', () => { checkpoint(); for (const [k] of SLIDERS) p[k] = DEFAULT_PARAMS[k]; changed(); build(); });
    $('#ed-despeckle').addEventListener('change', (e) => { checkpoint(); p.despeckle = e.target.checked; schedule(0); changed(); });
    $('#ed-defaults').addEventListener('change', (e) => { checkpoint(); ex.useDefaults = e.target.checked; changed(); build(); });
    $('#ed-format').addEventListener('change', (e) => { checkpoint(); ex.format = e.target.value; ex.depth = ex.format === 'tiff16' ? 16 : 8; changed(); build(); });
    $('#ed-dpi').addEventListener('change', (e) => { checkpoint(); ex.dpi = +e.target.value; changed(); fileName(); });
    $('#ed-name').addEventListener('input', (e) => { ex.name = e.target.value; fileName(); });
    $('#ed-name').addEventListener('change', () => { checkpoint(); changed(); });
    $('#ed-copy-series').addEventListener('click', () => copyTo([series]));
    $('#ed-copy-all').addEventListener('click', () => copyTo(state.series));
  }

  function copyTo(seriesList) {
    const groups = new Set([...root.querySelectorAll('[data-g]:checked')].map((c) => c.dataset.g));
    if (!groups.size) return toast('Tick what to copy first.');
    checkpoint();
    const src = cur.frame;
    let n = 0;
    for (const s of seriesList) {
      for (const f of s.frames) {
        if (f === src) continue;
        if (groups.has('orient')) { f.up = src.up; f.mirror = src.mirror; }
        if (groups.has('colour')) for (const k of COLOUR_KEYS) f.params[k] = structuredClone(src.params[k]);
        if (groups.has('noise')) for (const k of NOISE_KEYS) f.params[k] = src.params[k];
        if (groups.has('export')) f.export = { ...structuredClone(src.export), name: f.export.name };
        if (groups.has('size')) {
          const c = { x: cx(f.rect), y: cy(f.rect) };
          f.rect = { x: c.x - src.rect.w / 2, y: c.y - src.rect.h / 2, w: src.rect.w, h: src.rect.h };
        }
        n++;
      }
    }
    toast(`Copied to ${n} frame${n === 1 ? '' : 's'}.`);
    changed(); emit('change');
  }

  function showLevels() {
    const el = root.querySelector('#ed-levels-state');
    const p = cur.frame.params;
    if (el) el.textContent = p.levels_low && p.levels_high ? 'levels set by Auto' : 'automatic levels';
  }

  // The exact file name this frame will get.
  let nameSeq = 0;
  async function fileName() {
    const el = root.querySelector('#ed-fname');
    if (!el || !cur) return;
    const { series, frame, index } = cur;
    const ex = frame.export;
    const p = effectiveParams(series, frame);
    const dpi = ex.useDefaults ? state.scan.dpi : ex.dpi;
    const fmt = ex.useDefaults ? state.scan.format : ex.format;
    const depth = fmt === 'tiff16' ? 16 : 8;
    const inset = 1 - 2 * (p.crop_inset || 0) / 100;
    let w = Math.round(frame.rect.w / 25.4 * dpi * inset);
    let h = Math.round(frame.rect.h / 25.4 * dpi * inset);
    if (p.rotate === 90 || p.rotate === 270) [w, h] = [h, w];
    const ext = { tiff16: '.tif', tiff8: '.tif', jpeg: '.jpg', png: '.png' }[fmt];
    const id = ++nameSeq;
    try {
      const res = await api.filename(ex.name || state.scan.filename_template, {
        roll: state.roll, strip: seriesNumber(series), frame: index + 1, n: allFrames().findIndex((x) => x.frame === frame) + 1,
        label: frameLabel(series, index), dpi, format: { tiff16: 'tif16', tiff8: 'tif8', jpeg: 'jpg', png: 'png' }[fmt], depth,
        film: { color_negative: 'C41', bw_negative: 'BW', slide: 'E6' }[p.film_type], color: p.output === 'bw' || p.film_type === 'bw_negative' ? 'bw' : 'color',
        width: w, height: h, wmm: Math.round(frame.rect.w * 10) / 10, hmm: Math.round(frame.rect.h * 10) / 10,
      });
      if (id !== nameSeq) return;
      el.textContent = `→ ${res.name}${ext}  ·  ${w} × ${h} px  ·  ${dpi} dpi${res.ok ? '' : '  (unknown field in the name: default pattern used)'}`;
      el.classList.toggle('warn', !res.ok);
    } catch { /* ignore */ }
  }

  async function framePreview(dpi) {
    if (!state.device) return toast('No scanner selected.', true);
    const btn = root.querySelector('#ed-fp');
    btn.disabled = true;
    try {
      const { frame } = cur;
      const job = await api.framePreview({ device: state.device, frame_id: frame.id, rect: frame.rect, dpi, color: frame.params.film_type !== 'bw_negative' });
      const fin = await watchJob(job.id, (j) => { btn.textContent = `Scanning ${Math.round(j.progress * 100)}%`; });
      if (fin.status === 'error') toast(fin.error, true);
      schedule(0);
    } catch (e) { toast(e.message, true); }
    finally { btn.disabled = false; btn.textContent = 'Sharper preview'; }
  }

  function schedule(delay = 120) {
    clearTimeout(timer);
    timer = setTimeout(renderPic, delay);
  }

  async function renderPic() {
    if (!cur || !state.overview.available) return;
    const box = root.querySelector('#ed-pic');
    if (!box) return;
    const { series, frame } = cur;
    const id = ++reqSeq;
    box.classList.add('loading');
    const ep = effectiveParams(series, frame);
    const params = showRaw
      ? { ...DEFAULT_PARAMS, film_type: 'slide', levels_low: [0, 0, 0], levels_high: [1, 1, 1], rotate: ep.rotate, flip_h: ep.flip_h, despeckle: false, denoise_chroma: 0 }
      : ep;
    const px = Math.min(2000, Math.round(Math.max(box.clientWidth, box.clientHeight) * (window.devicePixelRatio || 1)));
    try {
      const res = await api.render({ rect: frame.rect, params, frame_id: frame.id, max_px: actual ? 4000 : px });
      if (id !== reqSeq) return;
      box.innerHTML = `<img alt="frame" src="${res.image}">`;
      root.querySelector('#ed-src').textContent = `${res.source === 'frame' ? 'sharper preview' : 'preview'} at ${res.source_dpi} dpi · ${res.width} × ${res.height} px shown`;
      drawHisto(root.querySelector('#ed-histo'), res.histogram);
    } catch (e) {
      if (id === reqSeq) box.innerHTML = `<span class="mono">${esc(e.message)}</span>`;
    } finally {
      if (id === reqSeq) box.classList.remove('loading');
    }
  }

  window.addEventListener('keydown', (e) => {
    if (!cur || root.classList.contains('hidden')) return;
    if (e.target.closest('input, select, textarea')) return;
    if (e.metaKey || e.ctrlKey) return; // undo/redo still work
    if (e.key === 'Escape') { e.preventDefault(); close(); }
    else if (e.key === 'ArrowLeft') { e.preventDefault(); go(-1); }
    else if (e.key === 'ArrowRight') { e.preventDefault(); go(1); }
    e.stopImmediatePropagation();
  }, true);
  window.addEventListener('resize', () => { if (cur) schedule(200); });
  on('open-editor', open);
  // After undo/redo the frame objects are replaced: follow the selection.
  on('selection', () => {
    if (!cur) return;
    const s = selected();
    if (s && s.frame !== cur.frame) { cur = s; build(); }
  });
  on('frame-edited', () => { if (cur) schedule(); });
}

export function drawHisto(c, h) {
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

function esc(s) { return String(s ?? '').replace(/&/g, '&amp;').replace(/"/g, '&quot;').replace(/</g, '&lt;'); }
export { DEFAULT_EXPORT };
