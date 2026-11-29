// Step bar: 1 Preview · 2 Mark frames · 3 Adjust · 4 Export, with a hint
// for the current step.

import { state, on, emit } from './state.js';

const STEPS = [
  ['preview', 'Preview', 'Load the film holder (white mat out of the lid), choose holder and film type, then press Preview.'],
  ['mark', 'Mark frames', 'Press + Series, draw a box around the first frame of a strip, then click each next frame. One series per strip.'],
  ['adjust', 'Adjust', 'Pick a frame and press Auto, set which side is up, adjust to taste and copy the settings to the series.'],
  ['export', 'Export', 'In Scan & export choose resolution, format and folder, then scan everything or just the selected frame.'],
];

export function initSteps(actions) {
  const root = document.getElementById('steps');
  let adjusted = false;
  on('params-changed', () => { adjusted = true; render(); });

  function done() {
    const frames = state.series.reduce((a, s) => a + s.frames.length, 0);
    return {
      preview: !!state.overview.available,
      mark: frames > 0,
      adjust: adjusted,
      export: !!state.exported,
    };
  }

  function render() {
    const d = done();
    const current = STEPS.find(([k]) => !d[k])?.[0] || 'export';
    root.innerHTML = STEPS.map(([k, label], i) => `
      <button class="step ${d[k] ? 'done' : ''} ${k === current ? 'current' : ''}" data-step="${k}">
        <span class="num">${d[k] ? '✓' : i + 1}</span>${label}
      </button>`).join('<span class="sep">›</span>') + `<span class="step-hint">${STEPS.find(([k]) => k === current)[2]}</span>`;
    for (const b of root.querySelectorAll('[data-step]')) b.addEventListener('click', () => actions[b.dataset.step]?.());
  }

  for (const evt of ['overview', 'change', 'exported']) on(evt, render);
  render();
  return { refresh: render };
}

export { emit };
