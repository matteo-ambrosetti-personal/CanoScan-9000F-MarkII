// Filmstrip under the preview: a live positive thumbnail of every marked
// frame, so a frame that misses the picture is obvious at a glance.

import { state, on, emit, select, selected, seriesNumber, allFrames, frameNo, shortLabel } from './state.js';
import { thumb } from './thumbs.js';

// One frame's thumbnail button (filmstrip, and the Adjust page's mini strip).
export function thumbButton({ series, frame, index }, isSel, onPick) {
  const el = document.createElement('button');
  el.className = 'thumb' + (isSel ? ' sel' : '') + (frame.enabled ? '' : ' off');
  el.style.setProperty('--strip-color', series.color);
  el.title = 'Click to select, double-click to adjust';
  const src = thumb(frame.id);
  const img = src ? `<img src="${src}" alt="">` : `<span class="ph">${state.overview.available ? '…' : ''}</span>`;
  el.innerHTML = `${img}<span class="cap">${shortLabel(series, index)}</span>`;
  el.addEventListener('click', (e) => onPick(e));
  return el;
}

export function initFilmstrip() {
  const root = document.getElementById('filmstrip');

  function render() {
    const items = allFrames();
    root.classList.toggle('hidden', !items.length || state.page === 'preview');
    const sel = selected();
    root.innerHTML = '';
    for (const item of items) {
      const { series, frame } = item;
      root.appendChild(thumbButton(item, sel?.frame === frame, (e) => {
        select(series, frame);
        if (e.detail >= 2) emit('goto', 'adjust'); else emit('reveal', frame.rect);
      }));
    }
  }

  for (const evt of ['change', 'selection', 'thumbs', 'page', 'overview']) on(evt, render);
  render();
}
