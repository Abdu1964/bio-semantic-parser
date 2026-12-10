// ── Input auto-detection ──────────────────────────────────────────────────────

function detectInput(val) {
  // User typed manually — clear chip selection
  selectedSource = '';
  document.querySelectorAll('#header-sources .sources-btn').forEach(b => b.classList.remove('active'));
  const badge = document.getElementById('detect-badge');
  const v     = val.trim();
  let type = '', label = 'Auto-detect';

  if (!v)                                            { type='';       label='Auto-detect'; }
  else if (/^PMC\d+$/i.test(v) || /^\d{5,8}$/.test(v) && v.length < 9) {
    if (/^PMC/i.test(v))                             { type='pmc';    label='PMC ID'; }
    else                                             { type='pubmed'; label='PubMed ID'; }
  }
  else if (/^10\.\d{4,}\//.test(v))                 { type='doi';    label='DOI'; }
  else if (/^https?:\/\//.test(v))                   { type='url';    label='URL'; }
  else if (v.length > 0)                             { type='pmc';    label='PMC ID'; }

  badge.textContent = label;
  badge.className   = 'detect-badge' + (type ? ' ' + type : '');
}

function showPdf() {
  document.getElementById('pdf-row').style.display = 'block';
  document.getElementById('smart-input').placeholder = 'PDF selected — or type an ID above to switch back';
  isPdf = true;
  const badge = document.getElementById('detect-badge');
  badge.textContent = 'PDF'; badge.className = 'detect-badge pdf';
  const link = document.getElementById('pdf-toggle-link');
  if (link) { link.textContent = '✕ Cancel PDF upload'; link.style.color = 'var(--red)'; }
  loadSavedUploads();
}

async function loadSavedUploads() {
  const sel = document.getElementById('saved-uploads');
  if (!sel) return;
  try {
    const files = await fetch('/api/uploads').then(r => r.json());     // newest first
    sel.innerHTML = '<option value="">— choose (newest first) —</option>' + files.map(f => {
      const when = new Date(f.modified * 1000).toLocaleString([], {dateStyle: 'medium', timeStyle: 'short'});
      const size = f.size >= 1e6 ? (f.size / 1e6).toFixed(1) + ' MB' : Math.ceil(f.size / 1e3) + ' KB';
      const opt = document.createElement('option');
      opt.value = f.name; opt.textContent = `${f.name} — ${when}, ${size}`;
      return opt.outerHTML;
    }).join('');
    sel.value = savedUpload;
  } catch (e) { /* list unavailable: a local file can still be chosen */ }
}

function onSavedSelect(sel) {
  savedUpload = sel.value;
  if (!savedUpload) { clearPdf(); showPdf(); return; }
  pdfFile = null;
  document.getElementById('pdf-input').value = '';
  document.getElementById('pdf-name').textContent = 'Uploaded before: ' + savedUpload;
  document.getElementById('pdf-clear').style.display = 'inline';
  isPdf = true;
}

function _localFileChosen(f) {
  pdfFile = f;
  savedUpload = '';
  const sel = document.getElementById('saved-uploads');
  if (sel) sel.value = '';
  document.getElementById('pdf-name').textContent = f.name;
  document.getElementById('pdf-clear').style.display = 'inline';
  isPdf = true;
}

function togglePdfMode() {
  if (isPdf || document.getElementById('pdf-row').style.display !== 'none') {
    clearPdf();
    const link = document.getElementById('pdf-toggle-link');
    if (link) { link.textContent = 'Upload or saved file'; link.style.color = ''; }
  } else {
    showPdf();
  }
}

function onFileSelect(input) {
  if (!input.files.length) return;
  _localFileChosen(input.files[0]);
}

function clearPdf() {
  pdfFile = null;
  savedUpload = '';
  const sel = document.getElementById('saved-uploads');
  if (sel) sel.value = '';
  isPdf   = false;
  selectedSource = '';
  document.getElementById('pdf-input').value = '';
  document.getElementById('pdf-name').textContent = 'Click to choose a file (PDF, DOCX, EPUB, XML, image, ZIP…) or drag & drop';
  document.getElementById('pdf-clear').style.display = 'none';
  document.getElementById('pdf-row').style.display = 'none';   // hide the PDF row
  const badge = document.getElementById('detect-badge');
  badge.textContent = 'Auto-detect'; badge.className = 'detect-badge';
  const inp = document.getElementById('smart-input');
  inp.placeholder = 'PMC6746067 · 25062748 · 10.1016/j.cell.2023... · https://...';
  inp.focus();
  const link = document.getElementById('pdf-toggle-link');
  if (link) { link.textContent = 'Upload or saved file'; link.style.color = ''; }
}

const _UPLOAD_EXT = '.pdf,.docx,.epub,.xml,.nxml,.json,.html,.htm,.md,.txt,.png,.jpg,.jpeg,.tif,.tiff,.gif,.bmp,.webp,.zip,.gz,.tgz,.tar,.bz2,.xz'.split(',');

function onDrop(e) {
  e.preventDefault();
  const f = e.dataTransfer.files[0];
  if (f && _UPLOAD_EXT.some(ext => f.name.toLowerCase().endsWith(ext))) {
    _localFileChosen(f);
    document.getElementById('drop-zone').style.color = '';
  }
}

function setFmt(f, btn) {
  document.querySelectorAll('.fmt-chip').forEach(b => b.classList.remove('active'));
  btn.classList.add('active'); fmt = f;
  AppState.saveFormat(f);
}

