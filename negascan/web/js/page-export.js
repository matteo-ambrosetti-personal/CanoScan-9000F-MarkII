// Export page: quality and file settings for the roll, a table with one row
// per frame (each frame can have its own quality, resolution, format and
// name), batch or single export, and side-by-side comparisons of qualities
// and of noise removal (one frame saved after 1, 2, 4... passes).

import { state, emit, on, frameLabel, seriesNumber, selected, select, allFrames, toast, dialog, checkpoint, frameNo, maxDpi, info, framePos, earlierCount, rollOf, DEFAULT_TEMPLATE } from './state.js';
import { effectiveParams } from './planner.js';
import { api, watchJob, desktop } from './api.js';
import {
  presets, presetOrder, presetLabel, applyPreset, matchPreset, frameExport, FORMAT_NAMES, FORMAT_LABEL, FORMAT_EXT,
  presetButtons, presetAvailable, unavailableNote, scannerLine, noteCapture, formatName,
  noiseButtons, noiseLevels, noiseLabel, applyNoise, noiseSettings, pct,
} from './quality.js';
import { thumb } from './thumbs.js';
import { noiseChart, passViewer, matrixGrid } from './noise-panel.js';

let runScan = null;

// Scan and save the given frames ([{series, frame, index}]) with their export settings.
export function scanFrames(list, button) {
  if (runScan) runScan(list, button);
}

// The fields a file name can use, in the order shown under the File names box.
const NAME_FIELDS = [
  ['roll', 'Roll number'], ['frame_no', 'Frame number on the roll (or the one you typed, e.g. 12A)'],
  ['n', 'Running number of the frame in the roll'], ['label', 'The whole label, e.g. R01-F05'],
  ['datetime', 'Date and time the file is saved: yy-mm-dd-hh-mm'], ['date', 'Date of the export'], ['time', 'Time of the export'],
  ['quality', 'Quality preset'], ['noise', 'Noise removal level'],
  ['passes', 'Passes averaged'], ['dpi', 'Saved resolution'], ['format', 'File format'], ['depth', 'Bits per channel'],
  ['film', 'Film: C41, BW or E6'], ['color', 'color or bw'], ['width', 'Width in pixels'], ['height', 'Height in pixels'],
  ['wmm', 'Width in mm'], ['hmm', 'Height in mm'],
];

