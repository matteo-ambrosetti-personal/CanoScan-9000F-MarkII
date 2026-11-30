import { state, emit, on, toast, dialog, checkpoint, defaultParams, holderProfile } from './state.js';
import { api, desktop } from './api.js';
import { CanvasView } from './canvas-view.js';
import { migrateStrip, newSeries, normalizeFrame, setViewRotation } from './planner.js';
import { initFilmstrip } from './filmstrip.js';
import { initSteps } from './steps.js';
import { initPreviewPage } from './page-preview.js';
import { initSelectPage } from './page-select.js';
import { initAdjustPage } from './page-adjust.js';
import { initExportPage } from './page-export.js';
import { applyPreset, fitToScanner } from './quality.js';
import './thumbs.js';

const $ = (id) => document.getElementById(id);

async function loadDevices() {
  const sel = $('device');
  sel.innerHTML = '<option>Looking for scanners…</option>';
  try {
    const res = await api.devices();
    state.devices = res.devices;
    sel.innerHTML = '';
    for (const d of res.devices) {
      const o = document.createElement('option');
      o.value = d.id;
      o.textContent = `${d.vendor} ${d.model}`.trim() || d.id;
      sel.appendChild(o);
    }
    if (!res.devices.length) sel.innerHTML = '<option value="">No scanner found</option>';
    const real = res.devices.find((d) => d.backend !== 'mock');
    const keep = res.devices.find((d) => d.id === state.device);
    state.device = (keep || real || res.devices[0])?.id || null;
    sel.value = state.device || '';
    if (!real && res.errors?.length) toast(`Real scanner unavailable: ${res.errors.join('; ')}`, true);
    await loadCaps();
  } catch (e) {
    sel.innerHTML = '<option value="">Error</option>';
    toast(e.message, true);
  }
}

async function loadCaps() {
  if (!state.device) { state.caps = null; emit('caps'); return; }
  try {
    state.caps = await api.capabilities(state.device);
  } catch (e) {
    state.caps = null;
    toast(`Could not read scanner options: ${e.message}`, true);
  }
  emit('caps');
  if (state.caps && fitToScanner()) emit('quality');
}

function goto(page) {
  if (!['preview', 'select', 'adjust', 'export'].includes(page)) return;
  if (state.tool !== 'select' && page !== state.page) { state.tool = 'select'; state.addingTo = null; emit('tool'); }
  state.page = page;
  document.body.className = `page-${page}`;
  emit('page', page);
}

function serialize(withParams = true) {
  return {
    version: 6,
    holderId: state.holderId,
    filmType: state.filmType,
    roll: state.roll,
    device: state.device,
    export: state.export,
    series: state.series.map((s) => ({
      ...s,
      frames: s.frames.map((f) => (withParams ? f : { ...f, params: undefined })),
    })),
  };
}

function applySession(data, { layoutOnly = false } = {}) {
  if (!layoutOnly) {
    state.holderId = data.holderId || state.holderId;
    state.filmType = data.filmType || state.filmType;
    if (data.roll) state.roll = String(data.roll).replace(/^roll/i, '') || '01';
    if (data.export) state.export = { ...state.export, ...migrateExport(data.export, data.version) };
    else if (data.scan) Object.assign(state.export, { output_dir: data.scan.output_dir || state.export.output_dir });
    $('roll').value = state.roll;
  }
  checkpoint();
  const loaded = data.series || (data.strips || []).map((s, i) => migrateStrip(s, i));
  if ((data.version || 0) < 5) {
    // 0.5's "ultra" (4800 dpi, 2 passes) is called "extra" since 0.6.
    for (const s of loaded) for (const f of s.frames || []) if (f.export?.quality === 'ultra') f.export.quality = 'extra';
  }
  state.series = loaded.map((s, i) => {
    const series = { ...newSeries({ colorIndex: i }), ...s };
    series.frames = s.frames.map((f) => normalizeFrame({ ...f, params: { ...defaultParams(), ...((!layoutOnly && f.params) || {}) } }, series));
    return series;
  });
  state.sel = null;
  emit('selection');
  emit('change');
  emit('frame-edited');
  emit('session-loaded');
  emit('quality');
}

async function sessionMenu(act) {
  try {
    if (act === 'save' || act === 'save-layout') {
      const kind = act === 'save' ? 'sessions' : 'layouts';
      const r = await dialog(act === 'save' ? 'Save session' : 'Save frame layout', [
        { name: 'name', label: 'Name', value: act === 'save' ? (state.sessionName || `roll ${state.roll}`) : `${state.holderId} holder` },
      ], 'Save');
      if (!r?.name) return;
      await api.save(kind, r.name, serialize(kind === 'sessions'));
      if (kind === 'sessions') state.sessionName = r.name;
      toast(`Saved “${r.name}”.`);
    } else if (act === 'open' || act === 'open-layout') {
      const kind = act === 'open' ? 'sessions' : 'layouts';
      const list = await api.list(kind);
      const r = await dialog(act === 'open' ? 'Open session' : 'Load frame layout', [
        { name: 'name', label: 'Saved', options: list.items.map((i) => i.name) },
      ], 'Open');
      if (!r?.name) return;
      const data = await api.load(kind, r.name);
      applySession(data, { layoutOnly: kind === 'layouts' });
      if (kind === 'sessions') {
        state.sessionName = r.name;
        if (data.preview_restored) { state.overview = await api.overview(); emit('overview'); }
      }
      toast(`Loaded “${r.name}”.`);
    } else if (act === 'diagnostics') {
      toast('Collecting diagnostics…');
      const res = await api.post('/api/diagnostics');
      toast(`Saved ${res.path.split(/[\\/]/).pop()} (send it to get help with scanner problems).`);
      if (desktop.available) desktop.reveal(res.path);
    } else if (act === 'new') {
      if (state.series.length && !confirm('Discard the marked frames?')) return;
      checkpoint();
      state.series = [];
      state.sessionName = '';
      state.sel = null;
      emit('selection');
      emit('change');
    }
  } catch (e) {
    toast(e.message, true);
  }
}

