// Quality presets on the client: applying them and working out what a frame
// will actually be scanned and saved with.

import { state } from './state.js';

export const PRESET_KEYS = ['preview_dpi', 'frame_preview_dpi', 'scan_dpi', 'passes', 'dpi', 'format', 'depth'];
export const FORMAT_NAMES = { tiff16: 'TIFF 16-bit', tiff8: 'TIFF 8-bit', jpeg: 'JPEG', png: 'PNG' };
export const FORMAT_LABEL = { tiff16: 'tif16', tiff8: 'tif8', jpeg: 'jpg', png: 'png' };
export const FORMAT_EXT = { tiff16: '.tif', tiff8: '.tif', jpeg: '.jpg', png: '.png' };

export function presets() { return state.config?.presets || {}; }
export function presetOrder() { return state.config?.preset_order || ['low', 'medium', 'high', 'ultra']; }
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
  return {
    quality: q === 'default' ? state.export.preset : q,
    scan_dpi: Math.max(+v.dpi, +v.scan_dpi || +v.dpi),
    passes: +v.passes || 1,
    dpi: +v.dpi,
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
