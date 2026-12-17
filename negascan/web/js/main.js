import { state, emit, on, toast, dialog, checkpoint, defaultParams, holderProfile, twoRolls, DEFAULT_TEMPLATE, OLD_TEMPLATES } from './state.js';
import { api, desktop } from './api.js';
import { CanvasView } from './canvas-view.js';
import { migrateStrip, newSeries, normalizeFrame, setViewRotation } from './planner.js';
import { initFilmstrip } from './filmstrip.js';
import { initSteps } from './steps.js';
import { initPreviewPage } from './page-preview.js';
import { initCalibrationPage } from './page-calibration.js';
import { initSelectPage } from './page-select.js';
import { initAdjustPage } from './page-adjust.js';
import { initExportPage } from './page-export.js';
import { applyPreset, applyNoise, fitToScanner } from './quality.js';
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
  if (!['calibration', 'preview', 'select', 'adjust', 'export'].includes(page)) return;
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
    slits: state.slits,
    earlier: state.earlier,
    device: state.device,
    filmProfile: state.filmProfile,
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
    state.earlier = Array.isArray(data.earlier) ? data.earlier : [];
    state.slits = Array.isArray(data.slits) ? data.slits : null;
    state.filmProfile = data.filmProfile || null;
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
    // Frames adjusted before 0.11 keep the tone curve they were adjusted with.
    const kept = (f) => (!layoutOnly && f.params ? { tone: 'print', ...f.params } : {});
    series.frames = s.frames.map((f) => normalizeFrame({ ...f, params: { ...defaultParams(), ...kept(f) } }, series));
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
      state.earlier = [];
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
  if ((version || 0) < 5 && ex.preset === 'ultra') ex = { ...ex, preset: 'extra' };
  if (OLD_TEMPLATES.includes(ex.filename_template)) ex = { ...ex, filename_template: DEFAULT_TEMPLATE }; // an earlier default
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
  // 0.9.2 draws the scanner the right way round: turn/Align settings made for the old drawing are dropped.
  const reset = (p.map_version || 1) < 2 || (p.names_version || 1) < 2;
  if ((p.map_version || 1) < 2) Object.assign(state.export, { map_rot: 0, map_flip_lr: false, map_flip_fb: false, map_version: 2 });
  // 0.9.2's file names (R01-F05_2400dpi_9passes_26-12-02-18-30) replace the earlier pattern once.
  if ((p.names_version || 1) < 2) Object.assign(state.export, { filename_template: DEFAULT_TEMPLATE, names_version: 2 });
  // A named noise level follows the app's current goal for it.
  if (state.export.noise && state.export.noise !== 'custom') applyNoise(state.export.noise);
  let last = migrated || reset ? '' : JSON.stringify(currentPrefs()); // save migrated settings straight away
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
  initCalibrationPage(view);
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
  $('roll').addEventListener('change', (e) => { state.roll = e.target.value.trim() || '01'; if (state.slits) state.slits[0].roll = state.roll; emit('change'); });
  // Two rolls in the holder: the header shows both; each is set on Preview or Select.
  const showRoll = () => {
    const el = $('roll');
    const v = twoRolls() ? state.slits.map((x) => x.roll).join(' + ') : state.roll;
    if (el.value !== v) el.value = v;
    el.disabled = twoRolls();
    el.title = twoRolls() ? 'Two rolls in the holder: set each slit\'s roll on the Preview or Select page' : 'Roll number for this session';
  };
  on('change', showRoll);
  on('film-slits', showRoll);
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

  initInfoPopover();
  goto('preview');
  await loadDevices();
  state.overview = await api.overview();
  emit('overview');
}

// The circled "i" buttons (state.info): their text in a small popover.
function initInfoPopover() {
  const pop = document.createElement('div');
  pop.className = 'info-pop hidden';
  document.body.appendChild(pop);
  let pinned = null;
  const show = (btn) => {
    pop.textContent = btn.dataset.info;
    pop.classList.remove('hidden');
    const r = btn.getBoundingClientRect();
    const w = Math.min(320, window.innerWidth - 16);
    pop.style.maxWidth = `${w}px`;
    const left = Math.max(8, Math.min(window.innerWidth - w - 8, r.left - 12));
    pop.style.left = `${left}px`;
    const below = r.bottom + 6;
    pop.style.top = `${below}px`;
    const ph = pop.getBoundingClientRect().height;
    if (below + ph > window.innerHeight - 8) pop.style.top = `${Math.max(8, r.top - ph - 6)}px`;
  };
  const hide = () => { pop.classList.add('hidden'); pinned = null; };
  document.addEventListener('mouseover', (e) => { const b = e.target.closest('.info'); if (b && !pinned) show(b); });
  document.addEventListener('mouseout', (e) => { if (e.target.closest('.info') && !pinned) pop.classList.add('hidden'); });
  document.addEventListener('click', (e) => {
    const b = e.target.closest('.info');
    if (b) { e.preventDefault(); e.stopPropagation(); if (pinned === b) hide(); else { pinned = b; show(b); } return; }
    if (pinned && !e.target.closest('.info-pop')) hide();
  }, true);
  window.addEventListener('scroll', () => { if (!pinned) pop.classList.add('hidden'); }, true);
}

init().catch((e) => toast(`Failed to start: ${e.message}`, true));
