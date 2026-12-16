// The film in the holder: one roll in every slit, or (say a colour strip beside
// a B&W one) a roll per slit, each with its own number, film type and profile.
// Shown on the Preview and Select pages.

import {
  state, emit, holderProfile, slitFilm, twoRolls, setTwoRolls, setSlit, allFrames, seriesWindow, checkpoint,
  filmProfileParams, toast, info,
} from './state.js';
import { api } from './api.js';

const TYPES = [['color_negative', 'Colour negative'], ['bw_negative', 'B&W negative'], ['slide', 'Slide (positive)']];
const SHORT = { color_negative: 'Colour', bw_negative: 'B&W', slide: 'Slide' };

const esc = (s) => String(s ?? '').replace(/[&<>"]/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[c]));

function slitCount() { return Math.max(2, (holderProfile().windows || []).length); }

function profileOptions(win, filmType) {
  const list = (state.filmProfiles || []).filter((p) => !p.data?.film_type || p.data.film_type === filmType);
  const cur = slitFilm(win).filmProfile?.name || '';
  return `<option value="">Auto</option>${list.map((p) => `<option value="${esc(p.name)}" ${p.name === cur ? 'selected' : ''}>${esc(p.name)}</option>`).join('')}`;
}

// ``what``: 'roll' (Select page: roll numbers first) or 'film' (Preview page: film types first).
export function slitsHtml(what = 'film') {
  const multi = state.holderId === '35mm' || (holderProfile().windows || []).length >= 2;
  const toggle = multi ? `<label class="row" title="The slits hold strips of two different rolls, e.g. colour in one and B&amp;W in the other">
      <input type="checkbox" id="fs-two" ${twoRolls() ? 'checked' : ''}> Two rolls in the holder, one per slit
      ${info('Each slit gets its own roll number, film type and film profile; each roll counts its own frames. The scanner map shows which slit is which.')}</label>` : '';
  if (!twoRolls()) {
    const roll = `<label for="fs-roll">Roll</label><input type="text" id="fs-roll" value="${esc(state.roll)}" size="6" spellcheck="false" title="Roll number, used in labels and file names (R01-F05). The lab's number on the film's sticker works well">`;
    const film = `<label for="fs-type">Film</label><select id="fs-type">${TYPES.map(([v, t]) => `<option value="${v}" ${v === state.filmType ? 'selected' : ''}>${t}</option>`).join('')}</select>`;
    return `<div class="form">${what === 'roll' ? roll + film : film + roll}</div>${toggle}`;
  }
  const profiles = (state.filmProfiles || []).length > 0;
  const rows = Array.from({ length: slitCount() }, (_, i) => {
    const f = slitFilm(i);
    return `<tr data-w="${i}"><td class="slit-n">Slit ${i + 1}</td>
      <td><input type="text" data-k="roll" value="${esc(f.roll)}" size="5" spellcheck="false" title="Roll number of the film in slit ${i + 1}"></td>
      <td><select data-k="type">${TYPES.map(([v]) => `<option value="${v}" ${v === f.filmType ? 'selected' : ''}>${SHORT[v]}</option>`).join('')}</select></td>
      ${profiles ? `<td><select data-k="profile" title="Film profile (Calibration page)">${profileOptions(i, f.filmType)}</select></td>` : ''}</tr>`;
  }).join('');
  return `<table class="slits"><thead><tr><th></th><th>Roll</th><th>Film</th>${profiles ? '<th>Profile</th>' : ''}</tr></thead><tbody>${rows}</tbody></table>${toggle}`;
}

// Frames lying in a slit (all frames with one roll in the holder).
function framesIn(win) {
  return allFrames().filter(({ series }) => !twoRolls() || seriesWindow(series) === win);
}

// Change a slit's film type: its frames follow (they are that film).
function setType(win, type) {
  const old = slitFilm(win).filmType;
  if (old === type) return;
  checkpoint();
  const prof = slitFilm(win).filmProfile;
  setSlit(win, { filmType: type, ...(prof?.params?.film_type && prof.params.film_type !== type ? { filmProfile: null } : {}) });
  for (const { frame } of framesIn(win)) {
    const p = frame.params;
    p.film_type = type;
    p.output = type === 'bw_negative' ? 'bw' : 'color';
    if (p.film_profile && !slitFilm(win).filmProfile) Object.assign(p, { film_profile: null, film_base: null, channel_balance: null });
    p.levels_low = null; p.levels_high = null;
  }
  emit('viewmode'); emit('change'); emit('params-changed');
}

// Use a film profile (or Auto: '') for the film in a slit, and for its frames already marked.
export async function useProfileFor(win, name, { askFrames = true } = {}) {
  try {
    const params = name ? await api.get(`/api/film-params/${encodeURIComponent(name)}?holder_id=${encodeURIComponent(state.holderId)}`) : null;
    setSlit(win ?? 0, { filmProfile: name ? { name, params } : null });
    const frames = framesIn(win ?? 0);
    const where = twoRolls() ? ` in slit ${(win ?? 0) + 1}` : '';
    if (frames.length && (!askFrames || confirm(name ? `Use “${name}” for the ${frames.length} marked frame${frames.length === 1 ? '' : 's'}${where} too?` : `Go back to automatic film base for the ${frames.length} marked frame${frames.length === 1 ? '' : 's'}${where}?`))) {
      checkpoint();
      for (const { frame } of frames) {
        if (params) Object.assign(frame.params, filmProfileParams(params));
        else Object.assign(frame.params, { film_profile: null, film_base: null, channel_balance: null, levels_low: null, levels_high: null });
      }
      emit('change'); emit('params-changed');
    }
    if (name) toast(`New frames${where} use “${name}”.`);
    emit('film-slits');
  } catch (e) { toast(e.message, true); }
}

export function bindSlits(root, rerender) {
  const $ = (q) => root.querySelector(q);
  $('#fs-two')?.addEventListener('change', (ev) => {
    checkpoint();
    setTwoRolls(ev.target.checked);
    emit('viewmode'); emit('change'); emit('film-slits');
    rerender();
  });
  $('#fs-roll')?.addEventListener('change', (ev) => { state.roll = ev.target.value.trim() || '01'; emit('change'); emit('film-slits'); });
  $('#fs-type')?.addEventListener('change', (ev) => { setType(0, ev.target.value); emit('film-slits'); rerender(); });
  for (const tr of root.querySelectorAll('table.slits tr[data-w]')) {
    const win = +tr.dataset.w;
    tr.querySelector('[data-k=roll]').addEventListener('change', (ev) => { setSlit(win, { roll: ev.target.value.trim() || String(win + 1).padStart(2, '0') }); emit('change'); emit('film-slits'); });
    tr.querySelector('[data-k=type]').addEventListener('change', (ev) => { setType(win, ev.target.value); emit('film-slits'); rerender(); });
    tr.querySelector('[data-k=profile]')?.addEventListener('change', async (ev) => { await useProfileFor(win, ev.target.value); rerender(); });
  }
}
