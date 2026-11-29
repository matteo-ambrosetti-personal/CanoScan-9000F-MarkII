// Application state and a tiny event bus.

export const DEFAULT_PARAMS = {
  film_type: 'color_negative', output: 'color', film_base: null, levels_low: null, levels_high: null,
  exposure: 0, brightness: 0, contrast: 0, gamma: 1, black: 0, white: 1, temperature: 0, tint: 0,
  saturation: 1, sharpen: 0, rotate: 0, flip_h: false, flip_v: false, crop_inset: 0,
};

export const state = {
  config: null,
  devices: [],
  device: null,
  caps: null,
  holderId: '35mm',
  filmType: 'color_negative',
  roll: 'roll01',
  overview: { available: false },
  viewMode: 'positive',
  strips: [],
  sel: null, // { stripId, index }
  tool: 'select',
  pendingFirst: null, // first frame centre while adding a strip
  scan: { dpi: 2400, depth: 16, format: 'tiff16', save_raw: false, output_dir: '', filename_template: '{roll}_{strip}-{frame:02d}', jpeg_quality: 95 },
  busy: false,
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

export function holder() {
  return state.config?.holders.find((h) => h.id === state.holderId) || state.config?.holders[0];
}

export function defaultParams() {
  return { ...structuredClone(DEFAULT_PARAMS), film_type: state.filmType, output: state.filmType === 'bw_negative' ? 'bw' : 'color' };
}

export function selected() {
  if (!state.sel) return null;
  const strip = state.strips.find((s) => s.id === state.sel.stripId);
  if (!strip || state.sel.index >= strip.frames.length) return null;
  return { strip, index: state.sel.index, frame: strip.frames[state.sel.index] };
}

export function select(strip, index) {
  state.sel = strip ? { stripId: strip.id, index } : null;
  emit('selection');
}

export function stripNumber(strip) {
  return state.strips.indexOf(strip) + 1;
}

export function frameLabel(strip, index) {
  return `S${stripNumber(strip)}-${String(index + 1).padStart(2, '0')}`;
}

export function filmArea() {
  const caps = state.caps;
  if (!caps) return { x: 0, y: 0, w: 216, h: 297 };
  const src = caps.sources.find((s) => s.name === caps.film_source) || caps.sources[0];
  return src.area_mm;
}

let toastTimer = null;
export function toast(msg, isError = false) {
  const el = document.getElementById('toast');
  el.textContent = msg;
  el.classList.toggle('error', isError);
  el.classList.remove('hidden');
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => el.classList.add('hidden'), isError ? 7000 : 3500);
}

// Promise based dialog. fields: [{name, label, value, options?}]
export function dialog(title, fields, okLabel = 'OK') {
  const dlg = document.getElementById('dialog');
  document.getElementById('dialog-title').textContent = title;
  document.getElementById('dialog-ok').textContent = okLabel;
  const body = document.getElementById('dialog-body');
  body.innerHTML = '';
  const inputs = {};
  for (const f of fields) {
    const lab = document.createElement('label');
    lab.style.display = 'block';
    lab.style.marginTop = '8px';
    lab.textContent = f.label;
    let input;
    if (f.options) {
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
      input.type = 'text';
      input.value = f.value ?? '';
    }
    inputs[f.name] = input;
    lab.appendChild(input);
    body.appendChild(lab);
  }
  return new Promise((resolve) => {
    dlg.onclose = () => {
      if (dlg.returnValue !== 'ok') return resolve(null);
      const out = {};
      for (const [k, el] of Object.entries(inputs)) out[k] = el.value;
      resolve(out);
    };
    dlg.showModal();
    Object.values(inputs)[0]?.focus();
  });
}
