// Quality presets on the client: applying them and working out what a frame
// will actually be scanned and saved with.

import { state, maxDpi, emit, toast } from './state.js';

// Presets set the export only; the preview and rescan resolutions are set on their own pages.
export const PRESET_KEYS = ['scan_dpi', 'passes', 'dpi', 'format', 'depth'];
// Colour bit depth is counted over the three channels: 16 bits per channel = 48-bit colour.
export const FORMAT_NAMES = { tiff16: 'TIFF 48-bit colour', tiff8: 'TIFF 24-bit colour', jpeg: 'JPEG 24-bit', png: 'PNG 24-bit' };
const FORMAT_NAMES_BW = { tiff16: 'TIFF 16-bit grey', tiff8: 'TIFF 8-bit grey', jpeg: 'JPEG 8-bit grey', png: 'PNG 8-bit grey' };
export function formatName(fmt, bw = false) { return (bw ? FORMAT_NAMES_BW : FORMAT_NAMES)[fmt] || fmt; }
export const FORMAT_LABEL = { tiff16: 'tif16', tiff8: 'tif8', jpeg: 'jpg', png: 'png' };
export const FORMAT_EXT = { tiff16: '.tif', tiff8: '.tif', jpeg: '.jpg', png: '.png' };

export function presets() { return state.config?.presets || {}; }
export function presetOrder() { return state.config?.preset_order || ['low', 'medium', 'high', 'extra', 'max', 'ultra']; }

// A preset needs the scanner to offer its scan resolution for film.
export function presetAvailable(name) {
  const p = presets()[name];
  return !p || p.scan_dpi <= maxDpi();
}

export function unavailableNote() {
  return `Your scanner driver offers up to ${maxDpi()} dpi for film.`;
}

// The six preset buttons (3 x 2), with the ones the scanner can't do greyed out.
export function presetButtons(id, current) {
  return `<div class="seg scope presets" id="${id}">${presetOrder().map((k) => {
    const ok = presetAvailable(k);
    const p = presets()[k] || {};
    const tip = ok ? `${p.scan_dpi} dpi scan${p.passes > 1 ? ` × ${p.passes}` : ''}, saved at ${p.dpi} dpi, ${formatName(p.format)}` : unavailableNote();
    return `<button data-p="${k}" class="${current === k ? 'on' : ''}" ${ok ? '' : 'disabled'} title="${p.recommended ? 'Recommended: ' : ''}${tip}">${presetLabel(k)}${p.recommended ? ' ★' : ''}</button>`;
  }).join('')}</div>`;
}

// What the scanner offers and what it really delivered on the last scan.
export function scannerLine() {
  if (!state.caps) return '';
  const top = maxDpi();
  const bits = state.captureBits;
  const depth = bits ? (bits >= 16 ? '48-bit colour (16 bits per channel)' : `${bits * 3}-bit colour (${bits} bits per channel)`) : '48-bit colour expected (shown after the first scan)';
  return `This scanner: film up to <b>${top} dpi</b>, ${depth}.`;
}

// Note what a scan really delivered; warn once if film mode gives less than 16 bits.
let warnedBits = false;
export function noteCapture(bits) {
  if (!bits || bits === state.captureBits) return;
  state.captureBits = bits;
  emit('capture');
  if (bits < 16 && !warnedBits) {
    warnedBits = true;
    toast(`The scanner sent ${bits} bits per channel, not 16: files are limited to ${bits * 3}-bit colour. Save diagnostics (Session menu) so this can be looked into.`, true);
  }
}

