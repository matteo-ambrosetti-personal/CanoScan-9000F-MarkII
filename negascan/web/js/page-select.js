// Select page: choose how to select, then mark frames on the preview.
// The list shows the hierarchy Roll → Segment → Frame, one row per frame.

import {
  state, emit, on, select, selected, seriesNumber, toast, dialog, findSeries, checkpoint, undo, redo, holder, frameNo, frameLabel,
  holderProfile, defaultParams, numbering, autoFrameNo, windowIndexOf, retireSeries, choose, slitFilm, twoRolls, setSlit, rollOf,
} from './state.js';
import { slitsHtml, bindSlits } from './film-slits.js';
import {
  fillBetween, evenOut, matchSize, moveFrame, moveSeries, resizeFrame, common, cx, cy,
  newSeries, newFrame, edgesOnScreen,
} from './planner.js';
import { api } from './api.js';
import { mountScannerMap } from './scanner-map.js';

const MODES = {
  single: ['One at a time', 'Draw a box around the first frame, then click on each next frame: it gets the same size and stays in line.'],
  firstlast: ['First and last', 'Draw a box around the first frame, then click on the last frame of the strip and say how many shots it has: the ones between are placed evenly.'],
  free: ['Free', 'Draw each frame with its own box, any size, anywhere. A click instead of a box repeats the previous size.'],
};
const NORMALS = { top: [0, -1], right: [1, 0], bottom: [0, 1], left: [-1, 0] };

// One segment per piece of film found in the holder's windows (not linked: each
// frame moves and resizes on its own; tick Keep in line / Same size to link them).
function seriesFromPieces(pieces, colorFrom = 0) {
  return pieces.map((pc, i) => {
    const s = newSeries({ colorIndex: colorFrom + i, axis: pc.rects[0].h >= pc.rects[0].w ? 'vertical' : 'horizontal' });
    s.lockAxis = false;
    s.syncSize = false;
    s.reverse = !!state.export.number_reverse;
    s.window = pc.window;
    let proto = null;
    for (const r of pc.rects) {
      const f = newFrame(r, proto?.params || defaultParams(pc.window), proto);
      s.frames.push(f);
      proto = proto || f;
    }
    return s;
  });
}

async function findPieces(only = null) {
  const wins = holderProfile().windows || [];
  const { pieces } = await api.post('/api/find-frames', {
    holder_id: state.holderId, film_type: state.filmType, film_types: wins.map((_, i) => slitFilm(i).filmType),
  });
  return only ? pieces.filter((pc) => only.includes(pc.window)) : pieces;
}

// After a preview, with nothing marked yet: mark the frames found in the holder's
// windows, so the usual case needs no clicking. Returns how many were found.
export async function autoFindFrames() {
  if (!holderProfile().windows?.length || !state.overview.available) return 0;
  if (state.series.some((s) => s.frames.length)) return 0;
  const pieces = await findPieces();
  if (!pieces.length) return 0;
  checkpoint();
  state.series = seriesFromPieces(pieces, state.earlier.length);
  select(state.series[0], state.series[0].frames[0]);
  emit('change');
  return pieces.reduce((a, pc) => a + pc.rects.length, 0);
}

function windowOfSeries(s) {
  const f = s.frames[0];
  return f ? windowIndexOf(f.rect) : (s.window ?? null);
}

