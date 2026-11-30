// Application state, a tiny event bus and undo/redo.

export const DEFAULT_PARAMS = {
  film_type: 'color_negative', output: 'color', film_base: null, levels_low: null, levels_high: null,
  exposure: 0, brightness: 0, contrast: 0, gamma: 1, black: 0, white: 1, temperature: 0, tint: 0,
  saturation: 1, sharpen: 0, crop_inset: 0, denoise_chroma: 0.5, denoise_luma: 0, despeckle: true,
  shadows: 0, highlights: 0,
};

export const state = {
  config: null,
  devices: [],
  device: null,
  caps: null,
  captureBits: null, // bits per channel the scanner really delivered on the last scan
  page: 'preview', // 'preview' | 'select' | 'adjust' | 'export'
  holderId: '35mm',
  holderProfiles: {}, // holder id -> { area, rotation }
  useArea: true, // preview only the holder's useful area
  filmType: 'color_negative',
  roll: '01', // one roll per session
  overview: { available: false },
  viewMode: 'positive',
  series: [], // segments of film (one per strip piece)
  sel: null, // { seriesId, frameId }
  tool: 'select', // 'select' | 'series' | 'base' | 'area'
  selectMode: 'single', // 'single' | 'firstlast' | 'free'
  addingTo: null, // segment id while marking
  // Export defaults; the quality preset fills the first group.
  export: {
    preset: 'high', preview_dpi: 150, frame_preview_dpi: 1200, scan_dpi: 4800, passes: 1, dpi: 2400,
    format: 'tiff16', depth: 16,
    output_dir: '', filename_template: '{roll}_{segment}-{frame_no}', jpeg_quality: 95,
    save_raw: false, save_sidecar: false, use_calibration: true,
  },
  exported: false,
  sessionName: '',
};

const listeners = new Map();
export function on(evt, fn) {
  if (!listeners.has(evt)) listeners.set(evt, new Set());
  listeners.get(evt).add(fn);
}
export function emit(evt, data) {
  for (const fn of listeners.get(evt) || []) fn(data);
}

// -- undo / redo -------------------------------------------------------------
const undoStack = [];
const redoStack = [];
const snap = () => JSON.stringify({ series: state.series, sel: state.sel });

// Call before changing the plan; the change can then be undone.
export function checkpoint() {
  const s = snap();
  if (undoStack[undoStack.length - 1] === s) return;
  undoStack.push(s);
  if (undoStack.length > 200) undoStack.shift();
  redoStack.length = 0;
}
function restore(s) {
  const d = JSON.parse(s);
  state.series = d.series;
  state.sel = d.sel;
  emit('selection');
  emit('change');
  emit('frame-edited');
}
export function undo() {
  if (!undoStack.length) return false;
  redoStack.push(snap());
  restore(undoStack.pop());
  return true;
}
export function redo() {
  if (!redoStack.length) return false;
  undoStack.push(snap());
  restore(redoStack.pop());
  return true;
}

// -- helpers -------------------------------------------------------------------
export function holder() {
  return state.config?.holders.find((h) => h.id === state.holderId) || state.config?.holders[0];
}

export function holderProfile() {
  return state.holderProfiles[state.holderId] || { area: null, windows: [], rotation: 270 };
}

export function defaultParams() {
  return { ...structuredClone(DEFAULT_PARAMS), film_type: state.filmType, output: state.filmType === 'bw_negative' ? 'bw' : 'color' };
}

export function findSeries(id) { return state.series.find((s) => s.id === id) || null; }

export function selected() {
  if (!state.sel) return null;
  const series = findSeries(state.sel.seriesId);
  const index = series ? series.frames.findIndex((f) => f.id === state.sel.frameId) : -1;
  if (index < 0) return null;
  return { series, index, frame: series.frames[index] };
}

export function select(series, frame) {
  state.sel = series && frame ? { seriesId: series.id, frameId: frame.id } : null;
  emit('selection');
}

export function seriesNumber(series) { return state.series.indexOf(series) + 1; }

export function frameNo(frame, index) {
  return frame?.number ? String(frame.number) : String(index + 1).padStart(2, '0');
}

// Roll → Segment → Frame, e.g. R01-S2-F05 (or the printed frame number, R01-S2-F12A).
export function frameLabel(series, index) {
  return `R${state.roll}-S${seriesNumber(series)}-F${frameNo(series.frames[index], index)}`;
}

export function allFrames() {
  return state.series.flatMap((s) => s.frames.map((f, i) => ({ series: s, frame: f, index: i })));
}

export function filmArea() {
  const caps = state.caps;
  if (!caps) return { x: 0, y: 0, w: 216, h: 297 };
  const src = caps.sources.find((s) => s.name === caps.film_source) || caps.sources[0];
  return src.area_mm;
}

export function maxDpi() {
  const r = state.caps?.resolutions;
  return r?.length ? Math.max(...r) : 4800;
}

let toastTimer = null;
export function toast(msg, isError = false) {
  const el = document.getElementById('toast');
  el.textContent = msg;
  el.classList.toggle('error', isError);
  el.classList.remove('hidden');
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => el.classList.add('hidden'), isError ? 8000 : 3500);
}

// Promise based dialog. fields: [{name, label, value, options?, type?, checks?}]
export function dialog(title, fields, okLabel = 'OK', note = '') {
  const dlg = document.getElementById('dialog');
  document.getElementById('dialog-title').textContent = title;
  document.getElementById('dialog-ok').textContent = okLabel;
  const body = document.getElementById('dialog-body');
  body.innerHTML = '';
  if (note) {
    const p = document.createElement('p');
    p.className = 'hint';
    p.textContent = note;
    body.appendChild(p);
  }
  const inputs = {};
  for (const f of fields) {
    const lab = document.createElement('label');
    lab.style.display = 'block';
    lab.style.marginTop = '8px';
    lab.textContent = f.label;
    let input;
    if (f.checks) {
      // Several checkboxes; value is the list of ticked names.
      input = document.createElement('div');
      input.className = 'row wrap';
      for (const [v, t, on] of f.checks) {
        const l = document.createElement('label');
        l.innerHTML = `<input type="checkbox" value="${v}" ${on ? 'checked' : ''}> ${t}`;
        input.appendChild(l);
      }
      input.getValue = () => [...input.querySelectorAll('input:checked')].map((c) => c.value);
    } else if (f.options) {
      input = document.createElement('select');
      for (const o of f.options) {
        const opt = document.createElement('option');
        opt.value = o; opt.textContent = o;
        input.appendChild(opt);
      }
      if (!f.options.length) {
        const opt = document.createElement('option');
        opt.textContent = '(nothing saved yet)'; opt.disabled = true;
        input.appendChild(opt);
      }
    } else {
      input = document.createElement('input');
      input.type = f.type || 'text';
      input.value = f.value ?? '';
      if (f.type === 'number') { input.min = f.min ?? ''; input.max = f.max ?? ''; }
    }
    inputs[f.name] = input;
    lab.appendChild(input);
    body.appendChild(lab);
  }
  return new Promise((resolve) => {
    dlg.onclose = () => {
      if (dlg.returnValue !== 'ok') return resolve(null);
      const out = {};
      for (const [k, el] of Object.entries(inputs)) out[k] = el.getValue ? el.getValue() : el.value;
      resolve(out);
    };
    dlg.showModal();
    const first = Object.values(inputs)[0];
    first?.focus?.();
    first?.select?.();
  });
}
