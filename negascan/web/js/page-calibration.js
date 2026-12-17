// Calibration page (optional): once per holder, find its film windows and
// calibrate the sensor across them; once per film stock, measure a film
// profile (the film base and colour balance) from three areas picked on a scan.

import { state, emit, on, toast, holder, holderProfile, dialog, info, allFrames, checkpoint, filmProfileParams, twoRolls, slitFilm, canonDriver } from './state.js';
import { useProfileFor } from './film-slits.js';

// Slits whose film uses a profile (slit 0 only, with one roll in the holder).
function usedIn(name) {
  const n = twoRolls() ? state.slits.length : 1;
  return Array.from({ length: n }, (_, w) => w).filter((w) => slitFilm(w).filmProfile?.name === name);
}
import { api, watchJob } from './api.js';
import { scanPreview, usedDpis, calNote } from './page-preview.js';

const PICKS = {
  film: ['Film', 'Pictures on the film: drag a box over one or more frames (a large area with varied subjects is best).', '#e0893a'],
  bare: ['No film', 'Bare glass with no film over it: an empty part of a slit, or the glass beside the holder.', '#4fa3ff'],
  gap: ['Gap', 'The clear film between two frames (not the bare glass).', '#57b67a'],
};
export const PICK_COLORS = Object.fromEntries(Object.entries(PICKS).map(([k, v]) => [k, v[2]]));

