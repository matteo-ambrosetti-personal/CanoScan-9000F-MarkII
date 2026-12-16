// Thin wrappers around the NegaScan REST API.

async function request(method, url, body) {
  const opts = { method, headers: {} };
  if (body !== undefined) {
    opts.headers['Content-Type'] = 'application/json';
    opts.body = JSON.stringify(body);
  }
  const res = await fetch(url, opts);
  if (!res.ok) {
    let msg = `${res.status} ${res.statusText}`;
    try {
      const j = await res.json();
      if (j.detail) msg = typeof j.detail === 'string' ? j.detail : JSON.stringify(j.detail);
    } catch { /* not json */ }
    throw new Error(msg);
  }
  const ct = res.headers.get('content-type') || '';
  return ct.includes('application/json') ? res.json() : res;
}

export const api = {
  get: (url) => request('GET', url),
  post: (url, body) => request('POST', url, body),
  put: (url, body) => request('PUT', url, body),
  config: () => request('GET', '/api/config'),
  devices: () => request('GET', '/api/devices'),
  capabilities: (device) => request('GET', `/api/capabilities?device=${encodeURIComponent(device)}`),
  preview: (body) => request('POST', '/api/preview', body),
  framePreview: (body) => request('POST', '/api/frame-preview', body),
  overview: () => request('GET', '/api/overview'),
  overviewUrl: (mode, stamp) => `/api/overview.jpg?mode=${mode}&t=${stamp}`,
  render: (body) => request('POST', '/api/render', body),
  analyze: (body) => request('POST', '/api/analyze', body),
  snap: (rects, filmType) => request('POST', `/api/snap?film_type=${filmType}`, { rects }),
  createJob: (body) => request('POST', '/api/jobs', body),
  job: (id) => request('GET', `/api/jobs/${id}`),
  cancelJob: (id) => request('POST', `/api/jobs/${id}/cancel`),
  thumbUrl: (jobId, frameId) => `/api/jobs/${jobId}/thumb/${encodeURIComponent(frameId)}`,
  list: (kind) => request('GET', `/api/${kind}`),
  load: (kind, name) => request('GET', `/api/${kind}/${encodeURIComponent(name)}`),
  save: (kind, name, data) => request('PUT', `/api/${kind}/${encodeURIComponent(name)}`, data),
  del: (kind, name) => request('DELETE', `/api/${kind}/${encodeURIComponent(name)}`),
  filename: (template, fields) => request('POST', '/api/filename', { template, fields }),
};

// Native helpers, present only inside the NegaScan Mac app (pywebview).
let bridgeReady = !!window.pywebview?.api;
window.addEventListener('pywebviewready', () => { bridgeReady = true; window.dispatchEvent(new Event('negascan-desktop')); });
export const desktop = {
  get available() { return bridgeReady && !!window.pywebview?.api; },
  pickFolder: (start) => window.pywebview.api.pick_folder(start || ''),
  reveal: (path) => window.pywebview.api.reveal(path),
};

// Follow a job with server-sent events. Resolves with the final job state.
export function watchJob(id, onUpdate) {
  return new Promise((resolve) => {
    const es = new EventSource(`/api/jobs/${id}/events`);
    es.onmessage = (ev) => {
      const job = JSON.parse(ev.data);
      onUpdate?.(job);
      if (['done', 'error', 'cancelled'].includes(job.status)) {
        es.close();
        resolve(job);
      }
    };
    es.onerror = async () => {
      // Connection dropped: fall back to a single poll.
      es.close();
      try {
        const job = await api.job(id);
        if (['done', 'error', 'cancelled'].includes(job.status)) { onUpdate?.(job); resolve(job); }
        else setTimeout(() => watchJob(id, onUpdate).then(resolve), 800);
      } catch (e) {
        resolve({ status: 'error', error: e.message });
      }
    };
  });
}
