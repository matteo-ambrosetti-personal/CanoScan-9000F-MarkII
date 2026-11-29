// Right panel, "Scan & export" tab: final scan settings and the scan queue.

import { state, emit, on, frameLabel, stripNumber, toast } from './state.js';
import { frameRect } from './planner.js';
import { api, watchJob, desktop } from './api.js';

export function initExport() {
  const root = document.getElementById('tab-export');
  let currentJob = null;
  let lastOutput = null;

  function render() {
    const caps = state.caps;
    const dpis = caps?.resolutions?.length ? caps.resolutions.filter((d) => d >= 300) : [300, 600, 1200, 2400, 4800];
    const sc = state.scan;
    if (!dpis.includes(sc.dpi)) {
      sc.dpi = dpis.reduce((a, d) => (Math.abs(d - sc.dpi) < Math.abs(a - sc.dpi) ? d : a), dpis[0]);
    }
    root.innerHTML = `
      <div class="form">
        <label for="ex-dpi">Resolution</label>
        <select id="ex-dpi">${dpis.map((d) => `<option value="${d}" ${d === sc.dpi ? 'selected' : ''}>${d} dpi</option>`).join('')}</select>
        <label for="ex-depth">Bit depth</label>
        <select id="ex-depth"><option value="16">16 bit per channel</option><option value="8">8 bit per channel</option></select>
        <label for="ex-format">Format</label>
        <select id="ex-format">
          <option value="tiff16">TIFF 16-bit</option>
          <option value="tiff8">TIFF 8-bit</option>
          <option value="jpeg">JPEG</option>
          <option value="png">PNG</option>
        </select>
        <label for="ex-q" class="${sc.format === 'jpeg' ? '' : 'hidden'}">JPEG quality</label>
        <input id="ex-q" type="number" min="50" max="100" value="${sc.jpeg_quality}" class="${sc.format === 'jpeg' ? '' : 'hidden'}">
        <label for="ex-dir">Save to</label>
        <div class="row" style="flex-wrap:nowrap"><input id="ex-dir" type="text" value="${escapeAttr(sc.output_dir)}" spellcheck="false" style="flex:1">${desktop.available ? '<button class="small" id="ex-pick">Choose…</button>' : ''}</div>
        <label for="ex-tpl">File names</label>
        <input id="ex-tpl" type="text" value="${escapeAttr(sc.filename_template)}" spellcheck="false" title="Fields: {roll} {strip} {frame} {n} {label} {date}">
      </div>
      <label class="row"><input type="checkbox" id="ex-raw" ${sc.save_raw ? 'checked' : ''}><span>Also save the raw scan (linear, not inverted)</span></label>
      <div class="mono" id="ex-estimate"></div>
      <button class="primary" id="ex-go">Scan</button>
      <div class="row hidden" id="ex-progress"><div class="bar" style="flex:1"><div></div></div><button class="small" id="ex-cancel">Cancel</button></div>
      <div class="row"><span class="mono" id="ex-msg" style="flex:1"></span>${desktop.available ? '<button class="small hidden" id="ex-reveal">Show in Finder</button>' : ''}</div>
      <div class="queue" id="ex-queue"></div>`;
    const $ = (id) => root.querySelector(id);
    $('#ex-depth').value = String(sc.depth);
    $('#ex-format').value = sc.format;
    $('#ex-dpi').addEventListener('change', (e) => { sc.dpi = +e.target.value; estimate(); });
    $('#ex-depth').addEventListener('change', (e) => {
      sc.depth = +e.target.value;
      if (sc.depth === 8 && sc.format === 'tiff16') sc.format = 'tiff8';
      render();
    });
    $('#ex-format').addEventListener('change', (e) => {
      sc.format = e.target.value;
      if (sc.format === 'tiff16') sc.depth = 16;
      render();
    });
    $('#ex-q').addEventListener('change', (e) => { sc.jpeg_quality = +e.target.value; });
    $('#ex-dir').addEventListener('change', (e) => { sc.output_dir = e.target.value.trim(); });
    $('#ex-pick')?.addEventListener('click', async () => {
      const dir = await desktop.pickFolder(sc.output_dir);
      if (dir) { sc.output_dir = dir; $('#ex-dir').value = dir; }
    });
    $('#ex-reveal')?.addEventListener('click', () => desktop.reveal(lastOutput || sc.output_dir));
    $('#ex-tpl').addEventListener('change', (e) => { sc.filename_template = e.target.value.trim() || '{roll}_{strip}-{frame:02d}'; });
    $('#ex-raw').addEventListener('change', (e) => { sc.save_raw = e.target.checked; });
    $('#ex-go').addEventListener('click', start);
    $('#ex-cancel').addEventListener('click', () => currentJob && api.cancelJob(currentJob));
    estimate();
  }

  function frames() {
    const out = [];
    for (const strip of state.strips) {
      strip.frames.forEach((f, i) => {
        if (!f.enabled) return;
        out.push({
          id: f.id, label: frameLabel(strip, i), strip: stripNumber(strip), index: i + 1,
          rect: frameRect(strip, i), params: f.params,
        });
      });
    }
    return out;
  }

  function estimate() {
    const el = root.querySelector('#ex-estimate');
    const btn = root.querySelector('#ex-go');
    if (!el) return;
    const fr = frames();
    btn.textContent = fr.length ? `Scan ${fr.length} frame${fr.length === 1 ? '' : 's'}` : 'Scan';
    btn.disabled = !fr.length || !!currentJob;
    if (!fr.length) { el.textContent = 'No frames selected. Plan frames on the left.'; return; }
    const r = fr[0].rect;
    const px = (mm) => Math.round((mm / 25.4) * state.scan.dpi);
    const w = px(r.w); const h = px(r.h);
    const bytes = w * h * 3 * (state.scan.depth === 16 ? 2 : 1);
    el.textContent = `≈ ${w} × ${h} px (${(w * h / 1e6).toFixed(1)} MP) per frame, ${(bytes / 1048576).toFixed(0)} MB uncompressed`;
  }

  async function start() {
    const fr = frames();
    if (!fr.length) return;
    if (!state.device) return toast('No scanner selected.', true);
    if (!state.scan.output_dir) return toast('Choose an output folder.', true);
    const body = { device: state.device, roll: state.roll || 'roll', frames: fr, ...state.scan };
    const queue = root.querySelector('#ex-queue');
    const prog = root.querySelector('#ex-progress');
    const msg = root.querySelector('#ex-msg');
    try {
      const job = await api.createJob(body);
      currentJob = job.id;
      estimate();
      prog.classList.remove('hidden');
      emit('busy', true);
      const fin = await watchJob(job.id, (j) => {
        prog.querySelector('.bar > div').style.width = `${Math.round(j.progress * 100)}%`;
        msg.textContent = j.message || '';
        drawQueue(queue, j);
      });
      if (fin.status === 'error') toast(fin.error, true);
      else if (fin.status === 'cancelled') toast('Scan cancelled.');
      else toast(fin.message || 'Scan complete.');
      msg.textContent = fin.error || fin.message || '';
      drawQueue(queue, fin);
      if (fin.result?.output_dir) {
        lastOutput = fin.result.output_dir;
        root.querySelector('#ex-reveal')?.classList.remove('hidden');
      }
    } catch (e) {
      toast(e.message, true);
    } finally {
      currentJob = null;
      prog.classList.add('hidden');
      emit('busy', false);
      estimate();
    }
  }

  function drawQueue(el, job) {
    el.innerHTML = '';
    for (const it of job.items) {
      const row = document.createElement('div');
      row.className = 'qitem';
      const thumb = it.status === 'done' ? `<img src="${api.thumbUrl(job.id, it.frame_id)}" alt="">` : '<div class="ph"></div>';
      const files = (it.files || []).filter((f) => !f.endsWith('.json')).map((f) => f.split(/[\\/]/).pop()).join(', ');
      const detail = it.status === 'done' ? `${files}${it.size ? ` · ${it.size[0]}×${it.size[1]}` : ''}` : it.error || it.status;
      row.innerHTML = `${thumb}<div><b>${it.label}</b><div class="st ${it.status}">${escapeHtml(detail)}</div></div>`;
      el.appendChild(row);
    }
  }

  on('change', estimate);
  on('caps', render);
  on('session-loaded', render);
  window.addEventListener('negascan-desktop', render);
  render();
}

function escapeAttr(s) { return String(s ?? '').replace(/&/g, '&amp;').replace(/"/g, '&quot;').replace(/</g, '&lt;'); }
function escapeHtml(s) { return String(s ?? '').replace(/&/g, '&amp;').replace(/</g, '&lt;'); }
