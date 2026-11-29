// Right panel, "Frame" tab: the selected frame at a glance with quick actions.
// All settings are in the full-screen editor (Edit frame…).

import { state, emit, on, selected, frameLabel, toast, checkpoint } from './state.js';
import { effectiveParams, ROTATE_CW, ROTATE_CCW } from './planner.js';
import { api } from './api.js';
import { scanFrames } from './export-panel.js';
import { drawHisto } from './editor.js';

const FORMAT_NAMES = { tiff16: 'TIFF 16-bit', tiff8: 'TIFF 8-bit', jpeg: 'JPEG', png: 'PNG' };

export function initAdjust() {
  const root = document.getElementById('tab-adjust');
  let reqSeq = 0;
  let timer = null;

  function build() {
    const s = selected();
    if (!s) {
      root.innerHTML = `<div class="empty">${state.series.length
        ? 'Select a frame on the preview or in the filmstrip.'
        : 'Mark frames first: press <b>+ Series</b> on the left.'}</div>`;
      return;
    }
    const { frame } = s;
    const p = frame.params;
    const ex = frame.export;
    const exportText = ex.useDefaults
      ? `export: Scan &amp; export settings (${FORMAT_NAMES[state.scan.format]}, ${state.scan.dpi} dpi)`
      : `export: ${FORMAT_NAMES[ex.format]}, ${ex.dpi} dpi, ${ex.depth}-bit (this frame)`;
    root.innerHTML = `
      <div class="row"><h3 style="margin:0;flex:1">${frameLabel(s.series, s.index)}</h3>
        <label class="row" title="Include this frame when scanning all frames"><input type="checkbox" id="adj-enabled" ${frame.enabled ? 'checked' : ''}> include</label></div>
      <div class="frame-view" id="adj-view"><span class="mono">${state.overview.available ? 'Rendering…' : 'Run a preview to see this frame'}</span></div>
      <canvas class="histo" id="adj-histo"></canvas>
      <div class="row">
        <button id="adj-rotl" title="Rotate this frame left">⟲</button>
        <button id="adj-rotr" title="Rotate this frame right">⟳</button>
        <label class="row"><input type="checkbox" id="adj-mirror" ${frame.mirror ? 'checked' : ''}> Mirror</label>
        <div class="spacer"></div>
        <button id="adj-auto" title="Measure film base and set black and white points">Auto</button>
      </div>
      <div class="mono">${p.film_type === 'slide' ? 'slide' : p.film_type === 'bw_negative' ? 'B&amp;W negative' : 'colour negative'} · ${p.output === 'bw' || p.film_type === 'bw_negative' ? 'black &amp; white' : 'colour'} · ${exportText}${ex.name ? ` · name: ${esc(ex.name)}` : ''}</div>
      <button class="primary" id="adj-edit" title="Open the full-screen editor (E or double-click the frame)">Edit frame…</button>
      <button id="adj-export" title="Scan and save just this frame">Export this frame</button>`;
    const $ = (id) => root.querySelector(id);
    $('#adj-enabled').addEventListener('change', (e) => { checkpoint(); frame.enabled = e.target.checked; emit('change'); });
    $('#adj-rotl').addEventListener('click', () => { checkpoint(); frame.up = ROTATE_CCW[frame.up]; emit('change'); emit('frame-edited'); });
    $('#adj-rotr').addEventListener('click', () => { checkpoint(); frame.up = ROTATE_CW[frame.up]; emit('change'); emit('frame-edited'); });
    $('#adj-mirror').addEventListener('change', (e) => { checkpoint(); frame.mirror = e.target.checked; emit('change'); emit('frame-edited'); });
    $('#adj-edit').addEventListener('click', () => emit('open-editor'));
    $('#adj-export').addEventListener('click', () => scanFrames([s], $('#adj-export')));
    $('#adj-auto').addEventListener('click', async () => {
      if (!state.overview.available) return toast('Run a preview first.');
      try {
        const res = await api.analyze({ rect: frame.rect, params: p, frame_id: frame.id, strip_rects: s.series.frames.map((f) => f.rect) });
        checkpoint();
        p.film_base = res.film_base; p.levels_low = res.levels_low; p.levels_high = res.levels_high;
        if (res.base_source === 'rejected') toast('The film between the frames looks too dark to be clear film base, so it was ignored.', true);
        emit('params-changed'); schedule(0);
      } catch (e) { toast(e.message, true); }
    });
    schedule(0);
  }

  function schedule(delay = 120) {
    clearTimeout(timer);
    timer = setTimeout(renderPreview, delay);
  }

  async function renderPreview() {
    const s = selected();
    if (!s || !state.overview.available) return;
    const view = root.querySelector('#adj-view');
    if (!view) return;
    const id = ++reqSeq;
    view.classList.add('loading');
    try {
      const res = await api.render({ rect: s.frame.rect, params: effectiveParams(s.series, s.frame), frame_id: s.frame.id, max_px: 700 });
      if (id !== reqSeq) return;
      view.innerHTML = `<img alt="frame preview" src="${res.image}"><span class="badge">${res.source === 'frame' ? 'sharper preview' : 'preview'} ${res.source_dpi} dpi</span>`;
      drawHisto(root.querySelector('#adj-histo'), res.histogram);
    } catch (e) {
      if (id === reqSeq) view.innerHTML = `<span class="mono">${esc(e.message)}</span>`;
    } finally {
      if (id === reqSeq) view.classList.remove('loading');
    }
  }

  // Changes made elsewhere (editor, series card, undo) refresh the summary.
  let rebuild = null;
  const soon = () => { clearTimeout(rebuild); rebuild = setTimeout(build, 60); };
  on('selection', build);
  on('overview', build);
  on('change', soon);
  on('params-changed', soon);
  on('frame-edited', () => schedule());
  build();
}

function esc(s) { return String(s ?? '').replace(/&/g, '&amp;').replace(/</g, '&lt;'); }