// New film in the holder (the next strips of the roll): the segments in those
// windows are taken off the plan but keep their numbers, and the frames of the
// new film, found in the same windows, carry on counting after them.
// ``changed``: per window, whether the last preview saw other film there (null: can't tell).
export async function newFilm({ changed = null, afterPreview = false } = {}) {
  const wins = holderProfile().windows || [];
  const two = wins.length >= 2;
  const num = numbering();
  const hint = changed?.map((c, i) => (c ? i : null)).filter((i) => i !== null) || [];
  const where = hint.length ? hint.map((i) => `slit ${i + 1}`).join(' and ') : '';
  const unsaved = state.series.map((s) => [s, s.frames.filter((f) => f.enabled && !f.saved).length]).filter(([, n]) => n);
  const note = [
    afterPreview ? `The film in ${where || 'the holder'} looks different from the last preview.` : 'Did you put the next strips of this roll in the holder?',
    twoRolls()
      ? 'NegaScan keeps counting each roll: new frames carry on after the ones taken out (next you can give the new film its roll number).'
      : `NegaScan keeps counting: the new frames carry on from frame ${String(num.nextFrame).padStart(2, '0')}, and the frames taken out keep their numbers.`,
    unsaved.length ? `Not saved yet: ${unsaved.map(([s, n]) => `${rangeOf(s)} (${n} frame${n === 1 ? '' : 's'})`).join(', ')}; they can't be scanned once the film is out.` : '',
  ].filter(Boolean).join(' ');
  const pick = two
    ? [[[0], 'New film in slit 1', hint.length === 1 && hint[0] === 0], [[1], 'New film in slit 2', hint.length === 1 && hint[0] === 1],
      [wins.map((_, i) => i), 'In both', hint.length > 1], ['same', 'Same film', afterPreview && !hint.length]]
    : [[wins.map((_, i) => i), 'Yes, new film', true], ['same', 'Same film', false]];
  const r = await choose('New film in the holder?', note, pick);
  if (!r || r === 'same') return false;
  const all = !two || r.length >= wins.length;
  const out = state.series.filter((s) => all || r.includes(windowOfSeries(s)));
  checkpoint();
  retireSeries(out);
  if (twoRolls()) {
    // Same roll (the next strip of it): keep the number, frames carry on. Another roll: its own number.
    const fields = r.map((w) => ({ name: `r${w}`, label: `Roll of the new film in slit ${w + 1}`, value: slitFilm(w).roll }));
    const v = await dialog('Which roll?', fields, 'OK', 'Keep the number if it is the next strip of the same roll: its frames carry on counting. A new number starts that roll from frame 01.');
    if (v) for (const w of r) if (v[`r${w}`]?.trim()) setSlit(w, { roll: v[`r${w}`].trim() });
  }
  let added = [];
  if (wins.length && state.overview.available) {
    try { added = seriesFromPieces(await findPieces(two ? r : null), state.series.length + state.earlier.length); } catch (e) { toast(e.message, true); }
  }
  state.series.push(...added);
  if (added.length) select(added[0], added[0].frames[0]); else select(null);
  emit('change');
  emit('frame-edited');
  const n = added.reduce((a, s) => a + s.frames.length, 0);
  const first = numbering().first.get(added[0]?.id);
  emit('film-slits');
  toast(added.length
    ? `New film: ${n} frame${n === 1 ? '' : 's'} found, numbered from ${String(first).padStart(2, '0')}. Check them on the Select page.`
    : `New film: mark its frames on the Select page; they carry on from frame ${String(numbering().next(slitFilm(r[0] ?? 0).roll).frame).padStart(2, '0')}.`);
  return true;
}

// Frames of a segment as a range, e.g. R01 F07–12.
function rangeOf(s) {
  const num = numbering();
  const a = num.first.get(s.id) ?? 1, b = a + Math.max(1, s.frames.length) - 1;
  return `R${rollOf(s)} F${String(a).padStart(2, '0')}–${String(b).padStart(2, '0')}`;
}

