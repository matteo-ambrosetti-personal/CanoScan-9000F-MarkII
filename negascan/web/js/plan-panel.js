// Left panel: strips and frames.

import { state, emit, on, select, selected, stripNumber, defaultParams, toast } from './state.js';
import { pitch, setCount, splitStrip, resetOffsets, frameRects, rebase } from './planner.js';
import { api } from './api.js';

const HINTS = {
  select: 'Click a frame to select it. Drag to move (first/last frame re-spaces the strip, <b>Shift</b>+drag moves the whole strip). Drag a corner to resize. Arrow keys nudge.',
  add1: 'Click the centre of the <b>first</b> frame (or drag to draw a custom size).',
  add2: 'Now click the centre of the <b>last</b> frame of this strip.',
  base: 'Drag a small box over clear, unexposed film (between frames) to sample the film base.',
};

export function initPlanPanel() {
  const root = document.getElementById('strips');
  const hint = document.getElementById('tool-hint');
  const tools = document.getElementById('tools');
  const summary = document.getElementById('plan-summary');

  tools.addEventListener('click', (e) => {
    const t = e.target.closest('button')?.dataset.tool;
    if (!t) return;
    setTool(t);
  });

  function setTool(t) {
    state.tool = t;
    state.pendingFirst = null;
    emit('tool');
  }

  on('tool', () => {
    for (const b of tools.querySelectorAll('button')) b.classList.toggle('on', b.dataset.tool === state.tool);
    hint.innerHTML = state.tool === 'add' ? (state.pendingFirst ? HINTS.add2 : HINTS.add1) : HINTS[state.tool] || '';
    emit('change');
  });

  function render() {
    root.innerHTML = '';
    if (!state.strips.length) {
      root.innerHTML = '<div class="empty">No frames planned yet.<br>Use <b>+ Strip</b>: click the first and last frame of a strip, then enter how many shots it holds.</div>';
    }
    const sel = selected();
    for (const strip of state.strips) root.appendChild(stripCard(strip, sel));
    const total = state.strips.reduce((a, s) => a + s.frames.filter((f) => f.enabled).length, 0);
    summary.textContent = `${state.strips.length} strip${state.strips.length === 1 ? '' : 's'}, ${total} frame${total === 1 ? '' : 's'} selected for scanning`;
    emit('plan-summary', total);
  }

  function stripCard(strip, sel) {
    const el = document.createElement('div');
    el.className = 'strip' + (sel?.strip === strip ? ' active' : '');
    el.style.setProperty('--strip-color', strip.color);
    const n = stripNumber(strip);
    el.innerHTML = `
      <div class="strip-head"><span class="dot"></span><span class="name">Strip ${n}</span>
        <button class="small danger" data-act="delete" title="Remove strip">&times;</button></div>
      <div class="strip-row">Shots <input type="number" min="1" max="60" data-f="count" value="${strip.count}">
        <span>pitch <span class="val" data-f="pitch">${pitch(strip).toFixed(2)}</span> mm</span></div>
      <div class="strip-row">Frame <input type="number" step="0.1" min="2" data-f="w" value="${strip.w}"> &times;
        <input type="number" step="0.1" min="2" data-f="h" value="${strip.h}"> mm
        <button class="small" data-act="swap" title="Swap width and height">&#x21c4;</button></div>
      <div class="chips"></div>
      <div class="strip-actions">
        <button class="small" data-act="split" title="Film is cut before the selected frame: make it start a new strip">Split here</button>
        <button class="small" data-act="snap" title="Align frames to the gaps visible in the preview">Snap to gaps</button>
        <button class="small" data-act="even" title="Remove manual adjustments, space frames evenly">Even spacing</button>
        <button class="small" data-act="all">All</button><button class="small" data-act="none">None</button>
      </div>`;
    const chips = el.querySelector('.chips');
    strip.frames.forEach((f, i) => {
      const c = document.createElement('span');
      c.className = 'chip' + (f.enabled ? '' : ' off') + (sel?.strip === strip && sel.index === i ? ' sel' : '');
      c.textContent = `${n}·${i + 1}`;
      c.title = 'Click to select, double-click to include/skip';
      c.addEventListener('click', () => select(strip, i));
      c.addEventListener('dblclick', () => { f.enabled = !f.enabled; emit('change'); });
      chips.appendChild(c);
    });
    el.querySelector('[data-f=count]').addEventListener('change', (e) => {
      setCount(strip, +e.target.value || 1, defaultParams());
      if (state.sel?.stripId === strip.id && state.sel.index >= strip.count) select(strip, strip.count - 1);
      emit('change');
    });
    for (const k of ['w', 'h']) {
      el.querySelector(`[data-f=${k}]`).addEventListener('change', (e) => {
        strip[k] = Math.max(2, +e.target.value || strip[k]);
        emit('change'); emit('frame-edited');
      });
    }
    el.addEventListener('click', async (e) => {
      const act = e.target.closest('button')?.dataset.act;
      if (!act) return;
      if (act === 'delete') {
        state.strips = state.strips.filter((s) => s !== strip);
        if (state.sel?.stripId === strip.id) select(null);
      } else if (act === 'swap') {
        [strip.w, strip.h] = [strip.h, strip.w];
        emit('frame-edited');
      } else if (act === 'split') {
        const s = selected();
        if (!s || s.strip !== strip || s.index === 0) {
          toast('Select the first frame of the new piece (not frame 1), then press Split here.');
          return;
        }
        const tail = splitStrip(strip, s.index, state.strips.length);
        state.strips.splice(state.strips.indexOf(strip) + 1, 0, tail);
        select(tail, 0);
      } else if (act === 'snap') {
        if (!state.overview.available) { toast('Run a preview first.'); return; }
        try {
          const res = await api.snap(frameRects(strip), strip.frames[0].params.film_type);
          rebase(strip, res.rects.map((r) => ({ cx: r.x + r.w / 2, cy: r.y + r.h / 2 })));
          emit('frame-edited');
          toast('Frames aligned to the gaps in the preview.');
        } catch (err) { toast(err.message, true); }
      } else if (act === 'even') {
        resetOffsets(strip);
        emit('frame-edited');
      } else if (act === 'all' || act === 'none') {
        for (const f of strip.frames) f.enabled = act === 'all';
      }
      emit('change');
    });
    return el;
  }

  on('change', render);
  on('selection', render);
  on('geometry', () => {
    for (const card of root.querySelectorAll('.strip')) {
      const strip = state.strips[[...root.children].indexOf(card)];
      if (!strip) continue;
      card.querySelector('[data-f=pitch]').textContent = pitch(strip).toFixed(2);
      card.querySelector('[data-f=w]').value = strip.w;
      card.querySelector('[data-f=h]').value = strip.h;
    }
  });
  on('strip-added', () => {
    render();
    const inputs = root.querySelectorAll('[data-f=count]');
    const last = inputs[inputs.length - 1];
    last?.focus(); last?.select();
    toast('Strip added. Enter the total number of shots in this strip.');
  });

  // Keyboard shortcuts.
  window.addEventListener('keydown', (e) => {
    if (e.target.closest('input, select, textarea, dialog')) return;
    if (e.key === 'a' || e.key === 'A') { setTool('add'); return; }
    if (e.key === 'v' || e.key === 'V') { setTool('select'); return; }
    if (e.key === 'Escape') { setTool('select'); return; }
    const s = selected();
    if (!s) return;
    const step = e.shiftKey ? 1 : 0.1;
    const d = { ArrowLeft: [-step, 0], ArrowRight: [step, 0], ArrowUp: [0, -step], ArrowDown: [0, step] }[e.key];
    if (d) {
      e.preventDefault();
      const { strip, index } = s;
      if (index === 0) { strip.first.cx += d[0]; strip.first.cy += d[1]; if (strip.count === 1) strip.last = { ...strip.first }; }
      else if (index === strip.count - 1) { strip.last.cx += d[0]; strip.last.cy += d[1]; }
      else { strip.frames[index].dx += d[0]; strip.frames[index].dy += d[1]; }
      emit('geometry'); emit('change'); emit('frame-edited');
    } else if (e.key === ' ' ) {
      e.preventDefault();
      s.frame.enabled = !s.frame.enabled; emit('change');
    } else if (e.key === 'Tab') {
      e.preventDefault();
      const all = state.strips.flatMap((st) => st.frames.map((_, i) => [st, i]));
      const k = all.findIndex(([st, i]) => st === s.strip && i === s.index);
      const nx = all[(k + (e.shiftKey ? all.length - 1 : 1)) % all.length];
      select(nx[0], nx[1]);
    }
  });

  hint.innerHTML = HINTS.select;
  render();
}