// 0.5 had four presets; its "ultra" (4800 dpi, 2 passes) is "extra" since 0.6.
function migrateExport(ex, version) {
  if ((version || 0) < 5 && ex.preset === 'ultra') return { ...ex, preset: 'extra' };
  return ex;
}

// Export settings, holder and film are remembered between launches.
function currentPrefs() {
  return { ...state.export, holder_id: state.holderId, film_type: state.filmType, presets_version: state.config.presets_version };
}

async function loadPrefs() {
  let p = {};
  try { p = await api.get('/api/prefs'); } catch { return; }
  const migrated = (p.presets_version || 1) < 2 && Object.keys(p).length > 0;
  if (migrated && p.preset === 'ultra') p = { ...p, preset: 'extra' };
  if (p.preset && p.preset !== 'custom') applyPreset(p.preset);
  for (const [k, v] of Object.entries(p)) {
    if (k === 'holder_id') state.holderId = v;
    else if (k === 'film_type') state.filmType = v;
    else if (k === 'presets_version') continue;
    else if (k in state.export) state.export[k] = v;
  }
  let last = migrated ? '' : JSON.stringify(currentPrefs()); // save migrated settings straight away
  setInterval(() => {
    const now = JSON.stringify(currentPrefs());
    if (now === last) return;
    last = now;
    api.put('/api/prefs', currentPrefs()).catch(() => {});
  }, 1500);
}

async function init() {
  state.config = await api.config();
  state.export.output_dir = state.config.default_output_dir;
  applyPreset('high');
  await loadPrefs();
  try { state.holderProfiles = await api.get('/api/holders'); } catch { state.holderProfiles = {}; }

  const view = new CanvasView($('canvas'));
  window.negascanView = view; // handy for debugging and UI tests
  view.rotation = holderProfile().rotation ?? 270;
  setViewRotation(view.rotation);
  initPreviewPage(view);
  initSelectPage(view);
  initAdjustPage();
  initExportPage();
  initFilmstrip();
  initSteps();

  on('goto', goto);
  on('reveal', (rect) => view.reveal(rect));
  on('holder-profile', () => view.draw());
  $('device').addEventListener('change', async (e) => { state.device = e.target.value; await loadCaps(); view.fit(); });
  $('refresh-devices').addEventListener('click', loadDevices);
  $('roll').addEventListener('change', (e) => { state.roll = e.target.value.trim() || '01'; emit('change'); });
  on('change', () => { if ($('roll').value !== state.roll) $('roll').value = state.roll; });
  $('view-mode').addEventListener('click', (e) => {
    const m = e.target.closest('button')?.dataset.mode;
    if (!m) return;
    state.viewMode = m;
    for (const b of $('view-mode').querySelectorAll('button')) b.classList.toggle('on', b.dataset.mode === m);
    emit('viewmode');
  });
  const turn = async (d) => {
    const r = ((holderProfile().rotation ?? 270) + d + 360) % 360;
    view.setRotation(r);
    try { state.holderProfiles[state.holderId] = await api.put(`/api/holders/${encodeURIComponent(state.holderId)}`, { rotation: r }); } catch { /* view only */ }
    emit('holder-profile'); emit('change'); emit('quality');
  };
  $('view-rotl').addEventListener('click', () => turn(-90));
  $('view-rotr').addEventListener('click', () => turn(90));
  $('zoom-in').addEventListener('click', () => view.zoom(1.25));
  $('zoom-out').addEventListener('click', () => view.zoom(0.8));
  $('zoom-fit').addEventListener('click', () => view.fit());
  const menu = $('session-btn').parentElement;
  $('session-btn').addEventListener('click', (e) => { e.stopPropagation(); menu.classList.toggle('open'); });
  document.addEventListener('click', () => menu.classList.remove('open'));
  $('session-menu').addEventListener('click', (e) => {
    const act = e.target.closest('button')?.dataset.act;
    if (act) sessionMenu(act);
  });
  $('help-btn').addEventListener('click', () => $('help').showModal());
  window.addEventListener('keydown', (e) => {
    if (e.key === '?' && !e.target.closest('input, textarea')) $('help').showModal();
    if (e.key === ' ' && !e.target.closest('input, select, textarea, button, dialog')) view.spaceDown = true;
  });
  window.addEventListener('keyup', (e) => { if (e.key === ' ') view.spaceDown = false; });
  window.addEventListener('beforeunload', (e) => {
    if (state.series.length && !window.pywebview) e.preventDefault();
  });

  goto('preview');
  await loadDevices();
  state.overview = await api.overview();
  emit('overview');
}

init().catch((e) => toast(`Failed to start: ${e.message}`, true));
