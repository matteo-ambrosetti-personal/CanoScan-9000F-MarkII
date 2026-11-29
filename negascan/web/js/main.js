import { state, emit, on, toast, dialog, holder, checkpoint, defaultParams } from './state.js';
import { api, watchJob, desktop } from './api.js';
import { CanvasView } from './canvas-view.js';
import { initPlanPanel } from './plan-panel.js';
import { initAdjust } from './adjust.js';
import { initExport } from './export-panel.js';
import { migrateStrip, newSeries, normalizeFrame } from './planner.js';
import { initEditor } from './editor.js';
import { initFilmstrip } from './filmstrip.js';
import { initSteps } from './steps.js';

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
}

async function refreshOverview() {
  state.overview = await api.overview();
  emit('overview');
}

async function runPreview() {
  if (!state.device) return toast('No scanner selected.', true);
  const btn = $('preview');
  const overlay = $('preview-progress');
  btn.disabled = true;
  overlay.classList.remove('hidden');
  const bar = overlay.querySelector('.bar > div');
  const label = overlay.querySelector('span');
  bar.style.width = '0%';
  label.textContent = 'Starting preview…';
  try {
    const job = await api.preview({ device: state.device, dpi: +$('preview-dpi').value });
    overlay.dataset.job = job.id;
    const fin = await watchJob(job.id, (j) => {
      bar.style.width = `${Math.round(j.progress * 100)}%`;
      label.textContent = `${j.message || 'Scanning'} ${Math.round(j.progress * 100)}%`;
    });
    if (fin.status === 'error') toast(`Preview failed: ${fin.error}`, true);
    else if (fin.status === 'done') {
      await refreshOverview();
      const d = fin.result?.notes?.delivered_mm;
      if (d) toast(`The scanner covered ${d[0].toFixed(0)} × ${d[1].toFixed(0)} mm of the film area; the preview is placed to scale.`);
    }
  } catch (e) {
    toast(e.message, true);
  } finally {
    btn.disabled = false;
    overlay.classList.add('hidden');
  }
}

function fillHolders() {
  const sel = $('holder');
  sel.innerHTML = '';
  for (const h of state.config.holders) {
    const o = document.createElement('option');
    o.value = h.id; o.textContent = h.name;
    sel.appendChild(o);
  }
  sel.value = state.holderId;
}

function serialize(withParams = true) {
  return {
    version: 3,
    holderId: state.holderId,
    filmType: state.filmType,
    roll: state.roll,
    device: state.device,
    scan: state.scan,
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
    state.roll = data.roll || state.roll;
    if (data.scan) state.scan = { ...state.scan, ...data.scan };
    $('holder').value = state.holderId;
    $('film-type').value = state.filmType;
    $('roll').value = state.roll;
  }
  checkpoint();
  // Version 1 files stored interpolated strips; convert them to explicit frames.
  const loaded = data.series || (data.strips || []).map((s, i) => migrateStrip(s, i));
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
}

async function sessionMenu(act) {
  try {
    if (act === 'save' || act === 'save-layout') {
      const kind = act === 'save' ? 'sessions' : 'layouts';
      const r = await dialog(act === 'save' ? 'Save session' : 'Save frame layout', [
        { name: 'name', label: 'Name', value: act === 'save' ? (state.sessionName || state.roll) : `${state.holderId} holder` },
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
        if (data.preview_restored) await refreshOverview();
      }
      toast(`Loaded “${r.name}”.`);
    } else if (act === 'diagnostics') {
      toast('Collecting diagnostics…');
      const res = await fetch('/api/diagnostics', { method: 'POST' }).then((r) => r.json());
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

async function init() {
  state.config = await api.config();
  state.scan.output_dir = state.config.default_output_dir;
  fillHolders();

  const view = new CanvasView($('canvas'));
  window.negascanView = view; // handy for debugging and UI tests
  initPlanPanel();
  initAdjust();
  initExport();
  initFilmstrip();
  initEditor();
  const showTab = (t) => {
    for (const b of $('tabs').querySelectorAll('button')) b.classList.toggle('on', b.dataset.tab === t);
    $('tab-adjust').classList.toggle('hidden', t !== 'adjust');
    $('tab-export').classList.toggle('hidden', t !== 'export');
  };
  initSteps({
    preview: () => $('preview').focus(),
    mark: () => { state.tool = 'series'; state.addingTo = null; emit('tool'); },
    adjust: () => showTab('adjust'),
    export: () => showTab('export'),
  });
  on('reveal', (rect) => view.reveal(rect));
  $('help-btn').addEventListener('click', () => $('help').showModal());
  window.addEventListener('keydown', (e) => { if (e.key === '?' && !e.target.closest('input, textarea')) $('help').showModal(); });
  // Hold Space to pan with the mouse.
  window.addEventListener('keydown', (e) => { if (e.key === ' ' && !e.target.closest('input, select, textarea, button, dialog')) view.spaceDown = true; });
  window.addEventListener('keyup', (e) => { if (e.key === ' ') view.spaceDown = false; });

  $('device').addEventListener('change', async (e) => { state.device = e.target.value; await loadCaps(); view.fit(); });
  $('refresh-devices').addEventListener('click', loadDevices);
  $('holder').addEventListener('change', (e) => {
    state.holderId = e.target.value;
    const h = holder();
    if (h.film_type === 'slide') state.filmType = 'slide';
    else if (state.filmType === 'slide') state.filmType = 'color_negative';
    $('film-type').value = state.filmType;
    state.scan.dpi = h.default_dpi;
    emit('caps');
    emit('viewmode');
  });
  $('film-type').addEventListener('change', (e) => { state.filmType = e.target.value; emit('viewmode'); });
  $('roll').addEventListener('change', (e) => { state.roll = e.target.value.trim() || 'roll'; });
  $('preview').addEventListener('click', runPreview);
  $('preview-cancel').addEventListener('click', () => {
    const id = $('preview-progress').dataset.job;
    if (id) api.cancelJob(id);
  });
  $('view-mode').addEventListener('click', (e) => {
    const m = e.target.closest('button')?.dataset.mode;
    if (!m) return;
    state.viewMode = m;
    for (const b of $('view-mode').querySelectorAll('button')) b.classList.toggle('on', b.dataset.mode === m);
    emit('viewmode');
  });
  $('zoom-in').addEventListener('click', () => view.zoom(1.25));
  $('zoom-out').addEventListener('click', () => view.zoom(0.8));
  $('zoom-fit').addEventListener('click', () => view.fit());
  $('tabs').addEventListener('click', (e) => {
    const t = e.target.closest('button')?.dataset.tab;
    if (t) showTab(t);
  });
  const menu = $('session-btn').parentElement;
  $('session-btn').addEventListener('click', (e) => { e.stopPropagation(); menu.classList.toggle('open'); });
  document.addEventListener('click', () => menu.classList.remove('open'));
  $('session-menu').addEventListener('click', (e) => {
    const act = e.target.closest('button')?.dataset.act;
    if (act) sessionMenu(act);
  });
  on('caps', () => view.fit());
  on('busy', (b) => { $('preview').disabled = b; });
  window.addEventListener('beforeunload', (e) => {
    if (state.series.length && !window.pywebview) e.preventDefault();
  });

  await loadDevices();
  await refreshOverview();
}

init().catch((e) => toast(`Failed to start: ${e.message}`, true));
