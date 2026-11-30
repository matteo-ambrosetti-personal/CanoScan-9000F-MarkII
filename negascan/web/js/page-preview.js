// Preview page: holder, film, preview resolution, the view orientation and
// the holder setup (its film windows, found once with the empty holder, and
// the scanner calibration made at the same time).

import { state, emit, on, toast, holder, holderProfile, dialog, maxDpi } from './state.js';
import { api, watchJob } from './api.js';
import { presets, presetOrder, noteCapture } from './quality.js';

export function windowsBox(windows, pad = 2) {
  if (!windows?.length) return null;
  const x0 = Math.min(...windows.map((w) => w.x)) - pad;
  const y0 = Math.min(...windows.map((w) => w.y)) - pad;
  const x1 = Math.max(...windows.map((w) => w.x + w.w)) + pad;
  const y1 = Math.max(...windows.map((w) => w.y + w.h)) + pad;
  return { x: Math.max(0, x0), y: Math.max(0, y0), w: x1 - Math.max(0, x0), h: y1 - Math.max(0, y0) };
}

export function initPreviewPage(view) {
  const root = document.getElementById('side-preview');
  let calStatus = [];

  // The 35mm holder has two film slits: an older setup may have saved a
  // third opening (e.g. its calibration slots). Keep the two slits.
  function pruneWindows() {
    const wins = holderProfile().windows || [];
    if (state.holderId !== '35mm' || wins.length <= 2 || pruning) return;
    const slits = wins.filter((w) => Math.max(w.w, w.h) >= 3 * Math.min(w.w, w.h))
      .sort((a, b) => b.w * b.h - a.w * a.h).slice(0, 2).sort((a, b) => a.x - b.x || a.y - b.y);
    if (slits.length < 2) return;
    pruning = true;
    saveProfile({ windows: slits }).then(() => { pruning = false; toast('Kept the two film slits of the 35mm holder; the other window is not used.'); });
  }
  let pruning = false;

  function render() {
    pruneWindows();
    const prof = holderProfile();
    const wins = prof.windows || [];
    const crop = wins.length ? windowsBox(wins) : prof.area;
    const e = state.export;
    const dpis = [75, 150, 300, 600].filter((d) => !state.caps?.resolutions || state.caps.resolutions.includes(d) || d === 75 || d === 150);
    root.innerHTML = `
      <section>
        <div class="title">Film</div>
        <div class="form">
          <label for="pv-holder">Holder</label>
          <select id="pv-holder">${state.config.holders.map((h) => `<option value="${h.id}">${h.name}</option>`).join('')}</select>
          <label for="pv-film">Film</label>
          <select id="pv-film">
            <option value="color_negative">Colour negative</option>
            <option value="bw_negative">B&amp;W negative</option>
            <option value="slide">Slide (positive)</option>
          </select>
        </div>
      </section>
      <section>
        <div class="title">Preview</div>
        <div class="form">
          <label for="pv-dpi">Resolution</label>
          <select id="pv-dpi">${dpis.map((d) => `<option value="${d}" ${d === +e.preview_dpi ? 'selected' : ''}>${d} dpi</option>`).join('')}</select>
        </div>
        <label class="row" title="Scan only the holder's film windows (quicker, and nothing else on screen)"><input type="checkbox" id="pv-use-area" ${state.useArea && crop ? 'checked' : ''} ${crop ? '' : 'disabled'}> ${wins.length ? `Only the film windows (${wins.length})` : crop ? `Only the useful area (${crop.w.toFixed(0)} × ${crop.h.toFixed(0)} mm)` : 'Only the film windows (set up the holder first)'}</label>
        <button class="primary big" id="pv-go">Preview</button>
        <div class="row hidden" id="pv-progress"><div class="bar" style="flex:1"><div></div></div><button class="small" id="pv-cancel">Cancel</button></div>
        <div class="mono" id="pv-msg"></div>
      </section>
      <section>
        <div class="title">View</div>
        <div class="row">
          <button id="pv-rotl" title="Rotate the preview left">⟲ 90°</button>
          <button id="pv-rotr" title="Rotate the preview right">⟳ 90°</button>
          <span class="muted">${prof.rotation === 270 ? 'horizontal (turned 270°)' : prof.rotation ? `turned ${prof.rotation}°` : 'as scanned'}</span>
        </div>
        <div class="muted">Only the view turns; new frames take the top of the screen as the top of the picture.</div>
      </section>
      <section>
        <div class="title">Holder setup <span class="muted">${esc(holder()?.name || '')}</span></div>
        <div class="muted">Once per holder: put the <b>empty</b> film holder in (no film), take the white cover out of the lid, close the lid, then press Set up. NegaScan finds the holder's film windows and calibrates the scanner across them.</div>
        <button id="pv-setup">Set up holder…</button>
        <div class="row hidden" id="pv-setup-progress"><div class="bar" style="flex:1"><div></div></div><button class="small" id="pv-setup-cancel">Cancel</button></div>
        <div class="mono" id="pv-setup-msg"></div>
        <div class="windows">${wins.length ? wins.map((w, i) => `
          <div class="wrow" data-i="${i}">
            <span class="wid">Window ${i + 1}</span>
            <label>X <input type="number" step="0.1" data-k="x" value="${w.x}"></label>
            <label>Y <input type="number" step="0.1" data-k="y" value="${w.y}"></label>
            <label>W <input type="number" step="0.1" min="5" data-k="w" value="${w.w}"></label>
            <label>H <input type="number" step="0.1" min="5" data-k="h" value="${w.h}"></label>
            <button class="small" data-act="del" title="Remove this window">×</button>
          </div>`).join('') : '<div class="muted">No film windows yet.</div>'}</div>
        <div class="row">
          <button class="small" id="pv-detect" title="Find the windows in the last preview (works best with the empty holder)">Detect from preview</button>
          <button class="small ${state.tool === 'area' ? 'on' : ''}" id="pv-draw" title="Drag a box on the preview to add a window">Draw</button>
          <button class="small" id="pv-clear" ${wins.length || prof.area ? '' : 'disabled'}>Clear</button>
        </div>
        <div class="title sub">Calibration</div>
        <div class="mono" id="pv-cal-status">${calText()}</div>
        <div class="muted">If the empty holder is too bright for the sensor, calibrate on the clear film between two frames instead: load a strip of negatives, press Preview, then:</div>
        <button id="pv-cal-film" ${wins.length ? '' : 'disabled'} title="Uses the clear film between two frames in each window">Calibrate from the film…</button>
        <div class="row hidden" id="pv-cal-progress"><div class="bar" style="flex:1"><div></div></div><button class="small" id="pv-cal-cancel">Cancel</button></div>
      </section>`;
    const $ = (s) => root.querySelector(s);
    $('#pv-holder').value = state.holderId;
    $('#pv-film').value = state.filmType;
    $('#pv-holder').addEventListener('change', (ev) => {
      state.holderId = ev.target.value;
      const h = holder();
      if (h.film_type === 'slide') state.filmType = 'slide';
      else if (state.filmType === 'slide') state.filmType = 'color_negative';
      view.setRotation(holderProfile().rotation ?? 270);
      emit('holder-profile'); emit('viewmode'); render();
    });
    $('#pv-film').addEventListener('change', (ev) => { state.filmType = ev.target.value; emit('viewmode'); });
    $('#pv-dpi').addEventListener('change', (ev) => { state.export.preview_dpi = +ev.target.value; render(); });
    $('#pv-use-area').addEventListener('change', (ev) => { state.useArea = ev.target.checked; });
    $('#pv-go').addEventListener('click', runPreview);
    $('#pv-cancel').addEventListener('click', () => { if (root.dataset.job) api.cancelJob(root.dataset.job); });
    $('#pv-setup').addEventListener('click', setupHolder);
    $('#pv-setup-cancel').addEventListener('click', () => { if (root.dataset.setupJob) api.cancelJob(root.dataset.setupJob); });
    $('#pv-detect').addEventListener('click', detect);
    $('#pv-cal-film').addEventListener('click', calibrateFromFilm);
    $('#pv-cal-cancel').addEventListener('click', () => { if (root.dataset.calJob) api.cancelJob(root.dataset.calJob); });
    $('#pv-draw').addEventListener('click', () => { state.tool = state.tool === 'area' ? 'select' : 'area'; emit('tool'); render(); if (state.tool === 'area') toast('Drag a box around one film window of the holder.'); });
    $('#pv-clear').addEventListener('click', () => saveProfile({ windows: [], area: null }));
    for (const row of root.querySelectorAll('.wrow')) {
      const i = +row.dataset.i;
      for (const inp of row.querySelectorAll('input[data-k]')) {
        inp.addEventListener('change', () => {
          const w = [...(holderProfile().windows || [])];
          const v = parseFloat(inp.value);
          if (!Number.isFinite(v)) return render();
          w[i] = { ...w[i], [inp.dataset.k]: Math.max(inp.dataset.k === 'w' || inp.dataset.k === 'h' ? 5 : 0, v) };
          saveProfile({ windows: w });
        });
      }
      row.querySelector('[data-act=del]').addEventListener('click', () => {
        const w = [...(holderProfile().windows || [])];
        w.splice(i, 1);
        saveProfile({ windows: w });
      });
    }
    $('#pv-rotl').addEventListener('click', () => rotate(-90));
    $('#pv-rotr').addEventListener('click', () => rotate(90));
  }

  function calText() {
    if (!state.device) return 'No scanner selected.';
    if (!calStatus.length) return 'Not calibrated.';
    return 'Calibrated at ' + calStatus.map((c) => `${c.dpi} dpi (${new Date(c.date * 1000).toLocaleDateString()})`).join(', ') + '.';
  }

  async function loadCal() {
    if (!state.device) return;
    try { calStatus = (await api.get(`/api/calibration?device=${encodeURIComponent(state.device)}`)).calibrated; }
    catch { calStatus = []; }
    const el = root.querySelector('#pv-cal-status');
    if (el) el.textContent = calText();
  }

  async function saveProfile(patch) {
    try {
      const p = await api.put(`/api/holders/${encodeURIComponent(state.holderId)}`, patch);
      state.holderProfiles[state.holderId] = p;
      emit('holder-profile');
      render();
    } catch (e) { toast(e.message, true); }
  }

  function rotate(delta) {
    const r = ((holderProfile().rotation ?? 270) + delta + 360) % 360;
    view.setRotation(r);
    saveProfile({ rotation: r });
  }

  async function detect() {
    if (!state.overview.available) return toast('Run a preview of the whole holder first (untick "Only the film windows").');
    try {
      const { windows } = await api.get(`/api/preview/detect-windows?holder_id=${encodeURIComponent(state.holderId)}`);
      if (!windows.length) return toast('No film windows found in this preview. Try Set up holder with the empty holder in.', true);
      await saveProfile({ windows });
      toast(`Found ${windows.length} film window${windows.length === 1 ? '' : 's'}. Adjust them below if needed.`);
    } catch (e) { toast(e.message, true); }
  }

  on('area-drawn', (r) => {
    state.tool = 'select'; emit('tool');
    saveProfile({ windows: [...(holderProfile().windows || []), r] });
  });

  async function runPreview() {
    if (!state.device) return toast('No scanner selected.', true);
    const btn = root.querySelector('#pv-go');
    const prog = root.querySelector('#pv-progress');
    const bar = prog.querySelector('.bar > div');
    const msg = root.querySelector('#pv-msg');
    btn.disabled = true;
    prog.classList.remove('hidden');
    bar.style.width = '0%';
    const prof = holderProfile();
    const area = state.useArea ? (windowsBox(prof.windows) || prof.area) : null;
    try {
      const job = await api.preview({ device: state.device, dpi: +state.export.preview_dpi, ...(area ? { area } : {}) });
      root.dataset.job = job.id;
      const fin = await watchJob(job.id, (j) => {
        bar.style.width = `${Math.round(j.progress * 100)}%`;
        msg.textContent = `${j.message || 'Scanning'} ${Math.round(j.progress * 100)}%`;
      });
      if (fin.status === 'error') toast(`Preview failed: ${fin.error}`, true);
      else if (fin.status === 'done') {
        noteCapture(fin.result?.notes?.bits);
        state.overview = await api.overview();
        emit('overview');
        msg.textContent = `Preview done${area ? (prof.windows?.length ? ' (film windows)' : ' (useful area)') : ''}.`;
        if (!prof.windows?.length) toast('Tip: set up the holder once (Holder setup) so previews show only its film windows.');
      } else msg.textContent = 'Cancelled.';
    } catch (e) {
      toast(e.message, true);
    } finally {
      btn.disabled = false;
      prog.classList.add('hidden');
    }
  }

  async function setupHolder() {
    if (!state.device) return toast('No scanner selected.', true);
    const used = usedDpis();
    const r = await dialog(`Set up the ${holder()?.name || 'holder'}`, [
      { name: 'find', label: 'Holder', checks: [['windows', 'Find the film windows', true]] },
      { name: 'dpis', label: 'Calibrate at', checks: used.map((d) => [String(d), `${d} dpi`, d !== 9600]) },
    ], 'Set up', 'Put the EMPTY film holder in (no film), take the white cover (document mat) out of the lid, and close the lid, exactly as for scanning film. NegaScan scans the whole film unit at low resolution to find the windows, then a narrow strip across them at each resolution (a minute or so each; longer at 9600 dpi).');
    if (!r) return;
    const prog = root.querySelector('#pv-setup-progress');
    const msg = root.querySelector('#pv-setup-msg');
    prog.classList.remove('hidden');
    try {
      const job = await api.post('/api/holder-setup', {
        device: state.device, holder_id: state.holderId, find_windows: r.find.includes('windows'), calibrate_dpis: r.dpis.map(Number),
      });
      root.dataset.setupJob = job.id;
      const fin = await watchJob(job.id, (j) => {
        prog.querySelector('.bar > div').style.width = `${Math.round(j.progress * 100)}%`;
        msg.textContent = j.message || '';
      });
      if (fin.status === 'error') {
        // The windows may have been found before calibration failed.
        state.holderProfiles = await api.get('/api/holders');
        emit('holder-profile');
        toast(fin.error, true);
        msg.textContent = '';
      }
      else if (fin.status === 'done') {
        state.holderProfiles = await api.get('/api/holders');
        emit('holder-profile');
        const n = fin.result?.windows?.length;
        toast(`Holder set up${n ? `: ${n} film window${n === 1 ? '' : 's'}` : ''}${fin.result?.calibrated?.length ? ', calibrated' : ''}. Put your film in the holder and press Preview.${calNote(fin.result?.calibrated)}`);
      } else msg.textContent = 'Cancelled.';
    } catch (e) { toast(e.message, true); }
    finally { prog.classList.add('hidden'); await loadCal(); render(); }
  }

  function usedDpis() {
    return [...new Set(presetOrder().map((k) => presets()[k].scan_dpi).concat([+state.export.scan_dpi]))]
      .filter((d) => d <= maxDpi()).sort((a, b) => a - b);
  }

  function calNote(cal) {
    const clipped = [...new Set((cal || []).flatMap((c) => c.clipped_channels || []))];
    return clipped.length ? ` The ${clipped.join(' and ')} channel${clipped.length > 1 ? 's were' : ' was'} too bright to measure and ${clipped.length > 1 ? 'are' : 'is'} left uncorrected; Calibrate from the film can measure ${clipped.length > 1 ? 'them' : 'it'}.` : '';
  }

  async function calibrateFromFilm() {
    if (!state.device) return toast('No scanner selected.', true);
    if (!state.overview.available) return toast('Load a strip of negatives in the holder and press Preview first.');
    if (state.filmType === 'slide') return toast('Slides have no clear film between frames: calibrate with a strip of negatives.', true);
    const r = await dialog('Calibrate from the film', [
      { name: 'dpis', label: 'Calibrate at', checks: usedDpis().map((d) => [String(d), `${d} dpi`, d !== 9600]) },
    ], 'Calibrate', 'NegaScan scans a narrow strip across each film window, where the preview shows a gap between two frames, and measures the sensor columns on that clear film. Leave the film where it was for the preview. Any negative works; colour or black and white.');
    if (!r || !r.dpis.length) return;
    const prog = root.querySelector('#pv-cal-progress');
    prog.classList.remove('hidden');
    try {
      const job = await api.post('/api/calibrate', { device: state.device, dpis: r.dpis.map(Number), from_film: true, holder_id: state.holderId, film_type: state.filmType });
      root.dataset.calJob = job.id;
      const fin = await watchJob(job.id, (j) => { prog.querySelector('.bar > div').style.width = `${Math.round(j.progress * 100)}%`; });
      if (fin.status === 'error') toast(fin.error, true);
      else if (fin.status === 'done') toast(`Calibrated on the film at ${fin.result.calibrated.map((c) => c.dpi).join(', ')} dpi.${calNote(fin.result.calibrated)}`);
    } catch (e) { toast(e.message, true); }
    finally { prog.classList.add('hidden'); await loadCal(); }
  }

  on('caps', () => { render(); loadCal(); });
  on('session-loaded', render);
  on('holder-profile', () => { if (state.page === 'preview') render(); });
  render();
  return { render, loadCal };
}

function esc(s) { return String(s ?? '').replace(/&/g, '&amp;').replace(/</g, '&lt;'); }