export function initCalibrationPage() {
  const root = document.getElementById('side-calibration');
  let calStatus = [];
  let profiles = [];
  let measured = null;
  let pruning = false;

  // The 35mm holder has two film slits: an older setup may have saved a
  // third opening (its calibration slots, or the bare glass beside the
  // holder). Keep the pair of long openings that match each other best
  // (the server's rule).
  function pruneWindows() {
    const wins = holderProfile().windows || [];
    if (state.holderId !== '35mm' || wins.length <= 2 || pruning) return;
    const long = wins.filter((w) => Math.max(w.w, w.h) >= 3 * Math.min(w.w, w.h));
    const mismatch = (a, b) => Math.abs(a.w - b.w) / Math.max(a.w, b.w) + Math.abs(a.h - b.h) / Math.max(a.h, b.h);
    let best = null;
    for (let i = 0; i < long.length; i++) {
      for (let j = i + 1; j < long.length; j++) {
        const key = [Math.round(mismatch(long[i], long[j]) * 10), -(long[i].w * long[i].h + long[j].w * long[j].h)];
        if (!best || key[0] < best.key[0] || (key[0] === best.key[0] && key[1] < best.key[1])) best = { key, pair: [long[i], long[j]] };
      }
    }
    const slits = best ? best.pair.sort((a, b) => a.x - b.x || a.y - b.y) : [];
    if (slits.length < 2) return;
    pruning = true;
    saveProfile({ windows: slits }).then(() => { pruning = false; toast('Kept the two film slits of the 35mm holder; the other window is not used.'); });
  }

  function render() {
    pruneWindows();
    const prof = holderProfile();
    const wins = prof.windows || [];
    const picks = state.picks || {};
    const ready = ['film', 'bare', 'gap'].every((k) => picks[k]);
    root.innerHTML = `
      <div class="optional-banner">Optional ${info('Nothing here is needed to scan: the first preview finds the holder\'s film windows by itself, and Canon\'s driver calibrates the scanner before every scan. Here you can correct the windows by hand and measure a film profile once per film stock for steadier colours.')}</div>
      <section>
        <div class="title">Holder setup <span class="muted">${esc(holder()?.name || '')}</span></div>
        <div class="muted">Once per holder, with the holder empty ${info('Put the EMPTY film holder in (no film), take the white cover (document mat) out of the lid and close the lid. NegaScan finds the holder\'s film windows and calibrates the sensor across them.')}</div>
        <button id="cb-setup">Set up holder…</button>
        <div class="row hidden" id="cb-setup-progress"><div class="bar" style="flex:1"><div></div></div><button class="small" id="cb-setup-cancel">Cancel</button></div>
        <div class="mono" id="cb-setup-msg"></div>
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
          <button class="small" id="cb-detect" title="Find the windows in the last scan (works best with the empty holder)">Detect from scan</button>
          <button class="small ${state.tool === 'area' ? 'on' : ''}" id="cb-draw" title="Drag a box on the scan to add a window">Draw</button>
          <button class="small" id="cb-clear" ${wins.length || prof.area ? '' : 'disabled'}>Clear</button>
        </div>
      </section>
      <section>
        <div class="title">Sensor calibration</div>
        ${canonDriver() ? '<div class="muted">Not needed with Canon\'s driver: it calibrates the scanner before every scan.</div>' : ''}
        <div class="mono" id="cb-cal-status">${calText()}</div>
        <div class="row"><button id="cb-cal-film" ${wins.length ? '' : 'disabled'}>Calibrate from the film…</button>
          ${info('If the empty holder is too bright for the sensor, calibrate on the clear film between two frames instead: load a strip of negatives, scan, then press this.')}</div>
        <div class="row hidden" id="cb-cal-progress"><div class="bar" style="flex:1"><div></div></div><button class="small" id="cb-cal-cancel">Cancel</button></div>
      </section>
      <section>
        <div class="title">Film profile ${info('Once per film stock (brand and ISO): NegaScan measures the bare lamp, the clear film between two frames (the orange mask) and how far each colour spreads in the pictures. Frames that use the profile all get the same film base and colour balance, so colours invert the same way on every roll.')}</div>
        <div class="steps-list">
          <div class="row"><span class="stepno">1</span><button id="cb-scan">Scan the film unit</button>
            ${info('A 300 dpi scan of the whole film unit, so bare glass beside the holder can be picked too. Load the film as for scanning.')}</div>
          <div class="row hidden" id="cb-scan-progress"><div class="bar" style="flex:1"><div></div></div><button class="small" id="cb-scan-cancel">Cancel</button></div>
          <div class="row wrap"><span class="stepno">2</span>${Object.entries(PICKS).map(([k, [label, tip, color]]) => `
            <button class="pickbtn ${state.tool === 'pick' && state.pickKind === k ? 'on' : ''}" data-pick="${k}" title="${esc(tip)}" style="--pick:${color}">
              <span class="swatch"></span>${label}${picks[k] ? ' ✓' : ''}</button>`).join('')}</div>
          <div class="muted">${state.tool === 'pick' ? `Drag a box over: <b>${esc(PICKS[state.pickKind][1])}</b>` : 'Pick each area, then drag a box on the scan.'}</div>
          <div class="row"><span class="stepno">3</span>
            <input id="cb-name" type="text" placeholder="Name, e.g. Portra 400" value="${esc(root.dataset.name || '')}" spellcheck="false" style="flex:1">
          </div>
          <div class="row" style="padding-left:24px">
            <select id="cb-ftype"><option value="color_negative">Colour negative</option><option value="bw_negative">B&amp;W negative</option></select>
            <button class="primary" id="cb-measure" ${ready && state.overview.available ? '' : 'disabled'}>Measure &amp; save</button>
          </div>
        </div>
        ${measured ? measuredHtml(measured) : ''}
        <div class="title sub">Saved profiles</div>
        <div class="profiles">${profiles.length ? profiles.map((p) => `
          <div class="prow ${usedIn(p.name).length ? 'used' : ''}" data-name="${esc(p.name)}">
            <span class="swatch" style="background:${rgbCss(p.data?.base_rel)}" title="Film base (relative to the lamp)"></span>
            <span class="pname">${esc(p.name)}</span>
            <span class="muted">${p.data?.film_type === 'bw_negative' ? 'B&W' : 'colour'}</span>
            ${twoRolls()
              ? state.slits.map((_, w) => `<button class="small ${usedIn(p.name).includes(w) ? 'on' : ''}" data-use="${w}" title="New frames in slit ${w + 1} use this profile">${usedIn(p.name).includes(w) ? `Slit ${w + 1} ✓` : `Slit ${w + 1}`}</button>`).join('')
              : `<button class="small" data-use="0" title="New frames of this roll use this profile">${usedIn(p.name).length ? 'In use' : 'Use for this roll'}</button>`}
            <button class="small danger" data-act="del" title="Delete this profile">×</button>
          </div>`).join('') : '<div class="muted">No film profiles yet.</div>'}</div>
      </section>`;
    const $ = (s) => root.querySelector(s);
    $('#cb-ftype').value = root.dataset.ftype || (state.filmType === 'bw_negative' ? 'bw_negative' : 'color_negative');
    $('#cb-setup').addEventListener('click', setupHolder);
    $('#cb-setup-cancel').addEventListener('click', () => { if (root.dataset.setupJob) api.cancelJob(root.dataset.setupJob); });
    $('#cb-detect').addEventListener('click', detect);
    $('#cb-draw').addEventListener('click', () => { setPick(null); state.tool = state.tool === 'area' ? 'select' : 'area'; emit('tool'); render(); if (state.tool === 'area') toast('Drag a box around one film window of the holder.'); });
    $('#cb-clear').addEventListener('click', () => saveProfile({ windows: [], area: null }));
    $('#cb-cal-film').addEventListener('click', calibrateFromFilm);
    $('#cb-cal-cancel').addEventListener('click', () => { if (root.dataset.calJob) api.cancelJob(root.dataset.calJob); });
    $('#cb-scan').addEventListener('click', scan);
    $('#cb-scan-cancel').addEventListener('click', () => { if (root.dataset.scanJob) api.cancelJob(root.dataset.scanJob); });
    for (const b of root.querySelectorAll('[data-pick]')) b.addEventListener('click', () => setPick(state.pickKind === b.dataset.pick && state.tool === 'pick' ? null : b.dataset.pick));
    $('#cb-name').addEventListener('input', (e) => { root.dataset.name = e.target.value; });
    $('#cb-ftype').addEventListener('change', (e) => { root.dataset.ftype = e.target.value; });
    $('#cb-measure').addEventListener('click', measure);
    for (const row of root.querySelectorAll('.prow')) {
      const name = row.dataset.name;
      for (const b of row.querySelectorAll('[data-use]')) b.addEventListener('click', async () => { await useProfileFor(+b.dataset.use, name); render(); });
      row.querySelector('[data-act=del]').addEventListener('click', () => deleteProfile(name));
    }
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
  }

  function measuredHtml(m) {
    const ch = (v) => (v || []).map((x) => x.toFixed(3)).join(' / ');
    return `<div class="measured">
      <div class="row"><span class="swatch" style="background:${rgbCss(m.lamp)}"></span> Lamp <span class="mono">${ch(m.lamp)}</span></div>
      <div class="row"><span class="swatch" style="background:${rgbCss(m.base)}"></span> Film base <span class="mono">${ch(m.base_rel)}</span> ${info('The clear film\'s transmission in red / green / blue, relative to the bare lamp. Density: ' + ch(m.base_density) + '.')}</div>
      ${m.channel_balance ? `<div class="row">Colour balance <span class="mono">${ch(m.channel_balance)}</span> ${info('How far red, green and blue densities spread in the pictures, relative to green. Frames using the profile keep this balance instead of guessing it from each picture.')}</div>` : ''}
    </div>`;
  }

  function setPick(kind) {
    if (kind) { state.tool = 'pick'; state.pickKind = kind; } else if (state.tool === 'pick') { state.tool = 'select'; state.pickKind = null; }
    emit('tool');
    render();
  }

  on('sample-picked', ({ kind, rect }) => {
    state.picks = { ...(state.picks || {}), [kind]: rect };
    // Move on to the next area still to pick.
    const next = ['film', 'bare', 'gap'].find((k) => !state.picks[k]);
    setPick(next || null);
  });

  function calText() {
    if (!state.device) return 'No scanner selected.';
    if (!calStatus.length) return 'Not calibrated.';
    return 'Calibrated at ' + calStatus.map((c) => `${c.dpi} dpi (${new Date(c.date * 1000).toLocaleDateString()})`).join(', ') + '.';
  }

  async function loadCal() {
    if (!state.device) return;
    try { calStatus = (await api.get(`/api/calibration?device=${encodeURIComponent(state.device)}`)).calibrated; } catch { calStatus = []; }
    const el = root.querySelector('#cb-cal-status');
    if (el) el.textContent = calText();
    emit('calibration-status', calStatus);
  }

  async function loadProfiles() {
    try {
      const list = (await api.list('films')).items;
      profiles = await Promise.all(list.map(async (p) => ({ name: p.name, data: await api.load('films', p.name).catch(() => null) })));
    } catch { profiles = []; }
    state.filmProfiles = profiles;
    emit('film-profiles');
    if (state.page === 'calibration') render();
  }

  async function saveProfile(patch) {
    try {
      const p = await api.put(`/api/holders/${encodeURIComponent(state.holderId)}`, patch);
      state.holderProfiles[state.holderId] = p;
      emit('holder-profile');
      render();
    } catch (e) { toast(e.message, true); }
  }

  async function detect() {
    if (!state.overview.available) return toast('Scan the film unit first (Film profile, step 1), with the empty holder in.');
    try {
      const { windows } = await api.get(`/api/preview/detect-windows?holder_id=${encodeURIComponent(state.holderId)}`);
      if (!windows.length) return toast('No film windows found in this scan. Try Set up holder with the empty holder in.', true);
      await saveProfile({ windows });
      toast(`Found ${windows.length} film window${windows.length === 1 ? '' : 's'}. Adjust them if needed.`);
    } catch (e) { toast(e.message, true); }
  }

  on('area-drawn', (r) => {
    if (state.page !== 'calibration') return;
    state.tool = 'select'; emit('tool');
    saveProfile({ windows: [...(holderProfile().windows || []), r] });
  });

  async function scan() {
    if (!state.device) return toast('No scanner selected.', true);
    const prog = root.querySelector('#cb-scan-progress');
    prog.classList.remove('hidden');
    try {
      const fin = await scanPreview({ dpi: 300, bar: prog.querySelector('.bar > div'), onJob: (id) => { root.dataset.scanJob = id; } });
      if (fin.status === 'error') toast(`Scan failed: ${fin.error}`, true);
      else if (fin.status === 'done') { state.picks = {}; setPick('film'); }
    } catch (e) { toast(e.message, true); } finally { prog.classList.add('hidden'); }
  }

  async function measure() {
    const name = (root.dataset.name || '').trim();
    if (!name) return toast('Give the profile a name first, e.g. the film\'s brand and ISO.');
    const ftype = root.querySelector('#cb-ftype').value;
    try {
      measured = await api.post('/api/film-profile/measure', { ...state.picks, film_type: ftype });
      await api.save('films', name, { ...measured, name, measured_at: Date.now() / 1000 });
      toast(`Saved the film profile “${name}”.`);
      await loadProfiles();
      render();
    } catch (e) { toast(e.message, true); }
  }

  async function deleteProfile(name) {
    if (!confirm(`Delete the film profile “${name}”? This can't be undone.`)) return;
    try {
      await api.del('films', name);
      if (state.filmProfile?.name === name) state.filmProfile = null;
      for (const sl of state.slits || []) if (sl.filmProfile?.name === name) sl.filmProfile = null;
      await loadProfiles();
      render();
    } catch (e) { toast(e.message, true); }
  }

  async function setupHolder() {
    if (!state.device) return toast('No scanner selected.', true);
    const used = usedDpis();
    const r = await dialog(`Set up the ${holder()?.name || 'holder'}`, [
      { name: 'find', label: 'Holder', checks: [['windows', 'Find the film windows', true]] },
      { name: 'dpis', label: 'Calibrate at', checks: used.map((d) => [String(d), `${d} dpi`, d !== 9600]) },
    ], 'Set up', 'Put the EMPTY film holder in (no film), take the white cover (document mat) out of the lid, and close the lid. A minute or so per resolution; longer at 9600 dpi.');
    if (!r) return;
    const prog = root.querySelector('#cb-setup-progress');
    const msg = root.querySelector('#cb-setup-msg');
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
      state.holderProfiles = await api.get('/api/holders');
      emit('holder-profile');
      if (fin.status === 'error') { toast(fin.error, true); msg.textContent = ''; }
      else if (fin.status === 'done') {
        const n = fin.result?.windows?.length;
        toast(`Holder set up${n ? `: ${n} film window${n === 1 ? '' : 's'}` : ''}${fin.result?.calibrated?.length ? ', calibrated' : ''}. Put your film in the holder and press Preview.${calNote(fin.result?.calibrated)}`);
      } else msg.textContent = 'Cancelled.';
    } catch (e) { toast(e.message, true); }
    finally { prog.classList.add('hidden'); await loadCal(); render(); }
  }

  async function calibrateFromFilm() {
    if (!state.device) return toast('No scanner selected.', true);
    if (!state.overview.available) return toast('Load a strip of negatives in the holder and scan first.');
    if (state.filmType === 'slide') return toast('Slides have no clear film between frames: calibrate with a strip of negatives.', true);
    const r = await dialog('Calibrate from the film', [
      { name: 'dpis', label: 'Calibrate at', checks: usedDpis().map((d) => [String(d), `${d} dpi`, d !== 9600]) },
    ], 'Calibrate', 'NegaScan scans a narrow strip across each film window where the scan shows a gap between two frames, and measures the sensor columns on that clear film. Leave the film where it is.');
    if (!r || !r.dpis.length) return;
    const prog = root.querySelector('#cb-cal-progress');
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

  on('caps', () => { loadCal(); if (state.page === 'calibration') render(); });
  on('page', (p) => { if (p === 'calibration') render(); else if (state.tool === 'pick') setPick(null); });
  on('holder-profile', () => { if (state.page === 'calibration') render(); });
  on('overview', () => { if (state.page === 'calibration') render(); });
  loadProfiles();
  render();
  return { render, loadCal, loadProfiles };
}

function rgbCss(v) {
  if (!v) return 'transparent';
  const m = Math.max(...v, 1e-6);
  const c = v.map((x) => Math.round(255 * Math.min(1, x / m)));
  return `rgb(${c.join(',')})`;
}

function esc(s) { return String(s ?? '').replace(/&/g, '&amp;').replace(/"/g, '&quot;').replace(/</g, '&lt;'); }
