// Export page: quality and file settings for the roll, a table with one row
// per frame (each frame can have its own quality, resolution, format and
// name), batch or single export, and a side-by-side quality comparison.

import { state, emit, on, frameLabel, seriesNumber, selected, select, allFrames, toast, dialog, checkpoint, frameNo, maxDpi } from './state.js';
import { effectiveParams } from './planner.js';
import { api, watchJob, desktop } from './api.js';
import {
  presets, presetOrder, presetLabel, applyPreset, matchPreset, frameExport, FORMAT_NAMES, FORMAT_LABEL, FORMAT_EXT,
  presetButtons, presetAvailable, unavailableNote, scannerLine, noteCapture, formatName,
} from './quality.js';
import { thumb } from './thumbs.js';

let runScan = null;

// Scan and save the given frames ([{series, frame, index}]) with their export settings.
export function scanFrames(list, button) {
  if (runScan) runScan(list, button);
}

const FIELD_HELP = '{roll} {segment} {frame_no} {frame} {n} {label} {dpi} {format} {depth} {film} {color} {width} {height} {wmm} {hmm} {quality} {date} {time}';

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
            <div class="title">Quality <span class="muted">${presetLabel(e.preset)}</span></div>
            ${presetButtons('ex-preset', e.preset)}
            <div class="muted">${e.preset === 'custom' ? 'Custom: your own values below.' : esc(presets()[e.preset]?.summary || '')}</div>
            <div class="muted scanner-line" id="ex-scanner">${scannerLine()}</div>
            <div class="form">
              <label>Preview</label><select data-k="preview_dpi">${[75, 150, 300].map((d) => opt(d, e.preview_dpi, `${d} dpi`)).join('')}</select>
              <label title="Resolution of Rescan on the Adjust page">Rescan</label><select data-k="frame_preview_dpi">${ds.map((d) => opt(d, e.frame_preview_dpi, `${d} dpi`)).join('')}</select>
              <label title="Resolution the scanner reads. Higher than Saved = oversampling (cleaner)">Scan at</label><select data-k="scan_dpi">${ds.map((d) => opt(d, e.scan_dpi, `${d} dpi`)).join('')}</select>
              <label title="Scans of each frame averaged together">Passes</label><select data-k="passes">${[1, 2, 3, 4].map((n) => opt(n, e.passes, `${n}`)).join('')}</select>
              <label>Saved at</label><select data-k="dpi">${ds.map((d) => opt(d, e.dpi, `${d} dpi`)).join('')}</select>
              <label>Format</label><select data-k="format">${Object.keys(FORMAT_NAMES).map((k) => opt(k, e.format, formatName(k, state.filmType === 'bw_negative'))).join('')}</select>
            </div>
            <div class="estimate" id="ex-estimate"></div>
          </section>
          <section>
            <div class="title">Files</div>
            <label class="block">Folder
              <div class="row" style="flex-wrap:nowrap"><input id="ex-dir" type="text" value="${esc(e.output_dir)}" spellcheck="false" style="flex:1">${desktop.available ? '<button class="small" id="ex-pick">Choose…</button>' : ''}</div></label>
            <label class="block">File names <input id="ex-tpl" type="text" value="${esc(e.filename_template)}" spellcheck="false"></label>
            <div class="muted">Fields: ${FIELD_HELP}</div>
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
            <div class="spacer"></div>
            <span class="mono" id="ex-count"></span>
          </div>
          <div class="row hidden" id="ex-progress"><div class="bar" style="flex:1"><div></div></div><button class="small" id="ex-cancel">Cancel</button></div>
          <div class="row"><span class="mono" id="ex-msg" style="flex:1"></span>${desktop.available ? '<button class="small hidden" id="ex-reveal">Show in Finder</button>' : ''}</div>
          <table class="ftable" id="ex-table">
            <thead><tr><th><input type="checkbox" id="ex-all" title="Export all / none"></th><th></th><th>Frame</th><th>Quality</th><th>Saved</th><th>Format</th><th>File name</th><th>Status</th></tr></thead>
            <tbody></tbody>
          </table>
          ${allFrames().length ? '' : '<div class="empty">No frames yet: mark them on the Select page.</div>'}
        </section>
      </div>`;
    const $ = (q) => root.querySelector(q);
    for (const b of root.querySelectorAll('#ex-preset [data-p]')) b.addEventListener('click', () => { applyPreset(b.dataset.p); emit('quality'); render(); });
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
    $('#ex-tpl').addEventListener('input', (ev) => { e.filename_template = ev.target.value.trim() || '{roll}_{segment}-{frame_no}'; names(); });
    $('#ex-q')?.addEventListener('change', (ev) => { e.jpeg_quality = +ev.target.value; });
    $('#ex-raw').addEventListener('change', (ev) => { e.save_raw = ev.target.checked; });
    $('#ex-sidecar').addEventListener('change', (ev) => { e.save_sidecar = ev.target.checked; });
    $('#ex-cal').addEventListener('change', (ev) => { e.use_calibration = ev.target.checked; });
    $('#ex-go').addEventListener('click', () => start(allFrames().filter((x) => x.frame.enabled), $('#ex-go')));
    $('#ex-one').addEventListener('click', () => { const s = selected(); if (!s) return toast('Select a frame in the table first.'); start([s], $('#ex-one')); });
    $('#ex-compare').addEventListener('click', compare);
    $('#ex-cancel').addEventListener('click', () => currentJob && api.cancelJob(currentJob));
    $('#ex-reveal')?.addEventListener('click', () => desktop.reveal(lastOutput || e.output_dir));
    $('#ex-all').addEventListener('change', (ev) => { checkpoint(); for (const { frame } of allFrames()) frame.enabled = ev.target.checked; emit('change'); });
    rows();
    estimate();
    names();
    if (lastJob) drawStatus(lastJob);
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
      body.appendChild(tr);
    }
    const n = allFrames().filter((x) => x.frame.enabled).length;
    const go = root.querySelector('#ex-go');
    go.textContent = n ? `Export ${n} frame${n === 1 ? '' : 's'}` : 'Export';
    go.disabled = !n || !!currentJob;
    root.querySelector('#ex-one').disabled = !sel || !!currentJob;
    root.querySelector('#ex-compare').disabled = !sel || !!currentJob;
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
    const inset = 1 - 2 * (p.crop_inset || 0) / 100;
    let w = Math.round(frame.rect.w / 25.4 * fx.dpi * inset);
    let h = Math.round(frame.rect.h / 25.4 * fx.dpi * inset);
    if (p.rotate === 90 || p.rotate === 270) [w, h] = [h, w];
    const res = await api.filename(frame.export.name || state.export.filename_template, fields(series, frame, index, fx, p, w, h));
    return { text: `${res.name}${FORMAT_EXT[fx.format]}`, ok: res.ok };
  }

  function fields(series, frame, index, fx, p, w, h) {
    return {
      roll: state.roll, segment: seriesNumber(series), strip: seriesNumber(series), frame: index + 1,
      frame_no: frameNo(frame, index), n: allFrames().findIndex((x) => x.frame === frame) + 1,
      label: frameLabel(series, index), dpi: fx.dpi, format: FORMAT_LABEL[fx.format], depth: fx.depth,
      film: { color_negative: 'C41', bw_negative: 'BW', slide: 'E6' }[p.film_type],
      color: p.output === 'bw' || p.film_type === 'bw_negative' ? 'bw' : 'color',
      width: w, height: h, wmm: Math.round(frame.rect.w * 10) / 10, hmm: Math.round(frame.rect.h * 10) / 10,
      quality: fx.quality,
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
      const est = await api.post('/api/quality/estimate', { w_mm: Math.max(r.w, r.h), h_mm: Math.min(r.w, r.h), scan_dpi: Math.max(e.scan_dpi, e.dpi), dpi: e.dpi, passes: e.passes, format: e.format });
      if (id !== estSeq) return;
      const eff = state.config.effective_ppi;
      el.innerHTML = `
        <div><b>${est.pixels[0]} × ${est.pixels[1]} px</b> (${est.megapixels} MP) · about ${fmtMB(est.file_mb)} · scan ${est.scan_time_measured ? 'about' : 'roughly'} ${fmtTime(est.scan_seconds)} per frame${est.scan_time_measured ? '' : ' (a guess until the first real scan at this resolution)'}</div>
        ${est.ram_warning ? `<div class="warn">Needs about ${est.ram_gb} GB of memory per frame, a lot for this ${est.machine_ram_gb} GB computer: close other apps, or use a lower quality.</div>` : est.ram_gb >= 1 ? `<div class="muted">Uses about ${est.ram_gb} GB of memory while processing each frame.</div>` : ''}
        <div>Print at full quality (300 ppi): <b>${est.print_cm_300[0]} × ${est.print_cm_300[1]} cm</b>; at 240 ppi ${est.print_cm_240[0]} × ${est.print_cm_240[1]} cm.</div>
        <div class="muted">The 9000F resolves about ${eff} ppi of real detail from film: this frame holds about ${est.detail_pixels[0]} × ${est.detail_pixels[1]} px of detail, sharp up to ${est.detail_print_cm_300[0]} × ${est.detail_print_cm_300[1]} cm at 300 ppi. Larger files enlarge more smoothly but don't add detail.</div>
        ${est.noise_reduction_factor > 1 ? `<div class="muted">Oversampling ${est.oversampling}× ${e.passes > 1 ? `and ${e.passes} passes ` : ''}reduce random noise about ${est.noise_reduction_factor}× before the negative is inverted.</div>` : ''}`;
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

  function toJob(list) {
    return list.map(({ series, frame, index, quality }) => {
      const fx = quality ? presetExport(quality) : frameExport(frame);
      const nameTpl = frame.export.name || state.export.filename_template;
      return {
        id: quality ? `${frame.id}~${quality}` : frame.id,
        label: frameLabel(series, index) + (quality ? ` ${presetLabel(quality)}` : ''),
        strip: seriesNumber(series), segment: seriesNumber(series), index: index + 1, frame_no: frameNo(frame, index),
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
      filename_template: e.filename_template, dpi: e.dpi, scan_dpi: Math.max(e.scan_dpi, e.dpi), passes: e.passes,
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
      emit('busy', true);
      const fin = await watchJob(job.id, (j) => {
        lastJob = j;
        const pct = Math.round(j.progress * 100);
        const bar = root.querySelector('#ex-progress .bar > div');
        if (bar) bar.style.width = `${pct}%`;
        const msg = root.querySelector('#ex-msg');
        if (msg) msg.textContent = j.message || '';
        if (button && button.id !== 'ex-go') button.textContent = `Exporting… ${pct}%`;
        drawStatus(j);
      });
      lastJob = fin;
      if (fin.status === 'error') toast(fin.error, true);
      else if (fin.status === 'cancelled') toast('Export cancelled.');
      else toast(fin.message || 'Export complete.');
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
    }
  }
  runScan = start;

  // Per-row status from the running and earlier jobs (kept when the table is rebuilt).
  function drawStatus(job) {
    for (const it of job.items || []) {
      if (it.status === 'done') noteCapture(it.bits);
      const fid = it.frame_id.split('~')[0];
      const files = (it.files || []).filter((f) => !f.endsWith('.json')).map((f) => f.split(/[\\/]/).pop());
      const mine = statusOf[fid]?.job === job.id ? statusOf[fid] : { job: job.id, items: {} };
      const fr = allFrames().find((x) => x.frame.id === fid)?.frame;
      const depthTxt = it.bits ? (fr && isBW(fr) ? `, ${it.bits}-bit grey` : `, ${it.bits * 3}-bit colour`) : '';
      const got = it.status === 'done' && it.dpi ? ` (${it.scan_dpi && it.scan_dpi !== it.dpi ? `${it.scan_dpi}→` : ''}${it.dpi} dpi${depthTxt})` : '';
      mine.items[it.frame_id] = it.status === 'done' ? `✓ ${files.join(', ')}${got}` : it.error ? `✗ ${it.error}` : it.status;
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
  on('selection', () => { if (state.page === 'export') { rows(); estimate(); } });
  on('thumbs', () => { if (state.page === 'export') rows(); });
  on('page', (p) => { if (p === 'export') render(); });
  on('caps', () => { if (state.page === 'export') render(); });
  on('capture', () => { const el = root.querySelector('#ex-scanner'); if (el) el.innerHTML = scannerLine(); });
  on('quality', () => { if (state.page === 'export') render(); });
  window.addEventListener('negascan-desktop', () => { if (state.page === 'export') render(); });
}

function isBW(frame) { return frame.params?.film_type === 'bw_negative' || frame.params?.output === 'bw'; }
function opt(v, cur, text) { return `<option value="${v}" ${String(v) === String(cur) ? 'selected' : ''}>${text}</option>`; }
function fmtTime(s) { return s < 90 ? `${s} s` : `${Math.round(s / 60)} min`; }
function fmtMB(mb) { return mb >= 1024 ? `${(mb / 1024).toFixed(1)} GB` : `${mb} MB`; }
function esc(s) { return String(s ?? '').replace(/&/g, '&amp;').replace(/"/g, '&quot;').replace(/</g, '&lt;'); }