export function initSelectPage(view) {
  const root = document.getElementById('side-select');

  // Arrow showing where the top of the picture is, as seen in the (possibly turned) view.
  function arrow(up) {
    const [u, v] = view.rot(...NORMALS[up || 'top']);
    if (Math.abs(u) > Math.abs(v)) return u > 0 ? '▶' : '◀';
    return v > 0 ? '▼' : '▲';
  }

  function setTool(t, seriesId = null) {
    state.tool = t;
    state.addingTo = t === 'series' ? seriesId : null;
    emit('tool');
  }

  function render() {
    const sel = selected();
    const total = state.series.reduce((a, s) => a + s.frames.length, 0);
    const included = state.series.reduce((a, s) => a + s.frames.filter((f) => f.enabled).length, 0);
    const adding = state.tool === 'series';
    root.innerHTML = `
      <section>
        <div class="title">Film in the holder <span class="muted">${total} frame${total === 1 ? '' : 's'}, ${included} included</span></div>
        <div id="sl-slits">${slitsHtml('roll')}</div>
        ${earlierLine()}
        <div class="row"><button class="small" id="sl-newfilm" title="You took strips out and put the next strips of this roll in: frames carry on counting">New film in the holder…</button></div>
      </section>
      <section>
        <div class="title">How to select</div>
        <div class="seg scope" id="sl-modes">${Object.entries(MODES).map(([k, [t]]) => `<button data-m="${k}" class="${state.selectMode === k ? 'on' : ''}">${t}</button>`).join('')}</div>
        <div class="muted">${MODES[state.selectMode][1]}</div>
        <div class="row">
          ${adding
            ? `<button class="primary" id="sl-done">Done (Enter)</button><button id="sl-newseg" title="The film is cut here: the next frame starts a new segment">New segment</button>`
            : `<button class="primary" id="sl-start">Start selecting (A)</button>`}
        </div>
        ${adding ? `<div class="hint-live">${hintText()}</div>` : ''}
        ${holderProfile().windows?.length ? `<div class="row"><button id="sl-find" title="Find the frames on the film in each of the holder's windows, from the gaps between the pictures">Find frames in the windows</button></div>` : ''}
        ${stripChooser()}
        ${holderProfile().windows?.length ? '<div id="sl-map"></div>' : ''}
      </section>
      <section class="tree">
        <div class="title">${twoRolls() ? [...new Set(state.series.map(rollOf))].map((r) => `R${esc(r)}`).join(' + ') || `R${esc(state.roll)}` : `R${esc(state.roll)}`} · ${state.series.length} segment${state.series.length === 1 ? '' : 's'}
          ${state.series.length > 1 ? `<button class="link" id="sl-fold">${state.series.every((s) => s.collapsed) ? 'Expand all' : 'Collapse all'}</button>` : ''}</div>
        ${state.series.length ? '' : '<div class="empty">No frames yet. Choose how to select and press <b>Start selecting</b>.</div>'}
        <div id="sl-segments"></div>
      </section>`;
    const segs = root.querySelector('#sl-segments');
    for (const s of state.series) segs.appendChild(segment(s, sel));
    const $ = (q) => root.querySelector(q);
    mountScannerMap($('#sl-map'), view, { compact: true });
    renderCard();
    bindSlits($('#sl-slits'), render);
    for (const b of root.querySelectorAll('#sl-modes [data-m]')) {
      b.addEventListener('click', () => { state.selectMode = b.dataset.m; if (state.tool === 'series') setTool('series'); render(); });
    }
    $('#sl-start')?.addEventListener('click', () => {
      if (!state.overview.available) toast('Tip: run a preview first (Preview page) so you can see the film.');
      setTool('series');
    });
    $('#sl-done')?.addEventListener('click', () => setTool('select'));
    $('#sl-find')?.addEventListener('click', findFrames);
    $('#sl-newfilm').addEventListener('click', () => newFilm());
    $('#sl-reset-count')?.addEventListener('click', () => {
      if (!confirm('Forget the segments taken out of the holder? Numbering starts again from 1 (numbers you typed stay).')) return;
      checkpoint();
      state.earlier = [];
      for (const s of state.series) { delete s.no; delete s.start; }
      emit('change');
    });
    for (const b of root.querySelectorAll('#sl-focus [data-w]')) {
      b.addEventListener('click', () => { state.windowFocus = b.dataset.w === 'all' ? 'all' : +b.dataset.w; render(); emit('geometry'); });
    }
    $('#sl-fold')?.addEventListener('click', () => {
      const fold = !state.series.every((s) => s.collapsed);
      for (const s of state.series) s.collapsed = fold;
      render();
    });
    $('#sl-newseg')?.addEventListener('click', () => { state.addingTo = null; emit('tool'); toast('The next frame starts a new segment.'); });
    const selRow = root.querySelector('.frow.sel');
    if (selRow && root.dataset.scrollTo === selRow.dataset.id) selRow.scrollIntoView({ block: 'nearest' });
  }

  // Segments already taken out of the holder: the counter carries on after them.
  function earlierLine() {
    if (!state.earlier.length) return '';
    const shown = state.earlier.map((e) => `R${e.roll ?? state.roll} F${String(e.first).padStart(2, '0')}–${String(e.last).padStart(2, '0')}${e.count && e.saved < e.count ? ` (${e.saved}/${e.count} saved)` : ''}`).join(', ');
    const num = numbering();
    const rolls = twoRolls() ? [...new Set(state.slits.map((x) => x.roll))] : [state.roll];
    const next = rolls.map((r) => `${rolls.length > 1 ? `R${r} ` : ''}F${String(num.next(r).frame).padStart(2, '0')}`).join(', ');
    return `<div class="row earlier"><span class="muted">Taken out: ${esc(shown)} · next ${esc(next)}</span>
      <button class="link" id="sl-reset-count" title="Forget the segments taken out: numbering starts again from 1">Reset counter</button></div>`;
  }

  // 35mm holder: show one film slit at a time (or both), magnified.
  function stripChooser() {
    const wins = holderProfile().windows || [];
    if (state.holderId !== '35mm' || wins.length < 2) return '';
    const f = state.windowFocus ?? 0;
    const opts = [[0, 'Slit 1'], [1, 'Slit 2'], ['all', 'Both']];
    return `<div class="title sub">Show</div><div class="seg scope" id="sl-focus">${opts.map(([v, t]) => `<button data-w="${v}" class="${String(f) === String(v) ? 'on' : ''}">${t}</button>`).join('')}</div>`;
  }

  // The window (film slit) a frame lies in, for the 35mm holder.
  function windowOf(frame) {
    const i = windowIndexOf(frame.rect);
    return i !== null && i < 2 ? i : null;
  }

  function hintText() {
    const s = state.addingTo && findSeries(state.addingTo);
    const n = s?.frames.length || 0;
    if (state.selectMode === 'firstlast') return n === 0 ? 'Draw a box around the <b>first</b> frame.' : 'Now click on the <b>last</b> frame of this strip.';
    if (state.selectMode === 'free') return 'Draw a box around each frame. <b>Enter</b> when done.';
    return n === 0 ? 'Draw a box around the <b>first</b> frame (or click its centre for the holder size).' : `Click on frame <b>${n + 1}</b>. <b>Enter</b> when the strip is done.`;
  }

  function segment(series, sel) {
    const n = seriesNumber(series);
    const el = document.createElement('div');
    el.className = 'segment' + (sel?.series === series ? ' active' : '') + (series.collapsed ? ' collapsed' : '');
    el.style.setProperty('--strip-color', series.color);
    const upAll = common(series, (f) => f.up);
    const mirrorAll = common(series, (f) => !!f.mirror);
    const inc = series.frames.filter((f) => f.enabled).length;
    const head = `
      <div class="strip-head"><button class="fold" data-act="fold" title="${series.collapsed ? 'Show' : 'Hide'} this segment's settings and frames">${series.collapsed ? '▸' : '▾'}</button><span class="dot"></span><span class="name">Segment ${n}${twoRolls() ? ` · R${esc(rollOf(series))}` : ''}</span>
        <span class="muted">${series.frames.length} frame${series.frames.length === 1 ? '' : 's'}${inc < series.frames.length ? `, ${inc} included` : ''}</span>
        <button class="small danger" data-act="delete" title="Remove this segment">&times;</button></div>`;
    if (series.collapsed) {
      el.innerHTML = head;
      el.querySelector('[data-act=fold]').addEventListener('click', () => { series.collapsed = false; render(); });
      el.querySelector('[data-act=delete]').addEventListener('click', () => action('delete', series));
      el.querySelector('.strip-head').addEventListener('click', (e) => {
        if (e.target.closest('button')) return;
        series.collapsed = false; select(series, series.frames[0]);
      });
      return el;
    }
    el.innerHTML = head + `
      <div class="opt-row">
        <label title="New and moved frames stay in line with the strip"><input type="checkbox" data-f="lock" ${series.lockAxis ? 'checked' : ''}> Keep in line</label>
        <label title="Resizing one frame resizes all frames of this segment"><input type="checkbox" data-f="sync" ${series.syncSize ? 'checked' : ''}> Same size</label>
        <label title="All frames: film loaded the wrong way round"><input type="checkbox" data-f="mirror" ${mirrorAll ? 'checked' : ''}> Mirror</label>
      </div>
      <div class="opt-row"><span class="muted">Top of all pictures</span>
        <div class="seg mini">${edgesOnScreen(view.rotation).map((u) => `<button data-up="${u}" class="${upAll === u ? 'on' : ''}">${arrow(u)}</button>`).join('')}</div></div>
      ${numberRow(series)}
      <div class="strip-actions">
        <button class="small" data-act="add" title="Add frames to this segment">+ Frames</button>
        <button class="small" data-act="fill" title="Place evenly spaced frames between the first and the last">Fill between…</button>
        <button class="small" data-act="even">Even spacing</button>
        <button class="small" data-act="snap" title="Line the frames up with the clear film between them">Snap to gaps</button>
      </div>
      <div class="frows"></div>`;
    const rows = el.querySelector('.frows');
    const order = series.frames.map((f, i) => i);
    if (series.reverse) order.reverse(); // listed by number
    for (const i of order) rows.appendChild(frameRow(series, series.frames[i], i, sel));
    const box = el.querySelector('[data-f=mirror]');
    box.indeterminate = mirrorAll === null;
    box.addEventListener('change', (e) => { checkpoint(); for (const f of series.frames) f.mirror = e.target.checked; series.mirror = e.target.checked; changed(); });
    el.querySelector('[data-f=lock]').addEventListener('change', (e) => { checkpoint(); series.lockAxis = e.target.checked; emit('change'); });
    el.querySelector('[data-f=sync]').addEventListener('change', (e) => {
      checkpoint();
      series.syncSize = e.target.checked;
      if (series.syncSize) matchSize(series, selected()?.series === series ? selected().frame : series.frames[0]);
      changed();
    });
    for (const b of el.querySelectorAll('.opt-row [data-up]')) {
      b.addEventListener('click', () => { checkpoint(); series.up = b.dataset.up; for (const f of series.frames) f.up = b.dataset.up; changed(); });
    }
    for (const b of el.querySelectorAll('[data-rev]')) {
      b.addEventListener('click', () => {
        const rev = b.dataset.rev === '1';
        if (!!series.reverse === rev) return;
        checkpoint();
        series.reverse = rev;
        state.export.number_reverse = rev; // new segments follow the last choice
        changed();
      });
    }
    el.querySelector('[data-k=start]')?.addEventListener('change', (e) => {
      checkpoint();
      const v = parseInt(e.target.value, 10);
      if (Number.isFinite(v) && v >= 0) series.start = v; else delete series.start;
      changed();
    });
    el.querySelector('.strip-actions').addEventListener('click', (e) => action(e.target.closest('button')?.dataset.act, series));
    el.querySelector('[data-act=delete]').addEventListener('click', () => action('delete', series));
    el.querySelector('[data-act=fold]').addEventListener('click', () => { series.collapsed = true; render(); });
    return el;
  }

  // Which way the frame numbers rise along a segment (as seen on screen), and its first number.
  function numberRow(series) {
    const n = series.frames.length;
    if (!n) return '';
    const a = series.frames[0].rect, b = series.frames[n - 1].rect;
    const [u, v] = n > 1 ? view.rot(cx(b) - cx(a), cy(b) - cy(a)) : view.rot(...(series.axis === 'horizontal' ? [1, 0] : [0, 1]));
    const fwd = Math.abs(u) > Math.abs(v) ? (u > 0 ? '▶' : '◀') : (v > 0 ? '▼' : '▲');
    const back = { '▶': '◀', '◀': '▶', '▼': '▲', '▲': '▼' }[fwd];
    const first = numbering().first.get(series.id);
    return `<div class="opt-row"><span class="muted" title="Which way the frame numbers rise along this segment, as seen on screen">Numbers rise</span>
      <div class="seg mini">${[['0', fwd], ['1', back]].map(([r, t]) => `<button data-rev="${r}" class="${String(+!!series.reverse) === r ? 'on' : ''}" title="${r === '1' ? 'From the other end' : 'In the order the frames were marked'}">${t}</button>`).join('')}</div>
      <label class="row" title="Number of this segment's first frame (empty: carry on from the segment before)">from <input class="fno" data-k="start" value="${Number.isFinite(series.start) ? series.start : ''}" placeholder="${String(first).padStart(2, '0')}" inputmode="numeric"></label></div>`;
  }

  async function findFrames() {
    if (!state.overview.available) return toast('Run a preview first (Preview page).');
    const n = state.series.reduce((a, s) => a + s.frames.length, 0);
    if (n && !confirm(`Replace the ${n} marked frame${n === 1 ? '' : 's'} with the frames found in the windows?`)) return;
    try {
      const pieces = await findPieces();
      if (!pieces.length) return toast('No frames found in the windows. Is the film in the holder, and the preview up to date?', true);
      checkpoint();
      state.series = seriesFromPieces(pieces, state.earlier.length);
      state.tool = 'select';
      emit('tool');
      select(state.series[0], state.series[0].frames[0]);
      emit('change');
      const total = pieces.reduce((a, p) => a + p.rects.length, 0);
      toast(`Found ${total} frame${total === 1 ? '' : 's'} in ${pieces.length} segment${pieces.length === 1 ? '' : 's'}. Untick the ones you don't want.`);
    } catch (e) { toast(e.message, true); }
  }

  function frameRow(series, f, i, sel) {
    const row = document.createElement('div');
    row.className = 'frow' + (sel?.frame === f ? ' sel' : '') + (f.enabled ? '' : ' off');
    row.dataset.id = f.id;
    const r = f.rect;
    row.innerHTML = `
      <div class="frow-main">
        <input type="checkbox" data-k="enabled" ${f.enabled ? 'checked' : ''} title="Include this frame">
        <span class="fid">R${esc(rollOf(series))}-F</span><input class="fno" data-k="number" value="${esc(frameNo(f, i, series))}" title="Frame number (as printed on the film, e.g. 12A)">
        ${upArrows(f.up)}
        <button class="small" data-act="adjust" title="Adjust this frame">Adjust</button>
        <button class="small danger" data-act="remove" title="Remove this frame">&times;</button>
      </div>`;
    row.addEventListener('click', (e) => {
      if (e.target.closest('input, button')) return;
      select(series, f); emit('reveal', f.rect);
    });
    row.querySelector('[data-k=enabled]').addEventListener('change', (e) => { checkpoint(); f.enabled = e.target.checked; emit('change'); });
    row.querySelector('[data-k=number]').addEventListener('change', (e) => {
      checkpoint();
      const v = e.target.value.trim();
      f.number = v === autoFrameNo(series, i) ? '' : v;
      emit('change');
    });
    wireUp(row, f);
    row.querySelector('[data-act=adjust]').addEventListener('click', () => { select(series, f); emit('goto', 'adjust'); });
    row.querySelector('[data-act=remove]').addEventListener('click', () => removeFrame(series, f));
    return row;
  }

  function changed() { emit('change'); emit('frame-edited'); }

  // Top of the picture: four arrows (as seen on screen), the current one lit.
  function upArrows(up) {
    return `<div class="seg mini ups" title="Which edge is the top of the picture">${edgesOnScreen(view.rotation).map((u) =>
      `<button data-up="${u}" class="${(up || 'top') === u ? 'on' : ''}">${arrow(u)}</button>`).join('')}</div>`;
  }

  function wireUp(el, f) {
    for (const b of el.querySelectorAll('.ups [data-up]')) {
      b.addEventListener('click', (e) => { e.stopPropagation(); checkpoint(); f.up = b.dataset.up; changed(); });
    }
  }

  // The selected frame's details, floating on the preview: size, position, top, include.
  function renderCard() {
    const card = document.getElementById('frame-card');
    if (!card) return;
    const s = selected();
    if (state.page !== 'select' || !s) { card.classList.add('hidden'); return; }
    const { series, frame: f, index } = s;
    const r = f.rect;
    card.classList.remove('hidden');
    card.innerHTML = `
      <div class="fc-head"><b>${esc(frameLabel(series, index))}</b>
        <label class="row"><input type="checkbox" data-k="enabled" ${f.enabled ? 'checked' : ''}> Include</label>
        <button class="small" data-act="close" title="Hide (select no frame)">×</button></div>
      <div class="fc-grid">
        <label>W <input type="number" step="0.1" min="2" data-k="w" value="${r.w}"></label>
        <label>H <input type="number" step="0.1" min="2" data-k="h" value="${r.h}"></label>
        <label>X <input type="number" step="0.1" data-k="x" value="${r.x}"></label>
        <label>Y <input type="number" step="0.1" data-k="y" value="${r.y}"></label>
      </div>
      <div class="row"><span class="muted">Top</span>${upArrows(f.up)}<button class="small" data-act="adjust">Adjust</button></div>`;
    card.querySelector('[data-k=enabled]').addEventListener('change', (e) => { checkpoint(); f.enabled = e.target.checked; emit('change'); });
    card.querySelector('[data-act=close]').addEventListener('click', () => select(null));
    card.querySelector('[data-act=adjust]').addEventListener('click', () => emit('goto', 'adjust'));
    wireUp(card, f);
    for (const k of ['w', 'h', 'x', 'y']) {
      card.querySelector(`[data-k=${k}]`).addEventListener('change', (e) => {
        checkpoint();
        const v = +e.target.value;
        if (k === 'w' || k === 'h') {
          // Resize around the centre so the frame stays where it is.
          const nr = { ...f.rect, [k]: Math.max(2, v) };
          nr.x = cx(f.rect) - nr.w / 2;
          nr.y = cy(f.rect) - nr.h / 2;
          resizeFrame(series, f, nr);
        } else f.rect = { ...f.rect, [k]: v };
        changed();
      });
    }
  }

  async function action(act, series) {
    if (!act) return;
    if (act === 'delete') {
      if (series.frames.length > 1 && !confirm(`Remove Segment ${seriesNumber(series)} and its ${series.frames.length} frames?`)) return;
      checkpoint();
      state.series = state.series.filter((s) => s !== series);
      if (state.sel?.seriesId === series.id) select(null);
    } else if (act === 'add') {
      setTool('series', series.id);
      return;
    } else if (act === 'fill') {
      await fill(series);
    } else if (act === 'even') {
      checkpoint();
      if (!evenOut(series)) return toast('Needs at least three frames.');
    } else if (act === 'snap') {
      if (!state.overview.available) return toast('Run a preview first.');
      if (series.frames.length < 2) return toast('Needs at least two frames.');
      try {
        const res = await api.snap(series.frames.map((f) => f.rect), series.frames[0].params.film_type);
        checkpoint();
        res.rects.forEach((r, i) => { series.frames[i].rect = { ...series.frames[i].rect, x: r.x, y: r.y }; });
        toast('Frames lined up with the gaps in the preview.');
      } catch (err) { return toast(err.message, true); }
    }
    changed();
  }

  async function fill(series) {
    if (series.frames.length < 2) return toast('Mark the first and the last frame of the strip first.');
    const r = await dialog('Fill between first and last', [
      { name: 'n', label: 'Number of shots in this strip (first and last included)', value: Math.max(series.frames.length, holder()?.default_count || 6), type: 'number', min: 2, max: 60 },
    ], 'Fill', 'The frames between are spaced evenly, with the size of the first frame.');
    if (!r) return false;
    checkpoint();
    fillBetween(series, +r.n || series.frames.length);
    changed();
    return true;
  }

  function removeFrame(series, f) {
    checkpoint();
    const i = series.frames.indexOf(f);
    series.frames.splice(i, 1);
    if (!series.frames.length) state.series = state.series.filter((x) => x !== series);
    const next = series.frames[Math.min(i, series.frames.length - 1)];
    select(next ? series : null, next || null);
    changed();
  }

  // "First and last": after the last frame, ask for the count and fill.
  on('frame-added', async (series) => {
    render();
    if (state.selectMode === 'firstlast' && series.frames.length === 2) {
      await fill(series);
      state.addingTo = null; // the next box starts a new segment
      emit('tool');
    }
  });

  on('change', render);
  on('page', (p) => { if (p === 'select') render(); });
  on('selection', () => {
    const s = selected();
    if (s?.series.collapsed) s.series.collapsed = false; // show the frame picked on the canvas
    if (s && state.windowFocus !== 'all') {
      // Picked in the list or the filmstrip: show the slit it is in.
      const i = windowOf(s.frame);
      if (i !== null && i !== (state.windowFocus ?? 0)) state.windowFocus = i;
    }
    root.dataset.scrollTo = state.sel?.frameId || '';
    render();
  });
  on('tool', render);
  on('holder-profile', () => { if (state.page === 'select') render(); });
  on('film-profiles', () => { if (state.page === 'select') render(); });
  on('geometry', () => {
    const s = selected();
    const card = document.getElementById('frame-card');
    if (!s || !card || card.classList.contains('hidden')) return;
    for (const k of ['w', 'h', 'x', 'y']) {
      const inp = card.querySelector(`[data-k=${k}]`);
      if (inp && document.activeElement !== inp) inp.value = s.frame.rect[k];
    }
  });
  on('page', (p) => { if (p !== 'select') renderCard(); });

  // Keyboard shortcuts (Select page).
  window.addEventListener('keydown', (e) => {
    if (state.page !== 'select' || e.target.closest('input, select, textarea, dialog')) return;
    const mod = e.metaKey || e.ctrlKey;
    if (mod && e.key.toLowerCase() === 'z') {
      e.preventDefault();
      if (e.shiftKey ? redo() : undo()) toast(e.shiftKey ? 'Redone' : 'Undone');
      return;
    }
    if (mod) return;
    if (e.key === 'a' || e.key === 'A') { setTool('series'); return; }
    if (e.key === 'Escape' || e.key === 'Enter') { setTool('select'); return; }
    const s = selected();
    if (!s) return;
    if (e.key === 'e' || e.key === 'E') { emit('goto', 'adjust'); return; }
    if (e.key === 'Delete' || e.key === 'Backspace') { e.preventDefault(); removeFrame(s.series, s.frame); return; }
    const step = e.shiftKey ? 1 : 0.1;
    const d = { ArrowLeft: [-step, 0], ArrowRight: [step, 0], ArrowUp: [0, -step], ArrowDown: [0, step] }[e.key];
    if (d) {
      e.preventDefault();
      checkpoint();
      const [mx, my] = view.screenDeltaToMM(d[0], d[1]);
      if (e.altKey) moveSeries(s.series, mx, my); else moveFrame(s.series, s.frame, mx, my);
      emit('geometry'); changed();
    } else if (e.key === 's' || e.key === 'S') {
      checkpoint(); s.frame.enabled = !s.frame.enabled; emit('change');
    } else if (e.key === 'Tab') {
      e.preventDefault();
      const all = state.series.flatMap((st) => st.frames.map((f) => [st, f]));
      const k = all.findIndex(([, f]) => f === s.frame);
      const nx = all[(k + (e.shiftKey ? all.length - 1 : 1)) % all.length];
      select(nx[0], nx[1]);
      emit('reveal', nx[1].rect);
    }
  });

  render();
  return { render, label: frameLabel };
}

function esc(s) { return String(s ?? '').replace(/&/g, '&amp;').replace(/"/g, '&quot;').replace(/</g, '&lt;'); }