export function initExportPage() {
  const root = document.getElementById('page-export');
  let currentJob = null;
  let lastOutput = null;
  let lastJob = null;
  const statusOf = {}; // frame id -> { job item id -> "✓ file" | "✗ error" | status }

  function dpis() {
    const r = state.caps?.resolutions?.length ? state.caps.resolutions : [75, 150, 300, 600, 1200, 2400, 4800];
    return r.filter((d) => d >= 300 && d <= maxDpi());
  }

  function render() {
    const e = state.export;
    const ds = dpis();
    root.innerHTML = `
      <div class="ex-cols">
        <aside class="ex-settings">
          <section>
            <div class="title"><span>Quality <span class="muted">${presetLabel(e.preset)}</span> ${info(e.preset === 'custom' ? 'Custom: your own values below.' : presets()[e.preset]?.summary || '')}</span></div>
            ${presetButtons('ex-preset', e.preset)}
            <div class="muted scanner-line" id="ex-scanner">${scannerLine()}</div>
            <div class="form">
              <label title="Resolution the scanner reads. Higher than Saved = oversampling (cleaner)">Scan at</label><select data-k="scan_dpi">${ds.map((d) => opt(d, e.scan_dpi, `${d} dpi`)).join('')}</select>
              <label title="${noiseOn() ? 'Noise removal adds passes: this is the fewest' : 'Scans of each frame averaged together'}">${noiseOn() ? 'Passes, at least' : 'Passes'}</label><select data-k="passes">${[1, 2, 3, 4].map((n) => opt(n, e.passes, `${n}`)).join('')}</select>
              <label>Saved at</label><select data-k="dpi">${ds.map((d) => opt(d, e.dpi, `${d} dpi`)).join('')}</select>
              <label>Format</label><select data-k="format">${Object.keys(FORMAT_NAMES).map((k) => opt(k, e.format, formatName(k, state.filmType === 'bw_negative'))).join('')}</select>
            </div>
            <div class="estimate" id="ex-estimate"></div>
          </section>
          <section>
            <div class="title"><span>Noise removal <span class="muted">${noiseLabel(e.noise)}</span> ${info(noiseSummary())}</span></div>
            ${noiseButtons('ex-noise', e.noise || 'off')}
            ${e.noise === 'custom' ? `<div class="form">
              <label title="Random noise left, as a share of the light, in the noisiest colour (measured on 2400 ppi pixels, so the same at any resolution)">Noise goal %</label><input id="ex-ngoal" type="number" min="0.3" max="10" step="0.1" value="${(100 * (e.noise_target || 0.02)).toFixed(1)}">
              <label>At most</label><select id="ex-nmax">${[2, 3, 4, 5, 6, 8, 10, 12, 16].filter((n) => n <= (state.config.max_passes || 16)).map((n) => opt(n, e.max_passes, `${n} passes`)).join('')}</select>
            </div>` : ''}
          </section>
          <section>
            <div class="title">Files</div>
            <label class="block">Folder
              <div class="row" style="flex-wrap:nowrap"><input id="ex-dir" type="text" value="${esc(e.output_dir)}" spellcheck="false" style="flex:1">${desktop.available ? '<button class="small" id="ex-pick">Choose…</button>' : ''}</div></label>
            <label class="block"><span>File names ${info('Type a pattern, or click the fields below to put them where the cursor is (here or in a frame\'s own name in the table). Anything else is kept as typed.')}</span><input id="ex-tpl" type="text" value="${esc(e.filename_template)}" spellcheck="false"></label>
            <div class="name-fields" id="ex-fields" aria-label="Fields for file names"></div>
            <div class="mono" id="ex-name-example"></div>
            ${e.format === 'jpeg' ? `<label class="row">JPEG quality <input id="ex-q" type="number" min="50" max="100" value="${e.jpeg_quality}"></label>` : ''}
            <label class="row"><input type="checkbox" id="ex-raw" ${e.save_raw ? 'checked' : ''}> Also save the raw scan (linear, not inverted)</label>
            <label class="row"><input type="checkbox" id="ex-sidecar" ${e.save_sidecar ? 'checked' : ''}> Save each image's settings (.json) in a "settings" folder</label>
            <label class="row" title="Correct the scanner's column pattern with the calibration made on the Preview page"><input type="checkbox" id="ex-cal" ${e.use_calibration ? 'checked' : ''}> Use the scanner calibration</label>
          </section>
        </aside>
        <section class="ex-main">
          <div class="row">
            <button class="primary" id="ex-go"></button>
            <button id="ex-one" title="Export only the selected frame">Export selected frame</button>
            <button id="ex-compare" title="Export the selected frame once per quality, to compare them">Compare qualities…</button>
            <button id="ex-compare-noise" title="Scan the selected frame several times at one resolution and save it after 1, 2, 4... passes, to compare the noise">Compare noise removal…</button>
            <button id="ex-matrix" title="Export the selected frame at several qualities and noise removal levels, as a matrix">Compare matrix…</button>
            <div class="spacer"></div>
            <span class="mono" id="ex-count"></span>
          </div>
          <div class="row ${currentJob ? '' : 'hidden'}" id="ex-progress"><div class="bar" style="flex:1"><div></div></div>
            <button class="small" id="ex-pause" title="Hold before the next pass or frame (a pass already under way finishes)">Pause</button>
            <button class="small" id="ex-stop" title="Finish and save the frame being scanned, then stop">Stop after this frame</button>
            <button class="small danger" id="ex-cancel" title="Stop now; the frame being scanned is not saved">Cancel</button></div>
          <div class="row"><span class="mono" id="ex-msg" style="flex:1"></span>${desktop.available ? '<button class="small hidden" id="ex-reveal">Show in Finder</button>' : ''}</div>
          <div id="ex-noise-panel"></div>
          <table class="ftable" id="ex-table">
            <thead><tr><th><input type="checkbox" id="ex-all" title="Export all / none"></th><th></th><th>Frame</th><th>Quality</th><th>Saved</th><th>Format</th><th>File name</th><th>Status</th></tr></thead>
            <tbody></tbody>
          </table>
          ${allFrames().length ? '' : '<div class="empty">No frames yet: mark them on the Select page.</div>'}
        </section>
      </div>`;
    const $ = (q) => root.querySelector(q);
    for (const b of root.querySelectorAll('#ex-preset [data-p]')) b.addEventListener('click', () => { applyPreset(b.dataset.p); emit('quality'); render(); });
    for (const b of root.querySelectorAll('#ex-noise [data-n]')) b.addEventListener('click', () => { applyNoise(b.dataset.n); emit('quality'); render(); });
    $('#ex-ngoal')?.addEventListener('change', (ev) => {
      const v = Math.min(10, Math.max(0.3, +ev.target.value || 2));
      e.noise_target = Math.round(v * 10) / 1000;
      emit('quality'); render();
    });
    $('#ex-nmax')?.addEventListener('change', (ev) => { e.max_passes = +ev.target.value; emit('quality'); render(); });
    for (const s of root.querySelectorAll('.ex-settings select[data-k]')) {
      s.addEventListener('change', () => {
        const k = s.dataset.k;
        e[k] = k === 'format' ? s.value : +s.value;
        if (k === 'dpi' && e.scan_dpi < e.dpi) e.scan_dpi = e.dpi;
        if (k === 'scan_dpi' && e.scan_dpi < e.dpi) e.dpi = e.scan_dpi;
        e.depth = e.format === 'tiff16' ? 16 : 8;
        matchPreset(); emit('quality'); render();
      });
    }
    $('#ex-dir').addEventListener('change', (ev) => { e.output_dir = ev.target.value.trim(); });
    $('#ex-pick')?.addEventListener('click', async () => {
      const dir = await desktop.pickFolder(e.output_dir);
      if (dir) { e.output_dir = dir; $('#ex-dir').value = dir; }
    });
    $('#ex-tpl').addEventListener('input', (ev) => { e.filename_template = ev.target.value.trim() || DEFAULT_TEMPLATE; names(); });
    $('#ex-tpl').addEventListener('focus', (ev) => { nameInput = ev.target; });
    $('#ex-q')?.addEventListener('change', (ev) => { e.jpeg_quality = +ev.target.value; });
    $('#ex-raw').addEventListener('change', (ev) => { e.save_raw = ev.target.checked; });
    $('#ex-sidecar').addEventListener('change', (ev) => { e.save_sidecar = ev.target.checked; });
    $('#ex-cal').addEventListener('change', (ev) => { e.use_calibration = ev.target.checked; });
    $('#ex-go').addEventListener('click', () => start(allFrames().filter((x) => x.frame.enabled), $('#ex-go')));
    $('#ex-one').addEventListener('click', () => { const s = selected(); if (!s) return toast('Select a frame in the table first.'); start([s], $('#ex-one')); });
    $('#ex-compare').addEventListener('click', compare);
    $('#ex-compare-noise').addEventListener('click', compareNoise);
    $('#ex-matrix').addEventListener('click', compareMatrix);
    $('#ex-cancel').addEventListener('click', () => currentJob && api.cancelJob(currentJob));
    $('#ex-pause').addEventListener('click', () => currentJob && api.post(`/api/jobs/${currentJob}/pause`, { paused: !lastJob?.paused }).then(controls).catch((err) => toast(err.message, true)));
    $('#ex-stop').addEventListener('click', () => currentJob && api.post(`/api/jobs/${currentJob}/stop-after`).then(controls).catch((err) => toast(err.message, true)));
    if (lastJob) controls(lastJob);
    $('#ex-reveal')?.addEventListener('click', () => desktop.reveal(lastOutput || e.output_dir));
    $('#ex-all').addEventListener('change', (ev) => { checkpoint(); for (const { frame } of allFrames()) frame.enabled = ev.target.checked; emit('change'); });
    rows();
    estimate();
    names();
    nameFields();
    if (lastJob) { drawStatus(lastJob); noiseSig = ''; drawNoise(lastJob); }
  }

  // Pause / Resume and Stop after this frame follow the running job.
  function controls(job) {
    if (!job) return;
    if (job.id === currentJob) lastJob = { ...lastJob, ...job };
    const pause = root.querySelector('#ex-pause');
    const stop = root.querySelector('#ex-stop');
    if (pause) { pause.textContent = job.paused ? 'Resume' : 'Pause'; pause.classList.toggle('on', !!job.paused); pause.disabled = !!job.stopping; }
    if (stop) { stop.disabled = !!job.stopping; stop.textContent = job.stopping ? 'Stopping after this frame…' : 'Stop after this frame'; }
  }

  // Clickable {fields} under the File names box, each with its value for the selected frame.
  let nameInput = null;
  async function nameFields() {
    const box = root.querySelector('#ex-fields');
    if (!box) return;
    const item = selected() || allFrames()[0];
    let vals = {};
    if (item) {
      const fx = frameExport(item.frame);
      const p = effectiveParams(item.series, item.frame);
      const [w, h] = pixelSize(item.frame, fx, p);
      vals = fields(item.series, item.frame, item.index, fx, p, w, h);
    }
    const now = new Date();
    const two = (v) => String(v).padStart(2, '0');
    vals.date = `${now.getFullYear()}-${two(now.getMonth() + 1)}-${two(now.getDate())}`; // local, as the files get it
    vals.time = `${two(now.getHours())}${two(now.getMinutes())}${two(now.getSeconds())}`;
    vals.datetime = `${two(now.getFullYear() % 100)}-${two(now.getMonth() + 1)}-${two(now.getDate())}-${two(now.getHours())}-${two(now.getMinutes())}`;
    box.innerHTML = NAME_FIELDS.map(([k, d]) => `<button type="button" class="chip" data-f="${k}" title="${esc(d)}"><b>{${k}}</b>${vals[k] != null && vals[k] !== '' ? ` <span>${esc(vals[k])}</span>` : ''}</button>`).join('');
    for (const b of box.querySelectorAll('[data-f]')) {
      b.addEventListener('mousedown', (ev) => ev.preventDefault()); // keep the cursor in the name box
      b.addEventListener('click', () => insertField(`{${b.dataset.f}}`));
    }
  }

  function insertField(token) {
    const input = nameInput && document.body.contains(nameInput) ? nameInput : root.querySelector('#ex-tpl');
    if (!input) return;
    const a = input.selectionStart ?? input.value.length, b = input.selectionEnd ?? input.value.length;
    const before = input.value.slice(0, a), after = input.value.slice(b);
    const sep = /[}\w]$/.test(before) ? '_' : ''; // keep fields apart: {roll}_{date}, not {roll}{date}
    input.value = before + sep + token + after;
    input.focus();
    const at = (before + sep + token).length;
    input.setSelectionRange(at, at);
    input.dispatchEvent(new Event(input.id === 'ex-tpl' ? 'input' : 'change', { bubbles: true }));
  }

  function rows() {
    const body = root.querySelector('#ex-table tbody');
    if (!body) return;
    if (body.contains(document.activeElement) && document.activeElement.matches('input[type=text]')) {
      // Don't rebuild under the user's cursor; just refresh the pictures.
      for (const tr of body.querySelectorAll('tr')) {
        const src = thumb(tr.dataset.id);
        const img = tr.querySelector('img');
        if (src && img) img.src = src;
      }
      return;
    }
    const sel = selected();
    body.innerHTML = '';
    const ds = dpis();
    for (const { series, frame, index } of allFrames()) {
      const fx = frameExport(frame);
      const q = frame.export.quality || 'default';
      const custom = q === 'custom';
      const tr = document.createElement('tr');
      tr.className = (sel?.frame === frame ? 'sel' : '') + (frame.enabled ? '' : ' off');
      tr.dataset.id = frame.id;
      const src = thumb(frame.id);
      tr.innerHTML = `
        <td><input type="checkbox" data-k="enabled" ${frame.enabled ? 'checked' : ''}></td>
        <td>${src ? `<img src="${src}" alt="">` : '<span class="ph"></span>'}</td>
        <td><b>${frameLabel(series, index)}</b><div class="muted">${frame.rect.w} × ${frame.rect.h} mm</div></td>
        <td><select data-k="quality">
          <option value="default" ${q === 'default' ? 'selected' : ''}>Default (${presetLabel(state.export.preset)})</option>
          ${presetOrder().map((k) => `<option value="${k}" ${q === k ? 'selected' : ''} ${presetAvailable(k) ? '' : 'disabled'}>${presetLabel(k)}</option>`).join('')}
          <option value="custom" ${custom ? 'selected' : ''}>Custom</option>
        </select>${fx.scan_dpi > fx.dpi || fx.passes > 1 ? `<div class="muted">scan ${fx.scan_dpi}${fx.passes > 1 ? ` × ${fx.passes}` : ''}</div>` : ''}</td>
        <td><select data-k="dpi" ${custom ? '' : 'disabled'}>${ds.map((d) => opt(d, fx.dpi, `${d}`)).join('')}</select></td>
        <td><select data-k="format" ${custom ? '' : 'disabled'}>${Object.keys(FORMAT_NAMES).map((k) => opt(k, fx.format, formatName(k, isBW(frame)))).join('')}</select></td>
        <td><input type="text" data-k="name" value="${esc(frame.export.name || '')}" placeholder="pattern" spellcheck="false"><div class="mono fname"></div></td>
        <td class="st"></td>`;
      tr.addEventListener('click', (ev) => { if (!ev.target.closest('input, select')) select(series, frame); });
      tr.querySelector('[data-k=enabled]').addEventListener('change', (ev) => { checkpoint(); frame.enabled = ev.target.checked; emit('change'); });
      tr.querySelector('[data-k=quality]').addEventListener('change', (ev) => {
        checkpoint();
        const v = ev.target.value;
        if (v === 'custom') Object.assign(frame.export, { scan_dpi: fx.scan_dpi, passes: fx.passes, dpi: fx.dpi, format: fx.format });
        frame.export.quality = v;
        emit('change');
      });
      for (const k of ['dpi', 'format']) {
        tr.querySelector(`[data-k=${k}]`).addEventListener('change', (ev) => {
          checkpoint();
          frame.export[k] = k === 'dpi' ? +ev.target.value : ev.target.value;
          if (k === 'dpi') frame.export.scan_dpi = Math.max(+ev.target.value, frame.export.scan_dpi || 0);
          emit('change');
        });
      }
      tr.querySelector('[data-k=name]').addEventListener('change', (ev) => { checkpoint(); frame.export.name = ev.target.value.trim(); emit('change'); });
      tr.querySelector('[data-k=name]').addEventListener('focus', (ev) => { nameInput = ev.target; });
      body.appendChild(tr);
    }
    const n = allFrames().filter((x) => x.frame.enabled).length;
    const go = root.querySelector('#ex-go');
    go.textContent = n ? `Export ${n} frame${n === 1 ? '' : 's'}` : 'Export';
    go.disabled = !n || !!currentJob;
    root.querySelector('#ex-one').disabled = !sel || !!currentJob;
    root.querySelector('#ex-compare').disabled = !sel || !!currentJob;
    root.querySelector('#ex-compare-noise').disabled = !sel || !!currentJob;
    root.querySelector('#ex-matrix').disabled = !sel || !!currentJob;
    const all = root.querySelector('#ex-all');
    all.checked = n === allFrames().length && n > 0;
    all.indeterminate = n > 0 && n < allFrames().length;
    root.querySelector('#ex-count').textContent = `${allFrames().length} frames`;
    names();
    paintStatus();
  }

  // Example name and each row's real file name.
  let nameSeq = 0;
  async function names() {
    const id = ++nameSeq;
    const list = allFrames();
    const ex = root.querySelector('#ex-name-example');
    for (const item of list) {
      const res = await nameFor(item).catch(() => null);
      if (id !== nameSeq) return;
      const cell = root.querySelector(`tr[data-id="${item.frame.id}"] .fname`);
      if (cell && res) { cell.textContent = res.text; cell.classList.toggle('warn', !res.ok); }
      if (ex && item === list[0] && res) ex.textContent = `e.g. ${res.text}`;
    }
    if (ex && !list.length) ex.textContent = '';
  }

  async function nameFor({ series, frame, index }, quality = null) {
    const fx = quality ? presetExport(quality) : frameExport(frame);
    const p = effectiveParams(series, frame);
    const [w, h] = pixelSize(frame, fx, p);
    const res = await api.filename(frame.export.name || state.export.filename_template, fields(series, frame, index, fx, p, w, h));
    return { text: `${res.name}${FORMAT_EXT[fx.format]}`, ok: res.ok };
  }

  // The saved picture's size in pixels.
  function pixelSize(frame, fx, p) {
    const inset = 1 - 2 * (p.crop_inset || 0) / 100;
    const w = Math.round(frame.rect.w / 25.4 * fx.dpi * inset);
    const h = Math.round(frame.rect.h / 25.4 * fx.dpi * inset);
    return p.rotate === 90 || p.rotate === 270 ? [h, w] : [w, h];
  }

  function fields(series, frame, index, fx, p, w, h) {
    return {
      roll: rollOf(series), segment: seriesNumber(series), strip: seriesNumber(series), frame: framePos(series, index) + 1,
      frame_no: frameNo(frame, index, series), n: runningNo(frame),
      label: frameLabel(series, index), dpi: fx.dpi, format: FORMAT_LABEL[fx.format], depth: fx.depth,
      film: { color_negative: 'C41', bw_negative: 'BW', slide: 'E6' }[p.film_type],
      color: p.output === 'bw' || p.film_type === 'bw_negative' ? 'bw' : 'color',
      width: w, height: h, wmm: Math.round(frame.rect.w * 10) / 10, hmm: Math.round(frame.rect.h * 10) / 10,
      quality: fx.quality,
      passes: fx.passes > 1 || !noiseOn() ? `${fx.passes}pass${fx.passes === 1 ? '' : 'es'}` : 'Npasses',
      noise: noiseOn() ? state.export.noise : 'off',
    };
  }

  function presetExport(name) {
    const p = presets()[name];
    return { quality: name, scan_dpi: Math.max(p.dpi, p.scan_dpi), passes: p.passes, dpi: p.dpi, format: p.format, depth: p.format === 'tiff16' ? 16 : 8 };
  }

  let estSeq = 0;
  async function estimate() {
    const el = root.querySelector('#ex-estimate');
    if (!el) return;
    const e = state.export;
    const r = selected()?.frame.rect || allFrames()[0]?.frame.rect || { w: 36, h: 24 };
    const id = ++estSeq;
    try {
      const ns = noiseSettings();
      const est = await api.post('/api/quality/estimate', { w_mm: Math.max(r.w, r.h), h_mm: Math.min(r.w, r.h), scan_dpi: Math.max(e.scan_dpi, e.dpi), dpi: e.dpi, passes: e.passes, format: e.format, noise_target: ns.noise_target, max_passes: ns.max_passes });
      if (id !== estSeq) return;
      const eff = state.config.effective_ppi;
      const details = [
        `Print at full quality (300 ppi): ${est.print_cm_300[0]} × ${est.print_cm_300[1]} cm; at 240 ppi ${est.print_cm_240[0]} × ${est.print_cm_240[1]} cm.`,
        `The 9000F resolves about ${eff} ppi of real detail from film: this frame holds about ${est.detail_pixels[0]} × ${est.detail_pixels[1]} px of detail, sharp up to ${est.detail_print_cm_300[0]} × ${est.detail_print_cm_300[1]} cm at 300 ppi. Larger files enlarge more smoothly but don't add detail.`,
        est.noise_reduction_factor > 1 ? `${est.oversampling > 1 ? `Oversampling ${est.oversampling}× ` : ''}${est.oversampling > 1 && est.passes > 1 ? 'and ' : ''}${est.passes > 1 ? `${est.passes} passes ` : ''}reduce random noise ${ns.noise_target && !est.passes_expected ? 'up to' : 'about'} ${est.noise_reduction_factor}× before the negative is inverted.` : '',
        est.ram_gb >= 1 && !est.ram_warning ? `Uses about ${est.ram_gb} GB of memory while processing each frame.` : '',
        est.scan_time_measured ? '' : 'The scan time is a guess until the first real scan at this resolution.',
      ].filter(Boolean).join('\n\n');
      el.innerHTML = `
        <div><b>${est.pixels[0]} × ${est.pixels[1]} px</b> · ${fmtMB(est.file_mb)} · ${est.print_cm_300[0]} × ${est.print_cm_300[1]} cm at 300 ppi · ${ns.noise_target && !est.passes_expected ? 'up to ' : '~'}${fmtTime(est.scan_seconds)}/frame ${info(details)}</div>
        ${ns.noise_target ? `<div>Noise removal: ${est.passes_expected ? `about <b>${est.passes} passes</b> (${est.pass_noise_pct}% → ${est.noise_left_pct}%)` : `<b>${est.passes_range[0]}–${est.passes_range[1]} passes</b>`}, ${fmtTime(est.seconds_per_pass)} each ${info(est.passes_expected ? `Expected from the noise measured on your last scan: ${est.pass_noise_pct}% per pass, ${est.noise_left_pct}% after ${est.passes} passes. The real number depends on the film.` : 'Depends on the film: NegaScan measures the noise after each pass and stops at the goal.')}</div>` : ''}
        ${est.ram_warning ? `<div class="warn">Needs about ${est.ram_gb} GB of memory per frame, a lot for this ${est.machine_ram_gb} GB computer: close other apps, or use a lower quality.</div>` : ''}`;
    } catch { el.textContent = ''; }
  }

  async function compare() {
    const s = selected();
    if (!s) return toast('Select a frame first.');
    const r = await dialog('Compare qualities', [
      { name: 'q', label: `Export ${frameLabel(s.series, s.index)} at`, checks: presetOrder().filter((k) => presetAvailable(k)).map((k) => [k, presetLabel(k), ['high', 'max', 'ultra'].includes(k)]) },
    ], 'Export', 'Each quality is saved as its own file, with the quality name at the end, so you can compare them side by side.');
    if (!r || !r.q.length) return;
    start(r.q.map((q) => ({ ...s, quality: q })), root.querySelector('#ex-compare'));
  }

  async function compareNoise() {
    const s = selected();
    if (!s) return toast('Select a frame first.');
    const fx = frameExport(s.frame);
    const most = state.config.max_passes || 16;
    const r = await dialog('Compare noise removal', [
      { name: 'p', label: `Save ${frameLabel(s.series, s.index)} after`, checks: [1, 2, 3, 4, 6, 8, 12, 16].filter((n) => n <= most).map((n) => [String(n), `${n} pass${n === 1 ? '' : 'es'}`, [1, 2, 4, 8].includes(n)]) },
    ], 'Scan and save', `NegaScan scans the frame at ${fx.scan_dpi} dpi (saved at ${fx.dpi} dpi, the quality's resolution) as many times as the largest number you tick, lines the passes up and saves the average after each number ticked: files ending in _1pass, _2passes, _4passes... The files differ only in noise. It takes as long as that many passes; the noise measured is shown when it's done.`);
    if (!r || !r.p.length) return;
    start([{ ...s, savePasses: r.p.map(Number) }], root.querySelector('#ex-compare-noise'));
  }

  async function compareMatrix() {
    const s = selected();
    if (!s) return toast('Select a frame first.');
    const levels = noiseLevels();
    const order = state.config.noise_order || Object.keys(levels);
    const r = await dialog('Compare matrix', [
      { name: 'q', label: 'Qualities (columns, rising to the right)', checks: presetOrder().filter((k) => presetAvailable(k)).map((k) => [k, presetLabel(k), ['high', 'extra'].includes(k)]) },
      { name: 'n', label: 'Noise removal (rows, rising to the top)', checks: order.map((k) => [k, levels[k]?.label || k, ['off', 'light', 'medium'].includes(k)]) },
    ], 'Next', `${frameLabel(s.series, s.index)} is scanned once per quality, with as many passes as the strongest noise level needs, and saved at each noise level as soon as that level would stop. Files end in _quality_noise; a contact sheet (_matrix.jpg) shows the same 3 mm of film in every cell.`);
    if (!r || !r.q.length || !r.n.length) return;
    // How long: per quality, the passes the strongest chosen level is expected to take.
    const rect = s.frame.rect;
    let seconds = 0;
    for (const q of r.q) {
      const p = presets()[q];
      const strongest = r.n.map((k) => levels[k]).filter((l) => l?.target).sort((a, b) => a.target - b.target)[0];
      const est = await api.post('/api/quality/estimate', { w_mm: Math.max(rect.w, rect.h), h_mm: Math.min(rect.w, rect.h), scan_dpi: Math.max(p.dpi, p.scan_dpi), dpi: p.dpi, passes: p.passes, format: p.format, noise_target: strongest?.target ?? null, max_passes: strongest?.max_passes ?? null });
      seconds += est.scan_seconds;
    }
    if (!confirm(`${r.q.length} qualit${r.q.length === 1 ? 'y' : 'ies'} × ${r.n.length} noise level${r.n.length === 1 ? '' : 's'}: about ${fmtTime(seconds)} of scanning. Start?`)) return;
    start(r.q.map((q) => ({ ...s, quality: q, matrixLevels: r.n.map((k) => ({ name: k, target: levels[k]?.target ?? null, max_passes: levels[k]?.max_passes ?? null })) })), root.querySelector('#ex-matrix'));
  }

  function toJob(list) {
    return list.map(({ series, frame, index, quality, savePasses, matrixLevels }) => {
      if (matrixLevels) {
        const fx = presetExport(quality);
        const nameTpl = frame.export.name || state.export.filename_template;
        return {
          id: `${frame.id}~m~${quality}`, label: `${frameLabel(series, index)} ${presetLabel(quality)}`,
          ...place(series, frame, index),
          rect: frame.rect, params: effectiveParams(series, frame),
          dpi: fx.dpi, scan_dpi: fx.scan_dpi, passes: fx.passes, noise_target: 0, save_levels: matrixLevels,
          format: fx.format, depth: fx.depth, quality: fx.quality, name: nameTpl,
        };
      }
      if (savePasses) {
        const fx = frameExport(frame);
        return {
          id: `${frame.id}~noise`, label: `${frameLabel(series, index)} noise comparison`,
          ...place(series, frame, index),
          rect: frame.rect, params: effectiveParams(series, frame),
          dpi: fx.dpi, scan_dpi: fx.scan_dpi, passes: 1, noise_target: 0, save_passes: savePasses,
          format: fx.format, depth: fx.depth, quality: fx.quality, ...(frame.export.name ? { name: frame.export.name } : {}),
        };
      }
      const fx = quality ? presetExport(quality) : frameExport(frame);
      const nameTpl = frame.export.name || state.export.filename_template;
      return {
        id: quality ? `${frame.id}~${quality}` : frame.id,
        label: frameLabel(series, index) + (quality ? ` ${presetLabel(quality)}` : ''),
        ...place(series, frame, index),
        rect: frame.rect, params: effectiveParams(series, frame),
        dpi: fx.dpi, scan_dpi: fx.scan_dpi, passes: fx.passes, format: fx.format, depth: fx.depth, quality: fx.quality,
        ...(quality ? { name: nameTpl.includes('{quality}') ? nameTpl : `${nameTpl}_{quality}` } : frame.export.name ? { name: frame.export.name } : {}),
      };
    });
  }

  async function start(list, button) {
    if (!list.length) return toast('Nothing to export: tick or select a frame first.');
    if (currentJob) return toast('An export is already running.');
    if (!state.device) return toast('No scanner selected.', true);
    if (!state.export.output_dir) return toast('Choose a folder on the Export page.', true);
    const e = state.export;
    const body = {
      device: state.device, roll: state.roll, frames: toJob(list), output_dir: e.output_dir,
      filename_template: e.filename_template, dpi: e.dpi, scan_dpi: Math.max(e.scan_dpi, e.dpi), passes: e.passes, ...noiseSettings(),
      format: e.format, depth: e.depth, jpeg_quality: e.jpeg_quality, save_raw: e.save_raw, save_sidecar: e.save_sidecar,
      use_calibration: e.use_calibration,
    };
    const label = button?.textContent;
    try {
      const job = await api.createJob(body);
      currentJob = job.id;
      if (state.page !== 'export') toast(`Exporting ${list.length} file${list.length === 1 ? '' : 's'}… (progress on the Export page)`);
      if (button) button.disabled = true;
      root.querySelector('#ex-progress')?.classList.remove('hidden');
      controls({ id: job.id, paused: false, stopping: false });
      emit('busy', true);
      const fin = await watchJob(job.id, (j) => {
        lastJob = j;
        const pct = Math.round(j.progress * 100);
        const bar = root.querySelector('#ex-progress .bar > div');
        if (bar) bar.style.width = `${pct}%`;
        const msg = root.querySelector('#ex-msg');
        if (msg) msg.textContent = j.message || '';
        if (button && button.id !== 'ex-go') button.textContent = `Exporting… ${pct}%`;
        controls(j);
        drawStatus(j);
      });
      lastJob = fin;
      if (fin.status === 'error') toast(fin.error, true);
      else if (fin.status === 'cancelled') toast('Export cancelled.');
      else if (fin.stopping) toast(fin.message || 'Stopped.');
      else toast(compareSummary(fin) || fin.message || 'Export complete.');
      const msg = root.querySelector('#ex-msg');
      if (msg) msg.textContent = fin.error || fin.message || '';
      drawStatus(fin);
      if (fin.result?.output_dir) {
        lastOutput = fin.result.output_dir;
        root.querySelector('#ex-reveal')?.classList.remove('hidden');
        state.exported = true;
        emit('exported');
      }
    } catch (err) {
      toast(err.message, true);
    } finally {
      currentJob = null;
      root.querySelector('#ex-progress')?.classList.add('hidden');
      if (button) { button.disabled = false; if (button.id !== 'ex-go') button.textContent = label; }
      emit('busy', false);
      rows();
      estimate(); // the noise just measured sets the expected passes
    }
  }
  runScan = start;

  // Per-row status from the running and earlier jobs (kept when the table is rebuilt).
  // Noise removal panel: the chart, the picture after each pass, the matrix.
  const noiseView = { frameId: null, n: null, actual: false, spot: null, spots: {} }; // spots: base frame id -> {fx, fy}
  let noiseSig = '';
  function drawNoise(job) {
    const box = root.querySelector('#ex-noise-panel');
    if (!box) return;
    const items = (job.items || []).filter((it) => it.noise_log?.length || it.matrix?.length);
    const sig = JSON.stringify([job.id, noiseView.frameId, items.map((it) => [it.frame_id, it.noise_log?.length, it.crops?.length, it.matrix?.length, it.status, it.spot]), job.result?.matrix_sheet]);
    if (sig === noiseSig) return;
    noiseSig = sig;
    box.replaceChildren();
    if (!items.length) return;
    const scanning = items.find((it) => it.status === 'scanning' || it.status === 'processing');
    let item = items.find((it) => it.frame_id === noiseView.frameId) || scanning || items[items.length - 1];
    const panel = document.createElement('section');
    panel.className = 'noise-panel';
    const head = document.createElement('div');
    head.className = 'row';
    const title = document.createElement('div');
    title.className = 'title';
    title.textContent = 'Noise removal, pass by pass';
    head.appendChild(title);
    if (items.length > 1) {
      const sel = document.createElement('select');
      for (const it of items) {
        const o = document.createElement('option');
        o.value = it.frame_id; o.textContent = it.label; o.selected = it === item;
        sel.appendChild(o);
      }
      sel.addEventListener('change', () => { noiseView.frameId = sel.value; noiseView.n = null; noiseSig = ''; drawNoise(job); });
      head.appendChild(sel);
    } else {
      const l = document.createElement('span'); l.className = 'muted'; l.textContent = item.label; head.appendChild(l);
    }
    panel.appendChild(head);
    const cols = document.createElement('div');
    cols.className = 'noise-cols';
    if (item.noise_log?.length) cols.appendChild(noiseChart(item));
    // The spot to look at is chosen per frame, on the frame's own picture.
    const base = item.frame_id.split('~')[0];
    const fr = allFrames().find((x) => x.frame.id === base);
    const jobThumb = job.items?.some((it) => it.frame_id === item.frame_id && it.status === 'done') ? api.thumbUrl(job.id, item.frame_id) : '';
    const frameInfo = fr ? { thumb: thumb(base) || jobThumb, params: effectiveParams(fr.series, fr.frame), rect: fr.frame.rect } : null;
    noiseView.spot = noiseView.spots[base] || null;
    noiseView.onSpot = () => { noiseView.spots[base] = noiseView.spot; noiseSig = ''; drawNoise(lastJob || job); };
    cols.appendChild(passViewer(job.id, item, noiseView, frameInfo));
    panel.appendChild(cols);
    const mItem = (job.items || []).find((it) => it.matrix?.length);
    const matrix = matrixGrid(job.id, job.items || [], {
      quality: (q) => presetLabel(q) || q,
      level: (k) => noiseLevels()[k]?.label || k,
      qualityOrder: presetOrder(),
      levelOrder: state.config.noise_order || Object.keys(noiseLevels()),
    }, mItem ? noiseView.spots[mItem.frame_id.split('~')[0]] || null : null);
    if (matrix.childElementCount) {
      const mt = document.createElement('div');
      mt.className = 'title sub';
      mt.innerHTML = `Matrix: quality × noise removal ${info('The same 3 mm of film in every cell (the spot chosen above). Quality rises to the right and noise removal to the top: the top right cell is the best of both, and the slowest.')}`;
      panel.append(mt, matrix);
      if (job.result?.matrix_sheet) {
        const p = document.createElement('div');
        p.className = 'mono';
        p.textContent = `Contact sheet: ${job.result.matrix_sheet}`;
        panel.appendChild(p);
      }
    }
    box.appendChild(panel);
  }

  function drawStatus(job) {
    drawNoise(job);
    for (const it of job.items || []) {
      if (it.status === 'done') noteCapture(it.bits);
      const fid = it.frame_id.split('~')[0];
      const files = (it.files || []).filter((f) => !f.endsWith('.json')).map((f) => f.split(/[\\/]/).pop());
      const mine = statusOf[fid]?.job === job.id ? statusOf[fid] : { job: job.id, items: {} };
      const fr = allFrames().find((x) => x.frame.id === fid)?.frame;
      if (fr && it.status === 'done' && !it.frame_id.includes('~')) fr.saved = true; // saved: safe to take the film out
      const depthTxt = it.bits ? (fr && isBW(fr) ? `, ${it.bits}-bit grey` : `, ${it.bits * 3}-bit colour`) : '';
      const got = it.status === 'done' && it.dpi ? ` (${it.scan_dpi && it.scan_dpi !== it.dpi ? `${it.scan_dpi}→` : ''}${it.dpi} dpi${depthTxt}${it.compare ? '' : passesTxt(it)})` : '';
      const cmp = it.compare ? ` · noise ${it.compare.map((c) => `${c.passes}×: ${c.noise_left != null ? pct(c.noise_left) : '?'}`).join(', ')}` : it.matrix ? ` · ${it.matrix.length} noise levels` : '';
      const live = it.status === 'scanning' && it.noise_log?.length ? ` · pass ${it.noise_log[it.noise_log.length - 1].pass}${it.noise_log[it.noise_log.length - 1].measured != null ? `, noise ${pct(it.noise_log[it.noise_log.length - 1].measured)}` : ''}` : '';
      mine.items[it.frame_id] = it.status === 'done' ? `✓ ${files.join(', ')}${got}${cmp}` : it.status === 'skipped' ? `– ${it.error || 'skipped'}`
        : it.error ? `✗ ${it.error}` : `${it.status}${live}`;
      statusOf[fid] = mine;
    }
    paintStatus();
  }

  function paintStatus() {
    for (const [fid, st] of Object.entries(statusOf)) {
      const cell = root.querySelector(`tr[data-id="${fid}"] .st`);
      if (!cell) continue;
      cell.innerHTML = Object.values(st.items).map((t) => `<div class="${t.startsWith('✓') ? 'ok' : t.startsWith('✗') ? 'err' : ''}">${esc(t)}</div>`).join('');
    }
  }

  on('change', () => { if (state.page === 'export') rows(); });
  on('selection', () => { if (state.page === 'export') { rows(); estimate(); nameFields(); } });
  on('thumbs', () => { if (state.page === 'export') rows(); });
  on('page', (p) => { if (p === 'export') render(); });
  on('caps', () => { if (state.page === 'export') render(); });
  on('capture', () => { const el = root.querySelector('#ex-scanner'); if (el) el.innerHTML = scannerLine(); });
  on('quality', () => { if (state.page === 'export') render(); });
  window.addEventListener('negascan-desktop', () => { if (state.page === 'export') render(); });
}

