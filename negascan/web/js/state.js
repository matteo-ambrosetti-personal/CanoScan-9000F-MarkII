// Application state, a tiny event bus and undo/redo.

export const DEFAULT_PARAMS = {
  film_type: 'color_negative', output: 'color', film_base: null, levels_low: null, levels_high: null,
  exposure: 0, brightness: 0, contrast: 0, gamma: 1, black: 0, white: 1, temperature: 0, tint: 0,
  saturation: 1, sharpen: 0.8, crop_inset: 0, denoise_chroma: 0.5, denoise_luma: 0, despeckle: true,
  shadows: 0, highlights: 0, channel_balance: null, film_profile: null,
  tone: 'natural', // 'natural': as Canon's driver (Image Capture); 'print': NegaScan's older, punchier curve
};

// e.g. R01-F05_2400dpi_9passes_26-12-02-18-30 (export.py has the same default).
export const DEFAULT_TEMPLATE = 'R{roll}-F{frame_no}_{dpi}dpi_{passes}_{datetime}';
export const OLD_TEMPLATES = ['{roll}_{segment}-{frame_no}', '{roll}_{strip}-{frame:02d}'];

export const state = {
  config: null,
  devices: [],
  device: null,
  caps: null,
  captureBits: null, // bits per channel the scanner really delivered on the last scan
  page: 'preview', // 'calibration' | 'preview' | 'select' | 'adjust' | 'export'
  holderId: '35mm',
  holderProfiles: {}, // holder id -> { area, rotation }
  useArea: true, // preview only the holder's useful area
  filmType: 'color_negative',
  roll: '01', // the roll in the holder (in slit 1 when the slits hold different rolls)
  // Film from two rolls in the holder (say colour in slit 1, B&W in slit 2): one entry per
  // slit, { roll, filmType, filmProfile }. null = every slit holds the same roll (state.roll...).
  slits: null,
  overview: { available: false },
  viewMode: 'positive',
  series: [], // segments of film (one per strip piece)
  // Segments already taken out of the holder (new film put in): numbering goes on after them.
  // [{ roll, no, first, last, count, saved }]
  earlier: [],
  sel: null, // { seriesId, frameId }
  tool: 'select', // 'select' | 'series' | 'base' | 'area' | 'pick' (calibration samples)
  pickKind: null, // 'film' | 'bare' | 'gap' while picking
  picks: {}, // calibration samples: kind -> rect (mm)
  filmProfile: null, // film profile used for new frames of this roll: { name, params }
  selectMode: 'single', // 'single' | 'firstlast' | 'free'
  addingTo: null, // segment id while marking
  // Export defaults; the quality preset fills the first group.
  export: {
    preset: 'high', preview_dpi: 150, frame_preview_dpi: 1200, scan_dpi: 4800, passes: 1, dpi: 2400,
    format: 'tiff16', depth: 16,
    output_dir: '', filename_template: DEFAULT_TEMPLATE, jpeg_quality: 95,
    save_raw: false, save_sidecar: false, use_calibration: true,
    noise: 'off', noise_target: null, max_passes: 6, // noise removal (see quality.js)
    map_pos: 'right', map_rot: 0, map_flip_lr: false, map_flip_fb: false, map_version: 2, // scanner map (scanner-map.js)
    names_version: 2, // 2: file names default to R01-F05_2400dpi_9passes_26-12-02-18-30
    number_reverse: false, // new segments number their frames from the other end (last choice made)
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

// Settings for new frames; ``win`` is the holder slit they are in (its film may differ).
// The scanner's own macOS driver (Canon's, through Image Capture): it calibrates by itself.
export function canonDriver() { return String(state.device || '').startsWith('ica:'); }

// Sharpen for new frames. Canon's driver at 4800 dpi saved at 2400 is already as sharp as
// Image Capture: 0.3 adds detail with no more noise than Image Capture's (picked on the user's
// film, Dec 2026). SANE scans are softer: 0.8, picked in the blind test (0.9.2).
export function defaultSharpen() { return canonDriver() ? 0.3 : 0.8; }

// A parameter's default for this scanner (Reset).
export function defaultValue(key) { return key === 'sharpen' ? defaultSharpen() : DEFAULT_PARAMS[key]; }

export function defaultParams(win = null) {
  const { filmType, filmProfile } = slitFilm(win);
  const p = { ...structuredClone(DEFAULT_PARAMS), film_type: filmType, output: filmType === 'bw_negative' ? 'bw' : 'color', sharpen: defaultSharpen() };
  if (filmProfile?.params && filmType !== 'slide') Object.assign(p, filmProfileParams(filmProfile.params));
  return p;
}

// -- film per slit -------------------------------------------------------------
// The film in a holder slit: its own when the slits hold different rolls, else the holder's.
export function slitFilm(win) {
  const own = state.slits && win != null ? state.slits[win] : null;
  return {
    roll: own?.roll || state.roll,
    filmType: own?.filmType || state.filmType,
    filmProfile: own ? own.filmProfile || null : state.filmProfile,
  };
}

export function twoRolls() { return Array.isArray(state.slits); }

// Start (or stop) giving each slit its own film; slit 1 keeps the holder's.
export function setTwoRolls(on) {
  if (!on) {
    if (state.slits?.[0]) Object.assign(state, { roll: state.slits[0].roll || state.roll, filmType: state.slits[0].filmType || state.filmType, filmProfile: state.slits[0].filmProfile ?? state.filmProfile });
    state.slits = null;
    return;
  }
  if (state.slits) return;
  const n = Math.max(2, (holderProfile().windows || []).length);
  const next = String((parseInt(state.roll, 10) || 0) + 1).padStart(String(state.roll).length, '0');
  state.slits = Array.from({ length: n }, (_, i) => ({
    roll: i === 0 ? state.roll : next, filmType: state.filmType, filmProfile: i === 0 ? state.filmProfile : null,
  }));
}

// Keep state.roll / filmType / filmProfile in step with slit 1 (they are what a single-roll holder uses).
export function setSlit(win, change) {
  if (!state.slits) { Object.assign(state, change); return; }
  Object.assign(state.slits[win], change);
  if (win === 0) Object.assign(state, change);
}

// The slit a segment of film lies in.
export function seriesWindow(series) {
  if (Number.isInteger(series?.window)) return series.window;
  const r = series?.frames?.[0]?.rect;
  return r ? windowIndexOf(r) : null;
}

export function rollOf(series) { return slitFilm(seriesWindow(series)).roll; }

// The frame settings a film profile sets (from /api/film-params): base and colour balance; levels stay automatic.
export function filmProfileParams(p) {
  return {
    film_profile: p.film_profile, film_type: p.film_type, film_base: p.film_base, channel_balance: p.channel_balance,
    levels_low: null, levels_high: null, output: p.film_type === 'bw_negative' ? 'bw' : 'color',
  };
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

// Numbering. Segments and frames are numbered along the roll: each segment
// carries on after the one before it, and after the segments already taken out
// of the holder (state.earlier). A segment can have its own first number
// (series.start) and count from its other end (series.reverse); a frame can
// have its own printed number (frame.number, e.g. 12A).
// With two rolls in the holder each roll counts on its own.
export function numbering() {
  const last = new Map(); // roll -> { seg, frame }
  const at = (roll) => {
    if (!last.has(roll)) {
      const mine = state.earlier.filter((e) => (e.roll ?? state.roll) === roll);
      last.set(roll, { seg: Math.max(0, ...mine.map((e) => e.no || 0)), frame: Math.max(0, ...mine.map((e) => e.last || 0)) });
    }
    return last.get(roll);
  };
  const seg = new Map(), first = new Map();
  for (const s of state.series) {
    const l = at(rollOf(s));
    const no = s.no || l.seg + 1;
    const start = Number.isFinite(s.start) ? s.start : l.frame + 1;
    seg.set(s.id, no);
    first.set(s.id, start);
    l.seg = Math.max(l.seg, no);
    l.frame = Math.max(l.frame, start + Math.max(1, s.frames.length) - 1);
  }
  const next = (roll) => at(roll ?? state.roll);
  return { seg, first, nextSeg: next().seg + 1, nextFrame: next().frame + 1, next: (roll) => ({ seg: next(roll).seg + 1, frame: next(roll).frame + 1 }) };
}

export function seriesNumber(series) { return numbering().seg.get(series?.id) ?? state.series.indexOf(series) + 1; }

// Position of the frame along its numbering (0 = the lowest number).
export function framePos(series, index) {
  return series?.reverse ? series.frames.length - 1 - index : index;
}

// The number a frame gets without one typed in.
export function autoFrameNo(series, index) {
  const start = series ? numbering().first.get(series.id) ?? 1 : 1;
  return String(start + framePos(series, index)).padStart(2, '0');
}

export function frameNo(frame, index, series = null) {
  if (frame?.number) return String(frame.number);
  return autoFrameNo(series || state.series.find((s) => s.frames.includes(frame)) || null, index);
}

// Roll and frame, e.g. R01-F07 (or the printed frame number, R01-F12A).
export function frameLabel(series, index) {
  return `R${rollOf(series)}-F${frameNo(series.frames[index], index, series)}`;
}

// Short label on the pictures: F07, or R02·F07 when the holder has two rolls.
export function shortLabel(series, index) {
  const f = `F${frameNo(series.frames[index], index, series)}`;
  return twoRolls() ? `R${rollOf(series)}·${f}` : f;
}

// Every frame, in numbering order (a reversed segment from its far end). ``index``
// is the frame's place in series.frames.
export function allFrames() {
  return state.series.flatMap((s) => {
    const list = s.frames.map((f, i) => ({ series: s, frame: f, index: i }));
    return s.reverse ? list.reverse() : list;
  });
}

// Frames of a roll taken out of the holder before the current ones, for {n}.
export function earlierCount(roll = state.roll) {
  return state.earlier.filter((e) => (e.roll ?? state.roll) === roll).reduce((a, e) => a + (e.count || 0), 0);
}

// The holder window (film slit) a rectangle lies in, or null.
export function windowIndexOf(rect) {
  const wins = holderProfile().windows || [];
  const x = rect.x + rect.w / 2, y = rect.y + rect.h / 2;
  const i = wins.findIndex((w) => x >= w.x && x <= w.x + w.w && y >= w.y && y <= w.y + w.h);
  return i >= 0 ? i : null;
}

// New film went into the holder in place of these segments: keep their numbers
// as "earlier in the roll" and take them off the plan. Every segment left keeps
// the numbers it has now, and new ones carry on after all of them.
export function retireSeries(list) {
  const num = numbering();
  for (const s of state.series) {
    s.no = num.seg.get(s.id);
    s.start = num.first.get(s.id);
  }
  for (const s of list) {
    state.earlier.push({ roll: rollOf(s), no: s.no, first: s.start, last: s.start + Math.max(1, s.frames.length) - 1, count: s.frames.length,
      saved: s.frames.filter((f) => f.saved).length });
  }
  state.series = state.series.filter((s) => !list.includes(s));
  if (state.sel && !state.series.some((s) => s.id === state.sel.seriesId)) state.sel = null;
}

// Pick one of several answers. options: [[value, label, primary?]]; resolves to the value or null.
export function choose(title, note, options) {
  const dlg = document.getElementById('dialog');
  document.getElementById('dialog-title').textContent = title;
  const body = document.getElementById('dialog-body');
  body.innerHTML = '';
  const p = document.createElement('p');
  p.className = 'hint';
  p.textContent = note;
  const row = document.createElement('div');
  row.className = 'choose';
  body.append(p, row);
  const actions = dlg.querySelector('.dialog-actions');
  actions.classList.add('hidden');
  return new Promise((resolve) => {
    let answer = null;
    for (const [v, label, primary] of options) {
      const b = document.createElement('button');
      b.type = 'button';
      b.textContent = label;
      if (primary) b.className = 'primary';
      b.addEventListener('click', () => { answer = v; dlg.close('chosen'); });
      row.appendChild(b);
    }
    dlg.onclose = () => { actions.classList.remove('hidden'); resolve(answer); };
    dlg.showModal();
    row.querySelector('.primary')?.focus();
  });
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

// A small circled "i": the longer explanation shows on hover or click (see main.js).
export function info(text) {
  const t = String(text ?? '').replace(/&/g, '&amp;').replace(/"/g, '&quot;').replace(/</g, '&lt;');
  return `<button type="button" class="info" aria-label="More information" data-info="${t}">i</button>`;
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
