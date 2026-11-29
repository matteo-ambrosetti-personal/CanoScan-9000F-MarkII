// Left panel: series (one per strip of film) and their frames.

import {
  state, emit, on, select, selected, seriesNumber, defaultParams, toast, dialog, findSeries, checkpoint, undo, redo,
  holder,
} from './state.js';
import { fillBetween, evenOut, matchSize, moveFrame, moveSeries, resizeFrame, common } from './planner.js';
import { api } from './api.js';

const HINTS = {
  select: 'Click a frame to select it. Drag to move it, <b>Shift</b>+drag moves the whole series, drag a corner to resize. Arrow keys nudge.',
  first: 'Drag a box around the <b>first frame</b> of the strip (or click its centre to use the holder size).',
  next: 'Click on each <b>next frame</b>: it gets the same size and stays in line. Press <b>Enter</b> or <b>Done</b> when the strip is finished.',
  base: 'Drag a small box over clear, unexposed film between two frames to sample the film base.',
};

const UP_LABELS = [['top', '▲', 'Top edge'], ['right', '▶', 'Right edge'], ['bottom', '▼', 'Bottom edge'], ['left', '◀', 'Left edge']];

export function initPlanPanel() {
  const root = document.getElementById('strips');
  const hint = document.getElementById('tool-hint');
  const tools = document.getElementById('tools');
  const summary = document.getElementById('plan-summary');
  const doneBtn = document.getElementById('tool-done');

  tools.addEventListener('click', (e) => {
    const t = e.target.closest('button')?.dataset.tool;
    if (t) setTool(t);
  });
  doneBtn.addEventListener('click', () => setTool('select'));

  function setTool(t, seriesId = null) {
    state.tool = t;
    state.addingTo = t === 'series' ? seriesId : null;
    emit('tool');
  }

  on('tool', () => {
    for (const b of tools.querySelectorAll('button')) b.classList.toggle('on', b.dataset.tool === state.tool);
    const adding = state.tool === 'series' && state.addingTo && findSeries(state.addingTo)?.frames.length;
    hint.innerHTML = state.tool === 'series' ? (adding ? HINTS.next : HINTS.first) : HINTS[state.tool] || '';
    doneBtn.classList.toggle('hidden', state.tool === 'select');
    emit('change');
  });
  on('frame-added', () => emit('tool'));

  function render() {
    root.innerHTML = '';
    if (!state.series.length) {
      root.innerHTML = `<div class="empty">No frames marked yet.<br>Press <b>+ Series</b>, draw a box around the first frame of a strip, then click each next frame.</div>`;
    }
    const sel = selected();
    for (const series of state.series) root.appendChild(card(series, sel));
    root.appendChild(frameEditor(sel));
    const total = state.series.reduce((a, s) => a + s.frames.filter((f) => f.enabled).length, 0);
    const n = state.series.length;
    summary.textContent = `${n} series, ${total} frame${total === 1 ? '' : 's'} to scan`;
  }

  function card(series, sel) {
    const el = document.createElement('div');
    el.className = 'strip' + (sel?.series === series ? ' active' : '');
    el.style.setProperty('--strip-color', series.color);
    const n = seriesNumber(series);
    const sizes = new Set(series.frames.map((f) => `${f.rect.w}×${f.rect.h}`));
    const upAll = common(series, (f) => f.up);
    const mirrorAll = common(series, (f) => !!f.mirror);
    const sizeText = sizes.size === 1 ? `${[...sizes][0]} mm` : 'mixed sizes';
    el.innerHTML = `
      <div class="strip-head"><span class="dot"></span><span class="name">Series ${n}</span>
        <span class="muted">${series.frames.length} frame${series.frames.length === 1 ? '' : 's'} · ${sizeText}</span>
        <button class="small danger" data-act="delete" title="Remove this series">&times;</button></div>
      <div class="opt-row">
        <label title="New and moved frames stay in the same column (or row)"><input type="checkbox" data-f="lock" ${series.lockAxis ? 'checked' : ''}> Keep in line</label>
        <div class="seg mini" title="Direction the strip runs">
          <button data-axis="vertical" class="${series.axis === 'vertical' ? 'on' : ''}" title="Strip runs up-down: frames move only vertically">↕</button>
          <button data-axis="horizontal" class="${series.axis === 'horizontal' ? 'on' : ''}" title="Strip runs left-right: frames move only horizontally">↔</button>
        </div>
        <label title="Resizing one frame resizes all frames of this series"><input type="checkbox" data-f="sync" ${series.syncSize ? 'checked' : ''}> Same size</label>
      </div>
      <div class="opt-row">
        <span class="muted" title="Sets all frames of this series; each frame can then be changed on its own">Top of photos${upAll === null ? ' (mixed)' : ''}</span>
        <div class="seg mini">${UP_LABELS.map(([v, s, t]) => `<button data-up="${v}" class="${upAll === v ? 'on' : ''}" title="All frames: ${t.toLowerCase()} of the frame is the top of the picture">${s}</button>`).join('')}</div>
        <label title="All frames: film was loaded the wrong way round (emulsion up)"><input type="checkbox" data-f="mirror" ${mirrorAll ? 'checked' : ''}> Mirror</label>
      </div>
      <div class="chips"></div>
      <div class="strip-actions">
        <button class="small" data-act="add" title="Click on the preview to add more frames to this series">+ Add frames</button>
        <button class="small" data-act="fill" title="Place evenly spaced frames between the first and the last frame">Fill between…</button>
        <button class="small" data-act="even" title="Keep first and last, space the others evenly">Even spacing</button>
        <button class="small" data-act="snap" title="Align frames with the gaps visible in the preview">Snap to gaps</button>
      </div>`;
    const chips = el.querySelector('.chips');
    series.frames.forEach((f, i) => {
      const c = document.createElement('span');
      c.className = 'chip' + (f.enabled ? '' : ' off') + (sel?.frame === f ? ' sel' : '');
      c.textContent = `${n}·${i + 1}`;
      c.title = 'Click to select · double-click to include or skip';
      c.addEventListener('click', () => { select(series, f); emit('reveal', f.rect); });
      c.addEventListener('dblclick', () => { checkpoint(); f.enabled = !f.enabled; emit('change'); });
      chips.appendChild(c);
    });
    el.querySelector('[data-f=lock]').addEventListener('change', (e) => { checkpoint(); series.lockAxis = e.target.checked; emit('change'); });
    el.querySelector('[data-f=sync]').addEventListener('change', (e) => {
      checkpoint();
      series.syncSize = e.target.checked;
      if (series.syncSize) {
        const s = selected();
        matchSize(series, s?.series === series ? s.frame : series.frames[0]);
        emit('frame-edited');
      }
      emit('change');
    });
    const mirrorBox = el.querySelector('[data-f=mirror]');
    mirrorBox.indeterminate = mirrorAll === null;
    mirrorBox.addEventListener('change', (e) => {
      checkpoint();
      series.mirror = e.target.checked;
      for (const f of series.frames) f.mirror = e.target.checked;
      emit('change'); emit('frame-edited');
    });
    for (const b of el.querySelectorAll('[data-axis]')) b.addEventListener('click', () => { checkpoint(); series.axis = b.dataset.axis; emit('change'); });
    for (const b of el.querySelectorAll('[data-up]')) {
      b.addEventListener('click', () => {
        checkpoint();
        series.up = b.dataset.up; // default for frames added later
        for (const f of series.frames) f.up = b.dataset.up;
        emit('change'); emit('frame-edited');
      });
    }
    el.querySelector('.strip-actions').addEventListener('click', (e) => action(e.target.closest('button')?.dataset.act, series));
    el.querySelector('[data-act=delete]').addEventListener('click', () => action('delete', series));
    return el;
  }

  async function action(act, series) {
    if (!act) return;
    if (act === 'delete') {
      if (series.frames.length > 1 && !confirm(`Remove Series ${seriesNumber(series)} and its ${series.frames.length} frames?`)) return;
      checkpoint();
      state.series = state.series.filter((s) => s !== series);
      if (state.sel?.seriesId === series.id) select(null);
    } else if (act === 'add') {
      setTool('series', series.id);
      toast('Click on the preview to add frames to this series. Enter when done.');
      return;
    } else if (act === 'fill') {
      if (series.frames.length < 2) return toast('Mark the first and the last frame of the strip first.');
      const r = await dialog('Fill between first and last', [
        { name: 'n', label: 'Total number of shots in this strip (first and last included)', value: Math.max(series.frames.length, holder()?.default_count || 6), type: 'number', min: 2, max: 60 },
      ], 'Fill', 'Frames are spaced evenly between the first and the last frame, all with the size of the first one.');
      if (!r) return;
      checkpoint();
      fillBetween(series, +r.n || series.frames.length);
      emit('frame-edited');
    } else if (act === 'even') {
      checkpoint();
      if (!evenOut(series)) return toast('Needs at least three frames.');
      emit('frame-edited');
    } else if (act === 'snap') {
      if (!state.overview.available) return toast('Run a preview first.');
      if (series.frames.length < 2) return toast('Needs at least two frames.');
      try {
        const res = await api.snap(series.frames.map((f) => f.rect), series.frames[0].params.film_type);
        checkpoint();
        res.rects.forEach((r, i) => { series.frames[i].rect = { ...series.frames[i].rect, x: r.x, y: r.y }; });
        emit('frame-edited');
        toast('Frames aligned with the gaps in the preview.');
      } catch (err) { return toast(err.message, true); }
    }
    emit('change');
  }

  // Precise position/size of the selected frame.
  function frameEditor(sel) {
    const el = document.createElement('div');
    el.className = 'frame-editor';
    if (!sel) { el.classList.add('hidden'); return el; }
    const r = sel.frame.rect;
    el.innerHTML = `
      <div class="title">Selected frame ${seriesNumber(sel.series)}·${sel.index + 1}</div>
      <div class="grid4">
        <label>X <input type="number" step="0.1" data-k="x" value="${r.x}"></label>
        <label>Y <input type="number" step="0.1" data-k="y" value="${r.y}"></label>
        <label>W <input type="number" step="0.1" min="2" data-k="w" value="${r.w}"></label>
        <label>H <input type="number" step="0.1" min="2" data-k="h" value="${r.h}"></label>
      </div>
      <div class="strip-actions">
        <button class="small primary" data-act="edit" title="Open the full-screen editor for this frame (E or double-click)">Edit frame…</button>
        <button class="small" data-act="match" title="Give all frames of this series this size">Match size in series</button>
        <button class="small" data-act="skip">${sel.frame.enabled ? 'Skip' : 'Include'}</button>
        <button class="small danger" data-act="remove" title="Delete key">Remove</button>
      </div>`;
    for (const input of el.querySelectorAll('input')) {
      input.addEventListener('change', () => {
        checkpoint();
        const v = +input.value;
        const k = input.dataset.k;
        const nr = { ...sel.frame.rect, [k]: k === 'w' || k === 'h' ? Math.max(2, v) : v };
        if (k === 'w' || k === 'h') resizeFrame(sel.series, sel.frame, nr);
        else sel.frame.rect = nr;
        emit('change'); emit('frame-edited');
      });
    }
    el.querySelector('[data-act=edit]').addEventListener('click', () => emit('open-editor'));
    el.querySelector('[data-act=match]').addEventListener('click', () => { checkpoint(); matchSize(sel.series, sel.frame); emit('change'); emit('frame-edited'); });
    el.querySelector('[data-act=skip]').addEventListener('click', () => { checkpoint(); sel.frame.enabled = !sel.frame.enabled; emit('change'); });
    el.querySelector('[data-act=remove]').addEventListener('click', removeSelected);
    return el;
  }

  function removeSelected() {
    const s = selected();
    if (!s) return;
    checkpoint();
    s.series.frames.splice(s.index, 1);
    if (!s.series.frames.length) state.series = state.series.filter((x) => x !== s.series);
    const next = s.series.frames[Math.min(s.index, s.series.frames.length - 1)];
    select(next ? s.series : null, next || null);
    emit('change');
    emit('frame-edited');
  }

  on('change', render);
  on('selection', render);
  on('geometry', () => {
    const s = selected();
    if (!s) return;
    for (const input of root.querySelectorAll('.frame-editor input')) input.value = s.frame.rect[input.dataset.k];
  });

  // Keyboard shortcuts.
  window.addEventListener('keydown', (e) => {
    if (e.target.closest('input, select, textarea, dialog')) return;
    const mod = e.metaKey || e.ctrlKey;
    if (mod && e.key.toLowerCase() === 'z') {
      e.preventDefault();
      if (e.shiftKey ? redo() : undo()) toast(e.shiftKey ? 'Redone' : 'Undone');
      return;
    }
    if (mod) return;
    if (e.key === 'a' || e.key === 'A') { setTool('series'); return; }
    if ((e.key === 'e' || e.key === 'E') && selected()) { emit('open-editor'); return; }
    if (e.key === 'v' || e.key === 'V' || e.key === 'Escape' || e.key === 'Enter') { setTool('select'); return; }
    const s = selected();
    if (!s) return;
    if (e.key === 'Delete' || e.key === 'Backspace') { e.preventDefault(); removeSelected(); return; }
    const step = e.shiftKey ? 1 : 0.1;
    const d = { ArrowLeft: [-step, 0], ArrowRight: [step, 0], ArrowUp: [0, -step], ArrowDown: [0, step] }[e.key];
    if (d) {
      e.preventDefault();
      checkpoint();
      if (e.altKey) moveSeries(s.series, d[0], d[1]);
      else moveFrame(s.series, s.frame, d[0], d[1]);
      emit('geometry'); emit('change'); emit('frame-edited');
    } else if (e.key === 's' || e.key === 'S') {
      e.preventDefault();
      checkpoint();
      s.frame.enabled = !s.frame.enabled; emit('change');
    } else if (e.key === 'Tab') {
      e.preventDefault();
      const all = state.series.flatMap((st) => st.frames.map((f) => [st, f]));
      const k = all.findIndex(([, f]) => f === s.frame);
      const nx = all[(k + (e.shiftKey ? all.length - 1 : 1)) % all.length];
      select(nx[0], nx[1]);
      emit('reveal', nx[1].rect);
    }
  });

  hint.innerHTML = HINTS.select;
  render();
}
