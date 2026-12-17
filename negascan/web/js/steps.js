// Step tabs: (Calibration) · Preview · Select · Adjust · Export. Each opens its
// page; a tick shows what is done, and a hint says what to do on the current
// page. Calibration is optional and looks it: no number, a dashed outline.

import { state, on, emit, holderProfile } from './state.js';

const STEPS = [
  ['calibration', 'Calibration', 'Optional: the first preview finds the holder\'s film windows by itself. Here you can correct them by hand, and measure a film profile once per film stock.', true],
  ['preview', 'Preview', 'Load the film holder, pick holder and film, then press Preview: NegaScan finds the frames by itself. The map shows which slit is on screen and which way it runs.'],
  ['select', 'Select', 'Choose how to select, press Start selecting, and mark the frames. Each frame gets its own row, labelled by roll and frame (R01-F05).'],
  ['adjust', 'Adjust', 'One frame at a time: Auto, tone, colour and noise. Rescan at a higher resolution to judge detail and noise.'],
  ['export', 'Export', 'Quality, noise removal, format and names for the roll, with per-frame changes in the table. Export all, one, or compare.'],
];

export function initSteps() {
  const root = document.getElementById('steps');
  let adjusted = false;
  let calibrated = false;
  on('params-changed', () => { adjusted = true; render(); });
  on('calibration-status', (list) => { calibrated = !!list?.length; render(); });

  function done() {
    const frames = state.series.reduce((a, s) => a + s.frames.length, 0);
    return {
      calibration: !!holderProfile().windows?.length || calibrated || !!state.filmProfiles?.length,
      preview: !!state.overview.available, select: frames > 0, adjust: adjusted, export: !!state.exported,
    };
  }

  function render() {
    const d = done();
    let n = 0;
    root.innerHTML = STEPS.map(([k, label, , optional]) => {
      const num = optional ? (d[k] ? '✓' : '⚙') : (d[k] ? '✓' : ++n);
      if (!optional && d[k]) n++;
      return `<button class="step ${optional ? 'optional' : ''} ${d[k] ? 'done' : ''} ${k === state.page ? 'current' : ''}" data-step="${k}" ${optional ? 'title="Optional"' : ''}>
        <span class="num">${num}</span>${label}${optional ? '<span class="opt">optional</span>' : ''}</button>`;
    }).join('<span class="sep">›</span>') + `<span class="step-hint">${STEPS.find(([k]) => k === state.page)[2]}</span>`;
    for (const b of root.querySelectorAll('[data-step]')) b.addEventListener('click', () => emit('goto', b.dataset.step));
  }

  for (const evt of ['overview', 'change', 'exported', 'page', 'holder-profile', 'film-profiles']) on(evt, render);
  render();
}
