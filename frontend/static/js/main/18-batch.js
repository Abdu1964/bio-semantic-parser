// Batch: many papers in one submission, run unattended on the server queue (/api/batch).
// The batch id is kept in localStorage, so its progress shows again after a page reload.

let _batchFiles = [];
let _batchTimer = null;
const _BATCH_KEY = 'bspBatch';

function toggleBatchMode() {
  const row = document.getElementById('batch-row');
  const btn = document.getElementById('batch-toggle');
  const open = row.style.display === 'none';
  row.style.display = open ? '' : 'none';
  btn.classList.toggle('active', open);
}

function onBatchFiles(input) {
  _batchFiles = Array.from(input.files || []);
  document.getElementById('batch-files-name').textContent = _batchFiles.length
    ? `${_batchFiles.length} file(s): ${_batchFiles.map(f => f.name).join(', ')}`
    : 'Add files (optional): choose one or more';
}

async function startBatch() {
  const papers = document.getElementById('batch-input').value.trim();
  if (!papers && !_batchFiles.length) { alert('Enter paper IDs (one per line) or add files.'); return; }
  const fd = new FormData();
  fd.append('papers', papers);
  fd.append('output_format', fmt);
  _batchFiles.forEach(f => fd.append('pdfs', f));
  const btn = document.getElementById('batch-btn');
  btn.disabled = true;
  try {
    const r = await fetch('/api/batch', { method: 'POST', body: fd });
    const d = await r.json();
    if (!r.ok) { alert(d.error || 'Batch not accepted.'); return; }
    localStorage.setItem(_BATCH_KEY, d.batch_id);
    document.getElementById('batch-input').value = '';
    document.getElementById('batch-files').value = '';
    onBatchFiles({ files: [] });
    _pollBatch(d.batch_id);
  } finally {
    btn.disabled = false;
  }
}

async function _pollBatch(batchId) {
  clearTimeout(_batchTimer);
  let d;
  try {
    const r = await fetch(`/api/batch/${encodeURIComponent(batchId)}`);
    d = await r.json();
    if (!r.ok) { localStorage.removeItem(_BATCH_KEY); return; }
  } catch (e) {
    _batchTimer = setTimeout(() => _pollBatch(batchId), 10000);
    return;
  }
  _renderBatch(d);
  if (!d.finished) _batchTimer = setTimeout(() => _pollBatch(batchId), 5000);
}

function _renderBatch(d) {
  const box = document.getElementById('batch-status');
  if (!box) return;
  const c = d.counts || {};
  const colour = { done: 'var(--green)', failed: 'var(--red, #f85149)', running: 'var(--blue)', queued: 'var(--text3)' };
  const rows = (d.jobs || []).map(j => {
    const state = j.status === 'running' ? `running · Layer ${j.layer || 1}/8`
                : j.status === 'queued' ? `queued · #${j.queue_position || '–'}`
                : j.status;
    const open = j.status === 'done' && j.doc_id
      ? `<button class="sources-btn" style="padding:2px 8px;font-size:11px" data-doc="${esc(j.doc_id)}" onclick="openBatchResult(this.dataset.doc)">Open</button>`
      : (j.error ? `<span style="color:var(--text3);font-size:11px" title="${esc(j.error)}">${esc(j.error.slice(0, 60))}</span>` : '');
    return `<div style="display:flex;align-items:center;gap:8px;padding:4px 0;border-bottom:1px solid var(--border);font-size:12px">
        <span style="flex:1;min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap">${esc(j.input)}</span>
        <span style="color:${colour[j.status] || 'var(--text3)'};white-space:nowrap">${esc(state)}</span>${open}</div>`;
  }).join('');
  box.innerHTML = `<div style="font-size:12px;color:var(--text2);margin-bottom:4px">
      Batch ${esc(d.batch_id)} · ${d.papers} paper(s) · ${c.done || 0} done · ${c.running || 0} running ·
      ${c.queued || 0} queued · ${c.failed || 0} failed${d.finished ? ' · finished' : ''}
      ${d.finished ? `<button class="sources-btn" style="padding:2px 8px;font-size:11px;margin-left:6px" onclick="clearBatch()">Clear</button>` : ''}
    </div>${rows}`;
}

function openBatchResult(docId) {
  fetch(`/api/results?doc_id=${encodeURIComponent(docId)}`)
    .then(r => r.json())
    .then(d => { if (d.error) alert('Results not found for ' + docId); else renderOutput(d); })
    .catch(() => alert('Could not load results for ' + docId));
}

function clearBatch() {
  clearTimeout(_batchTimer);
  localStorage.removeItem(_BATCH_KEY);
  document.getElementById('batch-status').innerHTML = '';
}

// A batch submitted before a page reload: show it again.
(function () {
  const id = localStorage.getItem(_BATCH_KEY);
  if (!id) return;
  document.getElementById('batch-row').style.display = '';
  document.getElementById('batch-toggle')?.classList.add('active');
  _pollBatch(id);
})();