function noiseOn() { return !!noiseSettings().noise_target; }

// {n}: the frame's running number in the roll, after the frames taken out of the holder earlier.
// With two rolls in the holder each roll counts on its own.
function runningNo(frame) {
  const all = allFrames();
  const me = all.find((x) => x.frame === frame);
  const roll = me ? rollOf(me.series) : state.roll;
  return earlierCount(roll) + all.filter((x) => rollOf(x.series) === roll).findIndex((x) => x.frame === frame) + 1;
}

// What a job frame needs to know about its place in the roll.
function place(series, frame, index) {
  return { strip: seriesNumber(series), segment: seriesNumber(series), index: framePos(series, index) + 1,
    frame_no: frameNo(frame, index, series), n: runningNo(frame), roll: rollOf(series) };
}

function noiseSummary() {
  const e = state.export;
  if (!noiseOn()) return 'Off: each frame is scanned as many times as the quality says. Pick a level to scan extra passes until the noise is low enough.';
  const n = noiseLevels()[e.noise];
  const goal = `NegaScan measures the noise after each pass and stops once it is below ${pct(e.noise_target)} of the signal (at most ${e.max_passes} passes).`;
  return `${n ? '' : 'Custom: '}${goal} Film grain stays: it is part of the picture. The same level gives the same noise at any resolution.`;
}

