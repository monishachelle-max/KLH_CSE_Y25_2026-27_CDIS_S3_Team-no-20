let files = [];
let selectedFilter = 'all';
let newestFirst = true;
const fileList = document.querySelector('#files-list');
const searchInput = document.querySelector('#search-input');
const emptyState = document.querySelector('#empty-state');
const statusMessage = document.querySelector('#status-message');
const recoveryList = document.querySelector('#recovery-list');
const versionsDialog = document.querySelector('#versions-dialog');
const versionsList = document.querySelector('#versions-list');
let activeVersionFilename = '';

function fileType(name) {
  const extension = name.split('.').pop().toLowerCase();
  if (['png', 'jpg', 'jpeg'].includes(extension)) return { type: 'image', label: extension.toUpperCase() };
  return { type: 'document', label: extension.slice(0, 3).toUpperCase() || 'FILE' };
}

function renderFiles() {
  const query = searchInput.value.trim().toLowerCase();
  const visibleFiles = files
    .filter((file) => selectedFilter === 'all' || file.type === selectedFilter)
    .filter((file) => file.filename.toLowerCase().includes(query))
    .sort((a, b) => newestFirst
      ? Date.parse(b.last_modified) - Date.parse(a.last_modified)
      : Date.parse(a.last_modified) - Date.parse(b.last_modified));

  fileList.innerHTML = visibleFiles.map((file) => `
    <tr>
      <td><div class="file-name-cell"><span class="file-type-icon ${file.type}">${escapeHtml(file.extension)}</span><span>${escapeHtml(file.filename)}</span></div></td>
      <td>${escapeHtml(formatDate(file.last_modified))}</td>
      <td>${escapeHtml(formatSize(file.size))}</td>
      <td><div class="file-actions">
        <button class="more-button" type="button" data-action="download" data-filename="${escapeHtml(file.filename)}" aria-label="Download ${escapeHtml(file.filename)}" title="Download">↓</button>
        <button class="more-button" type="button" data-action="versions" data-filename="${escapeHtml(file.filename)}" aria-label="Version history for ${escapeHtml(file.filename)}" title="Version history">↻</button>
        <button class="more-button" type="button" data-action="delete" data-filename="${escapeHtml(file.filename)}" aria-label="Delete ${escapeHtml(file.filename)}" title="Delete">×</button>
      </div></td>
    </tr>`).join('');
  emptyState.hidden = visibleFiles.length !== 0;
  if (files.length === 0) emptyState.textContent = 'No files are currently stored in the CloudVault S3 prefix.';
  else emptyState.textContent = 'No matching files. Try another search or filter.';
  document.querySelector('#total-files').textContent = String(files.length).padStart(2, '0');
  document.querySelector('#all-count').textContent = files.length;
  document.querySelector('#storage-used').textContent = formatSize(files.reduce((total, file) => total + Number(file.size), 0));
  renderRecent();
}

function renderRecent() {
  const recent = [...files].sort((a, b) => Date.parse(b.last_modified) - Date.parse(a.last_modified)).slice(0, 3);
  document.querySelector('#recent-list').innerHTML = recent.map((file) => `
    <article class="recent-card">
      <span class="file-type-icon ${file.type}">${file.extension}</span>
      <div class="recent-card-copy"><strong>${escapeHtml(file.filename)}</strong><span>Modified ${escapeHtml(formatDate(file.last_modified))}</span></div>
    </article>`).join('');
}

