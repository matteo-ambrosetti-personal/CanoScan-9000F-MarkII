// Filmstrip under the preview: a live positive thumbnail of every marked
// frame, so a frame that misses the picture is obvious at a glance.

import { state, on, emit, select, selected, seriesNumber, allFrames } from './state.js';
import { effectiveParams } from './planner.js';
import { api } from './api.js';

export function initFilmstrip() {
  const root = document.getElementById('filmstrip');
  const cache = new Map(); // frame id -> { key, src }
  let queue = [];
  let running = false;
  let timer = null;

  const keyOf = (series, frame) => JSON.stringify([state.overview.stamp, frame.rect, effectiveParams(series, frame)]);

  function render() {
    const items = allFrames();
    root.classList.toggle('hidden', !items.length);
    const sel = selected();
    root.innerHTML = '';
    for (const { series, frame, index } of items) {
      const el = document.createElement('button');
      el.className = 'thumb' + (sel?.frame === frame ? ' sel' : '') + (frame.enabled ? '' : ' off');
      el.style.setProperty('--strip-color', series.color);
      el.title = frame.enabled ? 'Click to select, double-click to edit' : 'Skipped (not scanned with "All included")';
      const c = cache.get(frame.id);
      const img = c?.src ? `<img src="${c.src}" alt="">` : `<span class="ph">${state.overview.available ? '…' : ''}</span>`;
      el.innerHTML = `${img}<span class="cap">${seriesNumber(series)}·${index + 1}</span>`;
      // The strip is redrawn on selection, so count clicks instead of using dblclick.
      el.addEventListener('click', (e) => {
        select(series, frame);
        if (e.detail >= 2) emit('open-editor'); else emit('reveal', frame.rect);
      });
      root.appendChild(el);
    }
  }

  // Re-render the thumbnails whose frame or settings changed, one at a time.
  function refresh() {
    clearTimeout(timer);
    timer = setTimeout(() => {
      if (!state.overview.available) { render(); return; }
      queue = allFrames().filter(({ series, frame }) => cache.get(frame.id)?.key !== keyOf(series, frame));
      render();
      pump();
    }, 250);
  }

  async function pump() {
    if (running) return;
    running = true;
    while (queue.length) {
      const { series, frame } = queue.shift();
      const key = keyOf(series, frame);
      try {
        const res = await api.render({ rect: frame.rect, params: effectiveParams(series, frame), frame_id: frame.id, max_px: 200, histogram: false });
        cache.set(frame.id, { key, src: res.image });
      } catch {
        cache.set(frame.id, { key, src: '' });
      }
      render();
    }
    running = false;
  }

  for (const evt of ['change', 'frame-edited', 'params-changed', 'overview']) on(evt, refresh);
  on('selection', render);
  render();
}
