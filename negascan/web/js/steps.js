// Step tabs: Preview · Select · Adjust · Export. Each opens its page; a tick
// shows what is done, and a hint says what to do on the current page.

import { state, on, emit } from './state.js';

const STEPS = [
  ['preview', 'Preview', 'Load the film holder, pick holder and film, then press Preview. Set up each holder once (its film windows and the calibration).'],
  ['select', 'Select', 'Choose how to select, press Start selecting, and mark the frames. Each frame gets its own row: Roll → Segment → Frame.'],
  ['adjust', 'Adjust', 'One frame at a time: Auto, tone, colour and noise. Rescan at a higher resolution to judge detail and noise.'],
  ['export', 'Export', 'Quality, resolution, format and names for the roll, with per-frame changes in the table. Export all, one, or compare qualities.'],
];

export function initSteps() {
  const root = document.getElementById('steps');
  let adjusted = false;
  on('params-changed', () => { adjusted = true; render(); });

  function done() {
    const frames = state.series.reduce((a, s) => a + s.frames.length, 0);
    return { preview: !!state.overview.available, select: frames > 0, adjust: adjusted, export: !!state.exported };
  }

  function render() {
    const d = done();
    root.innerHTML = STEPS.map(([k, label], i) => `
      <button class="step ${d[k] ? 'done' : ''} ${k === state.page ? 'current' : ''}" data-step="${k}">
        <span class="num">${d[k] ? '✓' : i + 1}</span>${label}
      </button>`).join('<span class="sep">›</span>') + `<span class="step-hint">${STEPS.find(([k]) => k === state.page)[2]}</span>`;
    for (const b of root.querySelectorAll('[data-step]')) b.addEventListener('click', () => emit('goto', b.dataset.step));
  }

  for (const evt of ['overview', 'change', 'exported', 'page']) on(evt, render);
  render();
}
