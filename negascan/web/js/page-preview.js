// Preview page: holder, film, preview resolution, the view orientation and a
// map of the scanner showing which slit is on screen and which way it runs.
// Holder setup and calibration live on the (optional) Calibration page.

import { slitsHtml, bindSlits } from './film-slits.js';
import { state, emit, on, toast, holderProfile, maxDpi, info } from './state.js';
import { api, watchJob } from './api.js';
import { presets, presetOrder, noteCapture } from './quality.js';
import { mountScannerMap } from './scanner-map.js';
import { newFilm, autoFindFrames } from './page-select.js';

export function windowsBox(windows, pad = 2) {
  if (!windows?.length) return null;
  const x0 = Math.min(...windows.map((w) => w.x)) - pad;
  const y0 = Math.min(...windows.map((w) => w.y)) - pad;
  const x1 = Math.max(...windows.map((w) => w.x + w.w)) + pad;
  const y1 = Math.max(...windows.map((w) => w.y + w.h)) + pad;
  return { x: Math.max(0, x0), y: Math.max(0, y0), w: x1 - Math.max(0, x0), h: y1 - Math.max(0, y0) };
}

// Resolutions the quality presets and the export settings scan at (for calibration).
export function usedDpis() {
  return [...new Set(presetOrder().map((k) => presets()[k].scan_dpi).concat([+state.export.scan_dpi]))]
    .filter((d) => d <= maxDpi()).sort((a, b) => a - b);
}

export function calNote(cal) {
  const clipped = [...new Set((cal || []).flatMap((c) => c.clipped_channels || []))];
  return clipped.length ? ` The ${clipped.join(' and ')} channel${clipped.length > 1 ? 's were' : ' was'} too bright to measure and ${clipped.length > 1 ? 'are' : 'is'} left uncorrected; Calibrate from the film can measure ${clipped.length > 1 ? 'them' : 'it'}.` : '';
}

// Scan a preview (the whole film unit, or ``area``) and load it as the overview.
// Returns the finished job. ``ui``: { bar, msg } elements to show progress in, and
// a ``jobId`` callback for cancelling.
export async function scanPreview({ dpi, area = null, bar = null, msg = null, onJob = null }) {
  const job = await api.preview({ device: state.device, dpi, holder_id: state.holderId, ...(area ? { area } : {}) });
  onJob?.(job.id);
  const fin = await watchJob(job.id, (j) => {
    if (bar) bar.style.width = `${Math.round(j.progress * 100)}%`;
    if (msg) msg.textContent = `${j.message || 'Scanning'} ${Math.round(j.progress * 100)}%`;
  });
  if (fin.status === 'done') {
    noteCapture(fin.result?.notes?.bits);
    state.overview = await api.overview();
    emit('overview');
  }
  return fin;
}