function escapeHtml(value) {
  return String(value).replace(/[&<>"']/g, (character) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' })[character]);
}

function formatSize(bytes) {
  const value = Number(bytes) || 0;
  if (value < 1024) return `${value} B`;
  if (value < 1024 * 1024) return `${(value / 1024).toFixed(1)} KB`;
  if (value < 1024 * 1024 * 1024) return `${(value / (1024 * 1024)).toFixed(1)} MB`;
  return `${(value / (1024 * 1024 * 1024)).toFixed(2)} GB`;
}

function formatDate(value) {
  const date = new Date(value);
  return Number.isNaN(date.getTime()) ? 'Unknown' : date.toLocaleString();
}

function setStatus(message, kind = '') {
  statusMessage.textContent = message;
  statusMessage.classList.toggle('status-error', kind === 'error');
  statusMessage.classList.toggle('status-success', kind === 'success');
}

async function readJson(response) {
  const data = await response.json().catch(() => ({}));
  if (!response.ok) throw new Error(data.error || `Request failed (${response.status}).`);
  return data;
}

async function loadRecovery() {
  try {
    const data = await readJson(await fetch('/api/recovery'));
    if (data.files.length === 0) {
      recoveryList.innerHTML = '<p class="empty-state">No deleted files with a recoverable S3 version.</p>';
      return;
    }
    recoveryList.innerHTML = data.files.map((file) => `
      <article class="recovery-row">
        <div><strong>${escapeHtml(file.filename)}</strong><span>Deleted ${escapeHtml(formatDate(file.deleted_at))}</span></div>
        <button class="button button-dark" type="button" data-action="restore" data-filename="${escapeHtml(file.filename)}" data-version-id="${escapeHtml(file.version_id)}">Restore</button>
      </article>`).join('');
  } catch (error) {
    recoveryList.innerHTML = `<p class="empty-state">${escapeHtml(error.message)}</p>`;
  }
}

async function loadDashboard(announce = true) {
  if (announce) setStatus('Connecting to S3 and loading files...');
  try {
    const [health, data] = await Promise.all([
      readJson(await fetch('/api/health')),
      readJson(await fetch('/api/files'))
    ]);
    files = data.files.map((file) => ({ ...file, ...fileType(file.filename) }));
    document.querySelector('#connection-status').textContent = 'Online';
    document.querySelector('#connection-detail').textContent = 'Private S3 bucket reachable';
    const versionStatus = health.versioning_status || (health.versioning_enabled ? 'enabled' : 'disabled');
    document.querySelector('#version-status').textContent = {
      enabled: 'Enabled',
      disabled: 'Off',
      permission_denied: 'No access'
    }[versionStatus] || 'Unknown';
    renderFiles();
    await loadRecovery();
    if (announce && health.warning) setStatus(health.warning, 'error');
    else if (announce) setStatus(
      files.length ? 'Connected to S3. File list is up to date.' : 'S3 is reachable; no objects are stored under the CloudVault prefix yet.',
      'success'
    );
  } catch (error) {
    files = [];
    document.querySelector('#connection-status').textContent = 'Offline';
    document.querySelector('#connection-detail').textContent = 'Check S3 settings and IAM access';
    document.querySelector('#version-status').textContent = 'Unknown';
    renderFiles();
    recoveryList.innerHTML = '<p class="empty-state">Recovery history is unavailable until S3 connects.</p>';
    if (announce) setStatus(error.message, 'error');
  }
}

async function uploadFiles(selectedFiles) {
  const filesToUpload = [...selectedFiles];
  if (filesToUpload.length === 0) return;
  let uploaded = 0;
  const failures = [];
  for (const [index, file] of filesToUpload.entries()) {
    setStatus(`Uploading ${index + 1} of ${filesToUpload.length}: ${file.name}`);
    const formData = new FormData();
    formData.append('file', file);
    try {
      await readJson(await fetch('/api/upload', { method: 'POST', body: formData }));
      uploaded += 1;
    } catch (error) {
      failures.push(`${file.name}: ${error.message}`);
    }
  }
  await loadDashboard(false);
  if (failures.length) setStatus(`${uploaded} uploaded. ${failures.join(' ')}`, 'error');
  else setStatus(`${uploaded} file${uploaded === 1 ? '' : 's'} uploaded to S3.`, 'success');
}

const uploadPanel = document.querySelector('.upload-panel');
['dragenter', 'dragover'].forEach((eventName) => uploadPanel.addEventListener(eventName, (event) => {
  event.preventDefault();
  uploadPanel.classList.add('is-dragging');
}));
['dragleave', 'drop'].forEach((eventName) => uploadPanel.addEventListener(eventName, (event) => {
  event.preventDefault();
  uploadPanel.classList.remove('is-dragging');
}));
uploadPanel.addEventListener('drop', (event) => uploadFiles(event.dataTransfer.files));

async function downloadFile(filename) {
  setStatus(`Preparing ${filename} for download...`);
  try {
    const response = await fetch(`/api/download/${encodeURIComponent(filename)}`);
    if (!response.ok) await readJson(response);
    const objectUrl = URL.createObjectURL(await response.blob());
    const link = document.createElement('a');
    link.href = objectUrl;
    link.download = filename;
    link.click();
    URL.revokeObjectURL(objectUrl);
    setStatus(`${filename} downloaded.`, 'success');
  } catch (error) {
    setStatus(error.message, 'error');
  }
}

async function deleteFile(filename) {
  if (!window.confirm(`Remove ${filename} from the current file list? Its S3 versions will be retained.`)) return;
  try {
    const result = await readJson(await fetch(`/api/files/${encodeURIComponent(filename)}`, { method: 'DELETE' }));
    await loadDashboard(false);
    setStatus(result.message, 'success');
  } catch (error) {
    setStatus(error.message, 'error');
  }
}

function renderVersions(data) {
  if (data.versions.length === 0) {
    versionsList.innerHTML = '<p class="empty-state">No previous versions found.</p>';
    return;
  }
  versionsList.innerHTML = data.versions.map((version) => `
    <article class="version-row">
      <div><strong>${version.is_latest ? 'Current version' : 'Previous version'}</strong><span>${escapeHtml(formatDate(version.last_modified))} · ${escapeHtml(formatSize(version.size))}</span></div>
      ${version.is_latest ? '<span class="version-current">Current</span>' : `<button class="button button-dark" type="button" data-action="restore" data-filename="${escapeHtml(activeVersionFilename)}" data-version-id="${escapeHtml(version.version_id)}">Restore</button>`}
    </article>`).join('');
}

async function showVersions(filename) {
  activeVersionFilename = filename;
  document.querySelector('#versions-filename').textContent = filename;
  versionsList.innerHTML = '<p class="empty-state">Loading versions...</p>';
  versionsDialog.showModal();
  try {
    renderVersions(await readJson(await fetch(`/api/versions/${encodeURIComponent(filename)}`)));
  } catch (error) {
    versionsList.innerHTML = `<p class="empty-state status-error">${escapeHtml(error.message)}</p>`;
  }
}

async function restoreVersion(filename, versionId) {
  if (!window.confirm(`Restore a previous version of ${filename}? It will become the current S3 version.`)) return;
  try {
    const result = await readJson(await fetch(`/api/versions/${encodeURIComponent(filename)}/restore`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ version_id: versionId })
    }));
    await loadDashboard(false);
    if (versionsDialog.open && activeVersionFilename === filename) await showVersions(filename);
    setStatus(result.message, 'success');
  } catch (error) {
    setStatus(error.message, 'error');
  }
}

