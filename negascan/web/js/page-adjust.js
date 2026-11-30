// Adjust page: one frame at a time. A large picture, a rescan at any
// resolution up to the scanner's maximum, a noise check, and every image
// setting. All of it is applied to the full-resolution scan on export.

import { state, emit, on, selected, select, frameLabel, allFrames, DEFAULT_PARAMS, toast, checkpoint, maxDpi } from './state.js';
import { effectiveParams, ROTATE_CW, ROTATE_CCW, cx, cy } from './planner.js';
import { api, watchJob } from './api.js';
import { scanFrames } from './page-export.js';
import { noteCapture } from './quality.js';

const SLIDERS = [
  ['exposure', 'Exposure', -3, 3, 0.05, (v) => (v > 0 ? '+' : '') + v.toFixed(2)],
  ['brightness', 'Brightness', -1, 1, 0.01, (v) => Math.round(v * 100)],
  ['contrast', 'Contrast', -1, 1, 0.01, (v) => Math.round(v * 100)],
  ['shadows', 'Shadows', -1, 1, 0.01, (v) => Math.round(v * 100)],
  ['highlights', 'Highlights', -1, 1, 0.01, (v) => Math.round(v * 100)],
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

export function initAdjustPage() {
  const root = document.getElementById('page-adjust');
  let timer = null;
  let reqSeq = 0;
  let showRaw = false;
  let actual = false;
  let noiseResult = null;

  function cur() { return selected(); }

  function build() {
    const s = cur();
    const frames = allFrames();
    if (!s) {
      root.innerHTML = `<div class="empty big-empty">${frames.length
        ? 'Choose a frame to adjust: click one on the Select page or in the list below.'
        : 'No frames yet. Mark frames on the <b>Select</b> page first.'}
        ${frames.length ? `<div class="row" style="justify-content:center;margin-top:12px">${frameSelect(null)}</div>` : ''}</div>`;
      root.querySelector('#ad-pick')?.addEventListener('change', pick);
      return;
    }
    const { series, frame } = s;
    const p = frame.params;
    const dpis = (state.caps?.resolutions || [300, 600, 1200, 2400, 4800]).filter((d) => d >= 300 && d <= maxDpi());
    const fpd = +state.export.frame_preview_dpi;
    root.innerHTML = `
      <header class="ed-bar">
        <button id="ad-prev" title="Previous frame (←)">◀</button>
        ${frameSelect(frame)}
        <button id="ad-next" title="Next frame (→)">▶</button>
        <div class="spacer"></div>
        <div class="seg"><button id="ad-after" class="${showRaw ? '' : 'on'}">Positive</button><button id="ad-before" class="${showRaw ? 'on' : ''}" title="The scanned negative, before inversion">Negative</button></div>
        <div class="seg"><button id="ad-fit" class="${actual ? '' : 'on'}">Fit</button><button id="ad-100" class="${actual ? 'on' : ''}">100%</button></div>
        <span class="muted">Rescan at</span>
        <select id="ad-fp-dpi" title="Rescan just this frame to see how it looks at this resolution">${dpis.map((d) => `<option value="${d}" ${d === fpd ? 'selected' : ''}>${d} dpi</option>`).join('')}</select>
        <select id="ad-fp-passes" title="Scans averaged together (less noise)"><option value="1">1 pass</option><option value="2">2 passes</option><option value="4">4 passes</option></select>
        <button id="ad-fp">Rescan</button>
        <button id="ad-export" class="primary" title="Scan and save this frame with its export settings (Export page)">Export this frame</button>
      </header>
      <div class="ed-body">
        <div class="ed-view">
          <div class="ed-pic ${actual ? 'actual' : ''}" id="ad-pic"><span class="mono">${state.overview.available ? 'Rendering…' : 'Run a preview first'}</span></div>
          <div class="ed-under"><canvas class="histo" id="ad-histo"></canvas><div class="mono" id="ad-src"></div></div>
        </div>
        <aside class="ed-side">
          <div class="note">Everything here is applied to the full-resolution scan when you export.</div>
          <section>
            <div class="title">Frame</div>
            <label class="row"><input type="checkbox" id="ad-enabled" ${frame.enabled ? 'checked' : ''}> Include when exporting all frames</label>
            <div class="row">
              <button id="ad-rotl" title="Turn left">⟲ 90°</button>
              <button id="ad-rotr" title="Turn right">⟳ 90°</button>
              <label class="row"><input type="checkbox" id="ad-mirror" ${frame.mirror ? 'checked' : ''}> Mirror</label>
            </div>
            <div class="muted">Top of the picture: ${UP_NAMES[frame.up || 'top']} of the scanned frame. Size and position: ${frame.rect.w} × ${frame.rect.h} mm (change on the Select page).</div>
          </section>
          <section>
            <div class="title">Film &amp; colour <span class="mono" id="ad-levels"></span></div>
            <div class="grid2">
              <select id="ad-film">
                <option value="color_negative">Colour negative</option>
                <option value="bw_negative">B&amp;W negative</option>
                <option value="slide">Slide (positive)</option>
              </select>
              <select id="ad-output"><option value="color">Colour</option><option value="bw">Black &amp; white</option></select>
            </div>
            <div class="row">
              <button id="ad-auto" title="Measure the film base between frames and set black and white points">Auto</button>
              <button id="ad-reset">Reset sliders</button>
            </div>
            <div id="ad-sliders"></div>
          </section>
          <section>
            <div class="title">Noise</div>
            <div id="ad-noise"></div>
            <label class="row" title="Removes isolated dots (dust, hot pixels, single coloured specks)"><input type="checkbox" id="ad-despeckle" ${p.despeckle !== false ? 'checked' : ''}> Remove isolated dots</label>
            <div class="row"><button id="ad-check" title="Find out what kind of noise this frame has">Noise check</button></div>
            <div class="noise-report" id="ad-report">${reportHtml()}</div>
            <div class="muted">Noise reduction is scaled to the resolution: judge it after a Rescan at the export resolution. Oversampling and passes (Export page: High, Extra, Max) remove noise before it is ever amplified.</div>
          </section>
          <section>
            <div class="title">Copy settings of this frame</div>
            <div class="row wrap">
              <label><input type="checkbox" data-g="orient" checked> Orientation</label>
              <label><input type="checkbox" data-g="colour" checked> Colour</label>
              <label><input type="checkbox" data-g="noise" checked> Noise</label>
            </div>
            <div class="row"><button id="ad-copy-series">To this segment</button><button id="ad-copy-all">To all frames</button></div>
          </section>
        </aside>
      </div>`;
    const $ = (q) => root.querySelector(q);
    $('#ad-film').value = p.film_type;
    $('#ad-output').value = p.output;
    addSliders($('#ad-sliders'), SLIDERS, p);
    addSliders($('#ad-noise'), NOISE_SLIDERS, p);
    wire($, series, frame);
    showLevels();
    schedule(0);
  }

  function frameSelect(frame) {
    return `<select id="ad-pick" class="pick">${frame ? '' : '<option value="">Choose a frame…</option>'}${allFrames().map(({ series, frame: f, index }) => `<option value="${f.id}" ${f === frame ? 'selected' : ''}>${frameLabel(series, index)}${f.enabled ? '' : ' (skipped)'}</option>`).join('')}</select>`;
  }

  function pick(e) {
    const hit = allFrames().find((x) => x.frame.id === e.target.value);
    if (hit) select(hit.series, hit.frame);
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

  function wire($, series, frame) {
    const p = frame.params;
    $('#ad-pick').addEventListener('change', pick);
    $('#ad-prev').addEventListener('click', () => go(-1));
    $('#ad-next').addEventListener('click', () => go(1));
    $('#ad-after').addEventListener('click', () => { showRaw = false; build(); });
    $('#ad-before').addEventListener('click', () => { showRaw = true; build(); });
    $('#ad-fit').addEventListener('click', () => { actual = false; build(); });
    $('#ad-100').addEventListener('click', () => { actual = true; build(); });
    $('#ad-fp').addEventListener('click', () => rescan(+$('#ad-fp-dpi').value, +$('#ad-fp-passes').value));
    $('#ad-export').addEventListener('click', () => scanFrames([{ series, frame, index: series.frames.indexOf(frame) }], $('#ad-export')));
    $('#ad-enabled').addEventListener('change', (e) => { checkpoint(); frame.enabled = e.target.checked; emit('change'); });
    $('#ad-rotl').addEventListener('click', () => { checkpoint(); frame.up = ROTATE_CCW[frame.up || 'top']; changed(); emit('change'); build(); });
    $('#ad-rotr').addEventListener('click', () => { checkpoint(); frame.up = ROTATE_CW[frame.up || 'top']; changed(); emit('change'); build(); });
    $('#ad-mirror').addEventListener('change', (e) => { checkpoint(); frame.mirror = e.target.checked; changed(); emit('change'); schedule(0); });
    $('#ad-film').addEventListener('change', (e) => {
      checkpoint();
      p.film_type = e.target.value;
      if (p.film_type === 'bw_negative') p.output = 'bw';
      p.levels_low = p.levels_high = null;
      p.film_base = null;
      $('#ad-output').value = p.output;
      showLevels(); schedule(0); changed();
    });
    $('#ad-output').addEventListener('change', (e) => { checkpoint(); p.output = e.target.value; schedule(0); changed(); });
    $('#ad-auto').addEventListener('click', async () => {
      if (!state.overview.available) return toast('Run a preview first.');
      try {
        const res = await api.analyze({ rect: frame.rect, params: p, frame_id: frame.id, strip_rects: series.frames.map((f) => f.rect) });
        checkpoint();
        p.film_base = res.film_base; p.levels_low = res.levels_low; p.levels_high = res.levels_high;
        if (res.base_source === 'rejected') toast('The film between the frames looks too dark to be clear film base, so it was ignored.', true);
        showLevels(); schedule(0); changed();
      } catch (e) { toast(e.message, true); }
    });
    $('#ad-reset').addEventListener('click', () => { checkpoint(); for (const [k] of SLIDERS) p[k] = DEFAULT_PARAMS[k]; changed(); build(); });
    $('#ad-despeckle').addEventListener('change', (e) => { checkpoint(); p.despeckle = e.target.checked; schedule(0); changed(); });
    $('#ad-check').addEventListener('click', () => noiseCheck(series, frame));
    $('#ad-copy-series').addEventListener('click', () => copyTo(frame, [series]));
    $('#ad-copy-all').addEventListener('click', () => copyTo(frame, state.series));
  }

  function go(delta) {
    const all = allFrames();
    if (!all.length) return;
    const s = cur();
    const k = all.findIndex((x) => x.frame === s?.frame);
    const nx = all[(k + delta + all.length) % all.length];
    noiseResult = null;
    select(nx.series, nx.frame);
  }

  function copyTo(src, seriesList) {
    const groups = new Set([...root.querySelectorAll('[data-g]:checked')].map((c) => c.dataset.g));
    if (!groups.size) return toast('Tick what to copy first.');
    checkpoint();
    let n = 0;
    for (const s of seriesList) {
      for (const f of s.frames) {
        if (f === src) continue;
        if (groups.has('orient')) { f.up = src.up; f.mirror = src.mirror; }
        if (groups.has('colour')) for (const k of COLOUR_KEYS) f.params[k] = structuredClone(src.params[k]);
        if (groups.has('noise')) for (const k of NOISE_KEYS) f.params[k] = src.params[k];
        n++;
      }
    }
    toast(`Copied to ${n} frame${n === 1 ? '' : 's'}.`);
    changed(); emit('change');
  }

  function showLevels() {
    const el = root.querySelector('#ad-levels');
    const p = cur()?.frame.params;
    if (el && p) el.textContent = p.levels_low && p.levels_high ? 'levels set by Auto' : 'automatic levels';
  }

  function reportHtml() {
    if (!noiseResult) return '';
    const r = noiseResult;
    if (!r.ok) return `<p>${esc(r.verdict.join(' '))}</p>`;
    const ch = ['r', 'g', 'b'].map((c) => `${c.toUpperCase()} ${r.raw[c].snr}:1`).join(' · ');
    return `<ul>${r.verdict.map((v) => `<li>${esc(v)}</li>`).join('')}</ul>
      <div class="mono">At ${r.dpi} dpi (${r.source === 'frame' ? 'rescan' : 'preview'}): signal-to-noise ${ch}; column pattern ${r.column_pattern}×, row pattern ${r.row_pattern}× random.</div>`;
  }

  async function noiseCheck(series, frame) {
    const btn = root.querySelector('#ad-check');
    btn.disabled = true;
    try {
      noiseResult = await api.post('/api/noise-check', { rect: frame.rect, params: effectiveParams(series, frame), frame_id: frame.id });
      if (noiseResult.source !== 'frame') toast('Checked on the low-resolution preview. Rescan the frame at the export resolution for a meaningful check.');
      root.querySelector('#ad-report').innerHTML = reportHtml();
    } catch (e) { toast(e.message, true); }
    finally { btn.disabled = false; }
  }

  async function rescan(dpi, passes) {
    const s = cur();
    if (!state.device) return toast('No scanner selected.', true);
    const btn = root.querySelector('#ad-fp');
    btn.disabled = true;
    try {
      const job = await api.framePreview({ device: state.device, frame_id: s.frame.id, rect: s.frame.rect, dpi, passes, color: s.frame.params.film_type !== 'bw_negative' });
      const fin = await watchJob(job.id, (j) => { btn.textContent = `Scanning ${Math.round(j.progress * 100)}%`; });
      if (fin.status === 'error') toast(fin.error, true);
      noiseResult = null;
      const rep = root.querySelector('#ad-report');
      if (rep) rep.innerHTML = '';
      schedule(0);
    } catch (e) { toast(e.message, true); }
    finally { btn.disabled = false; btn.textContent = 'Rescan'; }
  }

  function schedule(delay = 120) {
    clearTimeout(timer);
    timer = setTimeout(renderPic, delay);
  }

  async function renderPic() {
    const s = cur();
    if (state.page !== 'adjust' || !s || !state.overview.available) return;
    const box = root.querySelector('#ad-pic');
    if (!box) return;
    const id = ++reqSeq;
    box.classList.add('loading');
    const ep = effectiveParams(s.series, s.frame);
    const params = showRaw
      ? { ...DEFAULT_PARAMS, film_type: 'slide', levels_low: [0, 0, 0], levels_high: [1, 1, 1], rotate: ep.rotate, flip_h: ep.flip_h, despeckle: false, denoise_chroma: 0 }
      : ep;
    const px = Math.min(2400, Math.round(Math.max(box.clientWidth, box.clientHeight) * (window.devicePixelRatio || 1)));
    try {
      const res = await api.render({ rect: s.frame.rect, params, frame_id: s.frame.id, max_px: actual ? 8000 : px });
      if (id !== reqSeq) return;
      box.innerHTML = `<img alt="frame" src="${res.image}">`;
      const bits = res.source_bits;
      const bw = s.frame.params.film_type === 'bw_negative';
      const depth = bits ? ` · ${bw ? `${bits}-bit grey` : `${bits * 3}-bit colour`}` : '';
      root.querySelector('#ad-src').textContent = `${res.source === 'frame' ? 'rescan' : 'preview'} at ${res.source_dpi} dpi${depth} · ${res.width} × ${res.height} px shown`;
      noteCapture(bits);
      drawHisto(root.querySelector('#ad-histo'), res.histogram);
    } catch (e) {
      if (id === reqSeq) box.innerHTML = `<span class="mono">${esc(e.message)}</span>`;
    } finally {
      if (id === reqSeq) box.classList.remove('loading');
    }
  }

  window.addEventListener('keydown', (e) => {
    if (state.page !== 'adjust' || e.target.closest('input, select, textarea, dialog')) return;
    if (e.metaKey || e.ctrlKey) return;
    if (e.key === 'ArrowLeft') { e.preventDefault(); go(-1); }
    else if (e.key === 'ArrowRight') { e.preventDefault(); go(1); }
  });
  window.addEventListener('resize', () => { if (state.page === 'adjust') schedule(200); });

  let shown = null;
  on('selection', () => { if (state.page === 'adjust' && cur()?.frame !== shown) { shown = cur()?.frame; noiseResult = null; build(); } });
  on('page', (p) => { if (p === 'adjust') { shown = cur()?.frame; build(); } });
  on('frame-edited', () => { if (state.page === 'adjust') schedule(); });
  on('overview', () => { if (state.page === 'adjust') build(); });
  return { build };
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

function esc(s) { return String(s ?? '').replace(/&/g, '&amp;').replace(/</g, '&lt;'); }
