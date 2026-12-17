// Adjust page: one frame at a time. A large picture, a rescan at any
// resolution up to the scanner's maximum, a noise check, and every image
// setting. All of it is applied to the full-resolution scan on export.

import { state, emit, on, selected, select, frameLabel, allFrames, DEFAULT_PARAMS, defaultValue, toast, checkpoint, maxDpi, holderProfile, info, filmProfileParams } from './state.js';
import { effectiveParams, resizeFrame, edgeArrow, edgesOnScreen, cx, cy } from './planner.js';
import { thumbButton } from './filmstrip.js';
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
const COLOUR_KEYS = ['film_type', 'output', 'tone', 'film_base', 'levels_low', 'levels_high', 'film_profile', 'channel_balance', ...SLIDERS.map((s) => s[0])];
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
  function margin() { return +(state.export.adjust_margin ?? 10); }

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
        <div class="mini-strip" id="ad-strip"></div>
        <div class="seg"><button id="ad-after" class="${showRaw ? '' : 'on'}">Positive</button><button id="ad-before" class="${showRaw ? 'on' : ''}" title="The scanned negative, before inversion">Negative</button></div>
        <div class="seg"><button id="ad-fit" class="${actual ? '' : 'on'}">Fit</button><button id="ad-100" class="${actual ? 'on' : ''}">100%</button></div>
        <span class="muted">Show around</span>
        <select id="ad-margin" title="Also show the film around the frame, to fine-tune the crop by dragging its edges">${[0, 10, 20].map((m) => `<option value="${m}" ${m === margin() ? 'selected' : ''}>${m ? `${m}%` : 'none'}</option>`).join('')}</select>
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
              <span class="muted">Top</span>
              <div class="seg mini ups" id="ad-ups" title="Which edge of the frame, as seen on the Select page, is the top of the picture">${edgesOnScreen(holderProfile().rotation ?? 270).map((u) => `<button data-up="${u}" class="${(frame.up || 'top') === u ? 'on' : ''}">${edgeArrow(u, holderProfile().rotation ?? 270)}</button>`).join('')}</div>
              <label class="row"><input type="checkbox" id="ad-mirror" ${frame.mirror ? 'checked' : ''}> Mirror</label>
              ${info(`Top of the picture: the ${UP_NAMES[frame.up || 'top']} of the scanned frame. The arrows point as on the Select page. Size and position: ${frame.rect.w} × ${frame.rect.h} mm (change them on the Select page).`)}
            </div>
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
              <span class="muted">Tone</span>
              <div class="seg mini" id="ad-tone">${[['natural', 'Natural'], ['print', 'Print']].map(([v, l]) => `<button data-tone="${v}" class="${(p.tone || 'natural') === v ? 'on' : ''}">${l}</button>`).join('')}</div>
              ${info('Natural: the tones of Canon\'s own driver, as Image Capture saves them (measured on the same film). Print: NegaScan\'s older curve, darker and with more contrast, like a print. The sliders below work on top of either.')}
            </div>
            <div class="row">
              <span class="muted">Film profile</span>
              <select id="ad-profile" style="flex:1">
                <option value="">Auto (from this roll's film)</option>
                ${(state.filmProfiles || []).map((fp) => `<option value="${esc(fp.name)}" ${p.film_profile === fp.name ? 'selected' : ''}>${esc(fp.name)}</option>`).join('')}
              </select>
              ${info('A film profile (made on the Calibration page) gives the frame its film stock\'s base and colour balance, so all frames of that stock invert alike. Auto measures the base between the frames of this strip.')}
            </div>
            <div class="row">
              <button id="ad-auto" title="Measure the film base between frames and set black and white points">Auto</button>
              <button id="ad-reset">Reset sliders</button>
            </div>
            <div id="ad-sliders"></div>
          </section>
          <section>
            <div class="title"><span>Noise ${info('Noise reduction is scaled to the resolution: judge it after a Rescan at the export resolution. Oversampling and passes (Export page: quality and noise removal) remove noise before it is ever amplified.')}</span></div>
            <div id="ad-noise"></div>
            <label class="row" title="Removes isolated dots (dust, hot pixels, single coloured specks)"><input type="checkbox" id="ad-despeckle" ${p.despeckle !== false ? 'checked' : ''}> Remove isolated dots</label>
            <div class="row"><button id="ad-check" title="Find out what kind of noise this frame has">Noise check</button></div>
            <div class="noise-report" id="ad-report">${reportHtml()}</div>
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
      const v = p[key] ?? defaultValue(key);
      const row = document.createElement('div');
      row.className = 'slider';
      row.innerHTML = `<label>${label}</label><input type="range" min="${min}" max="${max}" step="${step}" value="${v}"><output title="Click to reset">${fmt(+v)}</output>`;
      const input = row.querySelector('input');
      const out = row.querySelector('output');
      input.addEventListener('pointerdown', checkpoint);
      input.addEventListener('input', () => { p[key] = +input.value; out.textContent = fmt(+input.value); schedule(); });
      input.addEventListener('change', changed);
      const reset = () => { checkpoint(); p[key] = defaultValue(key); input.value = p[key]; out.textContent = fmt(p[key]); schedule(); changed(); };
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
    $('#ad-fp-dpi').addEventListener('change', (e) => { state.export.frame_preview_dpi = +e.target.value; });
    $('#ad-margin').addEventListener('change', (e) => { state.export.adjust_margin = +e.target.value; schedule(0); });
    $('#ad-export').addEventListener('click', () => scanFrames([{ series, frame, index: series.frames.indexOf(frame) }], $('#ad-export')));
    $('#ad-enabled').addEventListener('change', (e) => { checkpoint(); frame.enabled = e.target.checked; emit('change'); });
    for (const b of root.querySelectorAll('#ad-ups [data-up]')) {
      b.addEventListener('click', () => { checkpoint(); frame.up = b.dataset.up; changed(); emit('change'); build(); });
    }
    strip();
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
    for (const b of root.querySelectorAll('#ad-tone [data-tone]')) {
      b.addEventListener('click', () => {
        checkpoint(); p.tone = b.dataset.tone;
        for (const x of root.querySelectorAll('#ad-tone [data-tone]')) x.classList.toggle('on', x === b);
        schedule(0); changed();
      });
    }
    $('#ad-profile').addEventListener('change', async (e) => {
      const name = e.target.value;
      try {
        checkpoint();
        if (!name) Object.assign(p, { film_profile: null, film_base: null, channel_balance: null, levels_low: null, levels_high: null });
        else Object.assign(p, filmProfileParams(await api.get(`/api/film-params/${encodeURIComponent(name)}?holder_id=${encodeURIComponent(state.holderId)}`)));
        $('#ad-film').value = p.film_type; $('#ad-output').value = p.output;
        showLevels(); schedule(0); changed();
      } catch (err) { toast(err.message, true); }
    });
    $('#ad-auto').addEventListener('click', async () => {
      if (!state.overview.available) return toast('Run a preview first.');
      try {
        // With a film profile the base is the profile's: only the levels are measured.
        const strip = p.film_profile ? undefined : series.frames.map((f) => f.rect);
        const res = await api.analyze({ rect: frame.rect, params: p, frame_id: frame.id, strip_rects: strip });
        checkpoint();
        p.film_base = res.film_base; p.levels_low = res.levels_low; p.levels_high = res.levels_high;
        if (res.base_source === 'rejected') toast('The film between the frames looks too dark to be clear film base, so it was ignored.', true);
        showLevels(); schedule(0); changed();
      } catch (e) { toast(e.message, true); }
    });
    $('#ad-reset').addEventListener('click', () => { checkpoint(); for (const [k] of SLIDERS) p[k] = defaultValue(k); changed(); build(); });
    $('#ad-despeckle').addEventListener('change', (e) => { checkpoint(); p.despeckle = e.target.checked; schedule(0); changed(); });
    $('#ad-check').addEventListener('click', () => noiseCheck(series, frame));
    $('#ad-copy-series').addEventListener('click', () => copyTo(frame, [series]));
    $('#ad-copy-all').addEventListener('click', () => copyTo(frame, state.series));
  }

  // Neighbouring frames in the header: a click shows that frame.
  function strip() {
    const el = root.querySelector('#ad-strip');
    if (!el) return;
    const all = allFrames();
    const k = all.findIndex((x) => x.frame === cur()?.frame);
    const from = Math.max(0, Math.min(k - 4, all.length - 9));
    el.innerHTML = '';
    for (const item of all.slice(from, from + 9)) {
      el.appendChild(thumbButton(item, item.frame === cur()?.frame, () => { noiseResult = null; select(item.series, item.frame); }));
    }
    el.querySelector('.sel')?.scrollIntoView({ block: 'nearest', inline: 'center' });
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
      // Rescan the frame with the margin shown around it, so the crop can be tuned at full detail.
      const rect = expand(s.frame.rect, margin() / 100);
      const job = await api.framePreview({ device: state.device, frame_id: s.frame.id, rect, dpi, passes, color: s.frame.params.film_type !== 'bw_negative' });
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
      ? { ...DEFAULT_PARAMS, film_type: 'slide', levels_low: [0, 0, 0], levels_high: [1, 1, 1], rotate: ep.rotate, flip_h: ep.flip_h, despeckle: false, denoise_chroma: 0, sharpen: 0 }
      : ep;
    const px = Math.min(2400, Math.round(Math.max(box.clientWidth, box.clientHeight) * (window.devicePixelRatio || 1)));
    try {
      const m = margin();
      const res = await api.render({ rect: s.frame.rect, params, frame_id: s.frame.id, max_px: actual ? 8000 : px, margin_pct: m });
      if (id !== reqSeq) return;
      showPicture(box, res, s, params);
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

  // The picture, and with a margin the frame's crop box over it: the film
  // around the frame is shaded, and the box's edges and corners can be dragged.
  function showPicture(box, res, s, params) {
    if (!res.inner) { box.innerHTML = `<img alt="frame" src="${res.image}">`; return; }
    box.innerHTML = `<div class="crop-wrap"><img alt="frame" src="${res.image}" draggable="false"><div class="crop-box">${
      ['n', 's', 'e', 'w', 'ne', 'nw', 'se', 'sw'].map((h) => `<i class="h ${h}" data-h="${h}"></i>`).join('')}</div></div>`;
    const wrap = box.querySelector('.crop-wrap');
    const cb = box.querySelector('.crop-box');
    const size = () => {
      if (actual) { wrap.style.width = `${res.width}px`; wrap.style.height = `${res.height}px`; return; }
      const cs = getComputedStyle(box);
      const bw = box.clientWidth - parseFloat(cs.paddingLeft) - parseFloat(cs.paddingRight);
      const bh = box.clientHeight - parseFloat(cs.paddingTop) - parseFloat(cs.paddingBottom);
      const k = Math.min(bw / res.width, bh / res.height);
      wrap.style.width = `${Math.floor(res.width * k)}px`;
      wrap.style.height = `${Math.floor(res.height * k)}px`;
    };
    size();
    let b = [...res.inner];
    const place = () => {
      cb.style.left = `${b[0] * 100}%`; cb.style.top = `${b[1] * 100}%`;
      cb.style.width = `${(b[2] - b[0]) * 100}%`; cb.style.height = `${(b[3] - b[1]) * 100}%`;
    };
    place();
    let drag = null;
    cb.addEventListener('pointerdown', (e) => {
      const h = e.target.dataset.h || 'move';
      drag = { h, x: e.clientX, y: e.clientY, b0: [...b], w: wrap.clientWidth, hgt: wrap.clientHeight };
      cb.setPointerCapture(e.pointerId);
      e.preventDefault();
    });
    cb.addEventListener('pointermove', (e) => {
      if (!drag) return;
      const dx = (e.clientX - drag.x) / drag.w;
      const dy = (e.clientY - drag.y) / drag.hgt;
      const n = [...drag.b0];
      const min = 0.05;
      if (drag.h === 'move') {
        const ww = n[2] - n[0], hh = n[3] - n[1];
        n[0] = Math.min(1 - ww, Math.max(0, n[0] + dx)); n[2] = n[0] + ww;
        n[1] = Math.min(1 - hh, Math.max(0, n[1] + dy)); n[3] = n[1] + hh;
      } else {
        if (drag.h.includes('w')) n[0] = Math.min(n[2] - min, Math.max(0, n[0] + dx));
        if (drag.h.includes('e')) n[2] = Math.max(n[0] + min, Math.min(1, n[2] + dx));
        if (drag.h.includes('n')) n[1] = Math.min(n[3] - min, Math.max(0, n[1] + dy));
        if (drag.h.includes('s')) n[3] = Math.max(n[1] + min, Math.min(1, n[3] + dy));
      }
      b = n;
      place();
    });
    const end = () => {
      if (!drag) return;
      const moved = b.some((v, i) => Math.abs(v - drag.b0[i]) > 1e-4);
      drag = null;
      if (!moved) return;
      checkpoint();
      resizeFrame(s.series, s.frame, boxToMM(b, res.covered, params));
      emit('change');
      emit('frame-edited');
    };
    cb.addEventListener('pointerup', end);
    cb.addEventListener('pointercancel', end);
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
  on('thumbs', () => { if (state.page === 'adjust') strip(); });
  return { build };
}

function expand(r, f) {
  return { x: r.x - r.w * f, y: r.y - r.h * f, w: r.w * (1 + 2 * f), h: r.h * (1 + 2 * f) };
}

// A box in the rendered picture (fractions, after the frame's rotation and
// mirroring) back to scanner millimetres: the inverse of the server's _inner_box.
export function boxToMM(b, cov, params) {
  const back = ([x, y]) => {
    if (params.flip_v) y = 1 - y;
    if (params.flip_h) x = 1 - x;
    for (let k = 0; k < ((params.rotate || 0) / 90) % 4; k++) [x, y] = [y, 1 - x]; // undo 90 degrees clockwise
    return [x, y];
  };
  const [ax, ay] = back([b[0], b[1]]);
  const [bx, by] = back([b[2], b[3]]);
  const x0 = Math.min(ax, bx), x1 = Math.max(ax, bx), y0 = Math.min(ay, by), y1 = Math.max(ay, by);
  return { x: cov.x + x0 * cov.w, y: cov.y + y0 * cov.h, w: (x1 - x0) * cov.w, h: (y1 - y0) * cov.h };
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
