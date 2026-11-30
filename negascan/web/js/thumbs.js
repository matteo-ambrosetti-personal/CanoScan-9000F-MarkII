// Small positive thumbnails of frames, rendered one at a time and cached.
// Shared by the filmstrip and the Export table.

import { state, on, emit, allFrames } from './state.js';
import { effectiveParams } from './planner.js';
import { api } from './api.js';

const cache = new Map(); // frame id -> { key, src }
let queue = [];
let running = false;
let timer = null;

const keyOf = (series, frame) => JSON.stringify([state.overview.stamp, frame.rect, effectiveParams(series, frame)]);

export function thumb(frameId) {
  return cache.get(frameId)?.src || '';
}

export function refreshThumbs() {
  clearTimeout(timer);
  timer = setTimeout(() => {
    if (!state.overview.available) return;
    queue = allFrames().filter(({ series, frame }) => cache.get(frame.id)?.key !== keyOf(series, frame));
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
    emit('thumbs');
  }
  running = false;
}

for (const evt of ['change', 'frame-edited', 'params-changed', 'overview']) on(evt, refreshThumbs);
