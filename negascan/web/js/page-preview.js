// Preview page: holder, film, quality, preview resolution, the holder's
// useful area, view orientation and scanner calibration.

import { state, emit, on, toast, holder, holderProfile, dialog, filmArea, maxDpi } from './state.js';
import { api, watchJob } from './api.js';
import { presets, presetOrder, presetLabel, applyPreset, matchPreset, presetButtons, scannerLine, noteCapture } from './quality.js';

export function initPreviewPage(view) {
  const root = document.getElementById('side-preview');
  let calStatus = [];
  let calJob = null;

  function render() {
    const prof = holderProfile();
    const a = prof.area;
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
        <div class="title">Quality <span class="muted">${presetLabel(e.preset)}</span></div>
        ${presetButtons('pv-preset', e.preset)}
        <div class="muted">${e.preset === 'custom' ? 'Custom settings (see the Export page).' : presets()[e.preset]?.summary || ''}</div>
        <div class="muted scanner-line" id="pv-scanner">${scannerLine()}</div>
      </section>
      <section>
        <div class="title">Preview</div>
        <div class="form">
          <label for="pv-dpi">Resolution</label>
          <select id="pv-dpi">${dpis.map((d) => `<option value="${d}" ${d === +e.preview_dpi ? 'selected' : ''}>${d} dpi</option>`).join('')}</select>
        </div>
        <label class="row" title="Scan only the part of the holder where film can be"><input type="checkbox" id="pv-use-area" ${state.useArea && a ? 'checked' : ''} ${a ? '' : 'disabled'}> Only the useful area${a ? ` (${a.w.toFixed(0)} × ${a.h.toFixed(0)} mm)` : ''}</label>
        <button class="primary big" id="pv-go">Preview</button>
        <div class="row hidden" id="pv-progress"><div class="bar" style="flex:1"><div></div></div><button class="small" id="pv-cancel">Cancel</button></div>
        <div class="mono" id="pv-msg"></div>
      </section>
      <section>
        <div class="title">Useful area of this holder</div>
        <div class="muted">The part of the holder where film can be. It is remembered for the ${esc(holder()?.name || 'holder')}, so the next previews are cropped and quicker.</div>
        <div class="row">
          <button id="pv-suggest" title="Find the film in the last full preview">Suggest</button>
          <button id="pv-draw" class="${state.tool === 'area' ? 'on' : ''}" title="Drag a box on the preview">Draw</button>
          <button id="pv-clear" ${a ? '' : 'disabled'}>Forget</button>
        </div>
      </section>
      <section>
        <div class="title">View</div>
        <div class="row">
          <button id="pv-rotl" title="Rotate the preview left">⟲ 90°</button>
          <button id="pv-rotr" title="Rotate the preview right">⟳ 90°</button>
          <span class="muted">${prof.rotation ? `turned ${prof.rotation}°` : 'as scanned'}</span>
        </div>
        <div class="muted">Turn the preview so the strips run across the screen. Only the view turns; the pictures' own orientation is set per frame.</div>
      </section>
      <section>
        <div class="title">Calibration</div>
        <div class="muted">The Mac/Linux driver does not correct differences between the scanner's sensor columns, which can leave fine vertical streaks. Calibrating measures them once so NegaScan can remove them.</div>
        <div class="mono" id="pv-cal-status">${calText()}</div>
        <button id="pv-cal">Calibrate…</button>
        <div class="row hidden" id="pv-cal-progress"><div class="bar" style="flex:1"><div></div></div></div>
      </section>`;
    const $ = (s) => root.querySelector(s);
    $('#pv-holder').value = state.holderId;
    $('#pv-film').value = state.filmType;
    $('#pv-holder').addEventListener('change', (ev) => {
      state.holderId = ev.target.value;
      const h = holder();
      if (h.film_type === 'slide') state.filmType = 'slide';
      else if (state.filmType === 'slide') state.filmType = 'color_negative';
      view.setRotation(holderProfile().rotation || 0);
      emit('holder-profile'); emit('viewmode'); render();
    });
    $('#pv-film').addEventListener('change', (ev) => { state.filmType = ev.target.value; emit('viewmode'); });
    for (const b of root.querySelectorAll('#pv-preset [data-p]')) {
      b.addEventListener('click', () => { applyPreset(b.dataset.p); emit('quality'); render(); });
    }
    $('#pv-dpi').addEventListener('change', (ev) => { state.export.preview_dpi = +ev.target.value; matchPreset(); emit('quality'); render(); });
    $('#pv-use-area').addEventListener('change', (ev) => { state.useArea = ev.target.checked; });
    $('#pv-go').addEventListener('click', runPreview);
    $('#pv-cancel').addEventListener('click', () => { if (root.dataset.job) api.cancelJob(root.dataset.job); });
    $('#pv-suggest').addEventListener('click', suggest);
    $('#pv-draw').addEventListener('click', () => { state.tool = state.tool === 'area' ? 'select' : 'area'; emit('tool'); render(); toast('Drag a box around the part of the holder where film can be.'); });
    $('#pv-clear').addEventListener('click', () => saveProfile({ area: null }));
    $('#pv-rotl').addEventListener('click', () => rotate(-90));
    $('#pv-rotr').addEventListener('click', () => rotate(90));
    $('#pv-cal').addEventListener('click', calibrate);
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
      const p = await api.put(`/api/holders/${encodeURIComponent(state.holderId)}`, { ...holderProfile(), ...patch });
      state.holderProfiles[state.holderId] = p;
      emit('holder-profile');
      render();
    } catch (e) { toast(e.message, true); }
  }

  function rotate(delta) {
    const r = ((holderProfile().rotation || 0) + delta + 360) % 360;
    view.setRotation(r);
    saveProfile({ rotation: r });
  }

  async function suggest() {
    if (!state.overview.available) return toast('Run a preview of the whole holder first.');
    try {
      const area = await api.get('/api/preview/suggest-area');
      await saveProfile({ area });
      toast(`Useful area set to ${area.w.toFixed(0)} × ${area.h.toFixed(0)} mm. Adjust it with Draw if needed.`);
    } catch (e) { toast(e.message, true); }
  }

  on('area-drawn', (r) => { state.tool = 'select'; emit('tool'); saveProfile({ area: r }); });

  async function runPreview() {
    if (!state.device) return toast('No scanner selected.', true);
    const btn = root.querySelector('#pv-go');
    const prog = root.querySelector('#pv-progress');
    const bar = prog.querySelector('.bar > div');
    const msg = root.querySelector('#pv-msg');
    btn.disabled = true;
    prog.classList.remove('hidden');
    bar.style.width = '0%';
    const area = state.useArea ? holderProfile().area : null;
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
        msg.textContent = `Preview done${area ? ' (useful area)' : ''}.`;
        if (!holderProfile().area) toast('Tip: press Suggest to remember the useful area of this holder.');
      } else msg.textContent = 'Cancelled.';
    } catch (e) {
      toast(e.message, true);
    } finally {
      btn.disabled = false;
      prog.classList.add('hidden');
    }
  }

  async function calibrate() {
    if (!state.device) return toast('No scanner selected.', true);
    const used = [...new Set(presetOrder().map((k) => presets()[k].scan_dpi).concat([+state.export.scan_dpi]))].filter((d) => d <= maxDpi()).sort((a, b) => a - b);
    const r = await dialog('Calibrate the film unit', [
      { name: 'dpis', label: 'Resolutions to calibrate', checks: used.map((d) => [String(d), `${d} dpi`, true]) },
    ], 'Calibrate', 'Take the film holder out of the scanner, make sure nothing lies on the glass, and close the lid. NegaScan scans a narrow strip of the bare, lit film unit at each resolution (about a minute each at 4800 dpi, several at 9600).');
    if (!r || !r.dpis.length) return;
    const a = holderProfile().area || filmArea();
    const prog = root.querySelector('#pv-cal-progress');
    prog.classList.remove('hidden');
    try {
      const job = await api.post('/api/calibrate', { device: state.device, dpis: r.dpis.map(Number), x: a.x, w: a.w, y: a.y + 10, h: 8 });
      calJob = job.id;
      const fin = await watchJob(job.id, (j) => { prog.querySelector('.bar > div').style.width = `${Math.round(j.progress * 100)}%`; });
      if (fin.status === 'error') toast(fin.error, true);
      else if (fin.status === 'done') toast('Calibrated. Put the film holder back; scans are corrected from now on.');
    } catch (e) { toast(e.message, true); }
    finally { calJob = null; prog.classList.add('hidden'); loadCal(); }
  }

  on('caps', () => { render(); loadCal(); });
  on('capture', () => { const el = root.querySelector('#pv-scanner'); if (el) el.innerHTML = scannerLine(); });
  on('quality', render);
  on('session-loaded', render);
  render();
  return { render, loadCal };
}

function esc(s) { return String(s ?? '').replace(/&/g, '&amp;').replace(/</g, '&lt;'); }