async function handleAction(event) {
  const button = event.target.closest('[data-action]');
  if (!button) return;
  const { action, filename, versionId } = button.dataset;
  if (action === 'download') await downloadFile(filename);
  if (action === 'delete') await deleteFile(filename);
  if (action === 'versions') await showVersions(filename);
  if (action === 'restore') await restoreVersion(filename, versionId);
}

document.querySelectorAll('.filter-tab').forEach((button) => {
  button.addEventListener('click', () => {
    document.querySelector('.filter-tab.is-selected')?.classList.remove('is-selected');
    button.classList.add('is-selected');
    selectedFilter = button.dataset.filter;
    renderFiles();
  });
});

document.querySelector('#sort-button').addEventListener('click', (event) => {
  newestFirst = !newestFirst;
  event.currentTarget.firstChild.textContent = newestFirst ? '↓ ' : '↑ ';
  renderFiles();
});
searchInput.addEventListener('input', renderFiles);
fileList.addEventListener('click', handleAction);
recoveryList.addEventListener('click', handleAction);
versionsList.addEventListener('click', handleAction);
document.querySelector('#close-versions').addEventListener('click', () => versionsDialog.close());
document.querySelector('#choose-files').addEventListener('click', () => document.querySelector('#file-input').click());
document.querySelector('#file-input').addEventListener('change', async (event) => {
  await uploadFiles(event.target.files);
  event.target.value = '';
});
document.querySelectorAll('.nav-link').forEach((link) => {
  link.addEventListener('click', () => {
    document.querySelector('.nav-link.is-active')?.classList.remove('is-active');
    link.classList.add('is-active');
  });
});

loadDashboard();