// Presets above what the scanner offers can't be used: fall back to the best one that fits.
export function fitToScanner() {
  const e = state.export;
  if (e.frame_preview_dpi > maxDpi()) e.frame_preview_dpi = maxDpi();
  if (e.scan_dpi <= maxDpi() && e.dpi <= maxDpi()) return false;
  const best = [...presetOrder()].reverse().find((k) => presetAvailable(k)) || 'high';
  const was = presetLabel(e.preset);
  applyPreset(best);
  toast(`${unavailableNote()} Quality set to ${presetLabel(best)} instead of ${was}.`);
  return true;
}
export function presetLabel(name) { return name === 'custom' ? 'Custom' : presets()[name]?.label || name; }

// Set the global export settings from a preset.
export function applyPreset(name) {
  const p = presets()[name];
  if (!p) return;
  for (const k of PRESET_KEYS) state.export[k] = p[k];
  state.export.preset = name;
}

// After a manual edit: still a preset, or now "custom"?
export function matchPreset() {
  const e = state.export;
  for (const name of presetOrder()) {
    const p = presets()[name];
    if (PRESET_KEYS.every((k) => String(p[k]) === String(e[k]))) { e.preset = name; return; }
  }
  e.preset = 'custom';
}

// What this frame will be scanned and saved with.
export function frameExport(frame) {
  const ex = frame.export || {};
  const q = ex.quality || 'default';
  let v;
  if (q === 'default') v = state.export;
  else if (q === 'custom') v = { ...state.export, ...pick(ex, ['scan_dpi', 'passes', 'dpi', 'format']) };
  else v = presets()[q] || state.export;
  const format = v.format;
  const top = maxDpi();
  return {
    quality: q === 'default' ? state.export.preset : q,
    scan_dpi: Math.min(top, Math.max(+v.dpi, +v.scan_dpi || +v.dpi)),
    passes: +v.passes || 1,
    dpi: Math.min(top, +v.dpi),
    format,
    depth: format === 'tiff16' ? 16 : 8,
    name: ex.name || '',
  };
}

function pick(o, keys) {
  const out = {};
  for (const k of keys) if (o[k] !== undefined && o[k] !== null && o[k] !== '') out[k] = o[k];
  return out;
}

// -- Noise removal -----------------------------------------------------------
// Each level scans the frame several times and averages the passes; after each
// pass NegaScan measures the random noise left (from how the passes differ) and
// stops once it is below the level's goal. The goal is measured on 2400 ppi
// pixels of film, so a level means the same at any resolution.
export function noiseLevels() { return state.config?.noise_levels || {}; }
export function noiseOrder() { return state.config?.noise_order || ['off']; }
export function noiseLabel(name) { return name === 'custom' ? 'Custom' : noiseLevels()[name]?.label || 'Off'; }
export function pct(v) { return v == null ? '' : `${(v * 100).toFixed(1)}%`; }

export function noiseButtons(id, current) {
  const btn = (k, label, tip) => `<button data-n="${k}" class="${current === k ? 'on' : ''}" title="${tip}">${label}</button>`;
  return `<div class="seg scope presets" id="${id}">${noiseOrder().map((k) => {
    const n = noiseLevels()[k] || {};
    return btn(k, noiseLabel(k), n.target ? `Scan until the noise is below ${pct(n.target)}, up to ${n.max_passes} passes` : 'No extra passes');
  }).join('')}${btn('custom', 'Custom', 'Your own noise goal and most passes')}</div>`;
}

export function applyNoise(name) {
  const e = state.export;
  e.noise = name;
  const n = noiseLevels()[name];
  if (n) { e.noise_target = n.target; e.max_passes = n.max_passes || e.max_passes; }
  if (name === 'custom') {
    e.noise_target = e.noise_target || 0.02;
    e.max_passes = e.max_passes || 6;
  }
}

// What an export sends: the goal (null = off) and the most passes.
export function noiseSettings() {
  const e = state.export;
  if (!e.noise || e.noise === 'off' || !e.noise_target) return { noise: 'off', noise_target: null, max_passes: +e.max_passes || 6 };
  return { noise: e.noise, noise_target: +e.noise_target, max_passes: Math.max(2, +e.max_passes || 6) };
}