export function initPreviewPage(view) {
  const root = document.getElementById('side-preview');
  let map = null;

  function render() {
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
        </div>
        <div id="pv-slits">${slitsHtml('film')}</div>
        ${wins.length ? '' : `<div class="muted">The first preview finds the holder's film windows by itself ${info('NegaScan looks for the holder\'s slits on a preview of the whole film area, then previews only them. You can also set them up by hand on the Calibration page.')}</div>`}
      </section>
      <section>
        <div class="title">Preview</div>
        <div class="form">
          <label for="pv-dpi">Resolution</label>
          <select id="pv-dpi">${dpis.map((d) => `<option value="${d}" ${d === +e.preview_dpi ? 'selected' : ''}>${d} dpi</option>`).join('')}</select>
        </div>
        <label class="row" title="Scan only the holder's film windows (quicker, and nothing else on screen). Untick to preview the whole film area, which also finds the windows again."><input type="checkbox" id="pv-use-area" ${state.useArea && crop ? 'checked' : ''} ${crop ? '' : 'disabled'}> ${wins.length ? `Only the film windows (${wins.length})` : crop ? `Only the useful area (${crop.w.toFixed(0)} × ${crop.h.toFixed(0)} mm)` : 'Only the film windows (found on the first preview)'}</label>
        <button class="primary big" id="pv-go">Preview</button>
        <div class="row hidden" id="pv-progress"><div class="bar" style="flex:1"><div></div></div><button class="small" id="pv-cancel">Cancel</button></div>
        <div class="mono" id="pv-msg"></div>
      </section>
      <section>
        <div class="title">View</div>
        <div class="row">
          <button id="pv-rotl" title="Rotate the preview left">⟲ 90°</button>
          <button id="pv-rotr" title="Rotate the preview right">⟳ 90°</button>
          <span class="muted">${prof.rotation === 270 ? 'horizontal (turned 270°)' : prof.rotation ? `turned ${prof.rotation}°` : 'as scanned'} ${info('Only the view turns; new frames take the top of the screen as the top of the picture.')}</span>
        </div>
      </section>
      <section>
        <div class="title">Where is what ${info('The scanner seen from above, with your laptop in front of you. The slit on screen is highlighted; its arrow runs from the end shown first on screen (Start) to the other end (End). Move the scanner to where it really stands; if the slits are the wrong way round, use Align.')}</div>
        <div id="pv-map"></div>
      </section>`;
    const $ = (s) => root.querySelector(s);
    $('#pv-holder').value = state.holderId;
    $('#pv-holder').addEventListener('change', (ev) => {
      state.holderId = ev.target.value;
      const h = state.config.holders.find((x) => x.id === state.holderId);
      if (h?.film_type === 'slide') state.filmType = 'slide';
      else if (state.filmType === 'slide') state.filmType = 'color_negative';
      view.setRotation(holderProfile().rotation ?? 270);
      emit('holder-profile'); emit('viewmode'); render();
    });
    bindSlits($('#pv-slits'), () => refreshSlits());
    $('#pv-dpi').addEventListener('change', (ev) => { state.export.preview_dpi = +ev.target.value; render(); });
    $('#pv-use-area').addEventListener('change', (ev) => { state.useArea = ev.target.checked; });
    $('#pv-go').addEventListener('click', runPreview);
    $('#pv-cancel').addEventListener('click', () => { if (root.dataset.job) api.cancelJob(root.dataset.job); });
    $('#pv-to-cal')?.addEventListener('click', () => emit('goto', 'calibration'));
    $('#pv-rotl').addEventListener('click', () => rotate(-90));
    $('#pv-rotr').addEventListener('click', () => rotate(90));
    map = mountScannerMap($('#pv-map'), view);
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
      const fin = await scanPreview({ dpi: +state.export.preview_dpi, area, bar, msg, onJob: (id) => { root.dataset.job = id; } });
      if (fin.status === 'error') toast(`Preview failed: ${fin.error}`, true);
      else if (fin.status === 'done') {
        msg.textContent = `Preview done${area ? (prof.windows?.length ? ' (film windows)' : ' (useful area)') : ''}.`;
        if (fin.result?.windows) {
          // The holder's slits were found on this preview (no setting up needed).
          state.holderProfiles = await api.get('/api/holders');
          emit('holder-profile');
        }
        // Frames are marked and the film looks different: new strips of the roll? (numbering carries on)
        const changed = fin.result?.film_changed;
        if (state.series.some((s) => s.frames.length) && changed?.some(Boolean)) await newFilm({ changed, afterPreview: true });
        else {
          const n = await autoFindFrames().catch(() => 0);
          if (n) toast(`Found ${n} frame${n === 1 ? '' : 's'}. Check them on the Select page, or go straight to Export.`);
          else if (!holderProfile().windows?.length) toast('No film windows found: mark the frames by hand on the Select page, or set up the holder on the Calibration page.');
        }
      } else msg.textContent = 'Cancelled.';
    } catch (e) {
      toast(e.message, true);
    } finally {
      btn.disabled = false;
      prog.classList.add('hidden');
    }
  }

  on('caps', render);
  on('session-loaded', render);
  on('holder-profile', () => { if (state.page === 'preview') render(); });
  // The film panel only (a full render would drop a running preview's progress bar).
  const refreshSlits = () => {
    const el = root.querySelector('#pv-slits');
    if (!el) return;
    el.innerHTML = slitsHtml('film');
    bindSlits(el, refreshSlits);
  };
  on('film-profiles', refreshSlits);
  on('film-slits', refreshSlits);
  for (const evt of ['page', 'geometry', 'prefs-map', 'film-slits']) on(evt, () => map?.draw());
  render();
  return { render };
}