function passesTxt(it) {
  if (!it.passes || it.passes < 2) return '';
  const goal = it.noise_target ? (it.noise_reached ? ', goal reached' : `, goal ${pct(it.noise_target)} not reached`) : '';
  return `, ${it.passes} passes${it.noise_left != null ? `, noise ${pct(it.noise_left)}` : ''}${goal}`;
}

function compareSummary(job) {
  const it = (job.items || []).find((x) => x.compare);
  if (!it) return '';
  return `Saved ${it.compare.length} files. Noise left: ${it.compare.map((c) => `${c.passes} pass${c.passes === 1 ? '' : 'es'} ${c.noise_left != null ? pct(c.noise_left) : '?'}`).join(', ')}.`;
}

function isBW(frame) { return frame.params?.film_type === 'bw_negative' || frame.params?.output === 'bw'; }
function opt(v, cur, text) { return `<option value="${v}" ${String(v) === String(cur) ? 'selected' : ''}>${text}</option>`; }
function fmtTime(s) { return s < 90 ? `${s} s` : `${Math.round(s / 60)} min`; }
function fmtMB(mb) { return mb >= 1024 ? `${(mb / 1024).toFixed(1)} GB` : `${mb} MB`; }
function esc(s) { return String(s ?? '').replace(/&/g, '&amp;').replace(/"/g, '&quot;').replace(/</g, '&lt;'); }
