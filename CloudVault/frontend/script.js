let files = [];
let selectedFilter = 'all';
let newestFirst = true;
let currentUser = null;
let activeVersionFilename = '';
let accessMembers = [];
const fileList = document.querySelector('#files-list');
const searchInput = document.querySelector('#search-input');
const emptyState = document.querySelector('#empty-state');
const statusMessage = document.querySelector('#status-message');
const recoveryList = document.querySelector('#recovery-list');
const versionsDialog = document.querySelector('#versions-dialog');
const versionsList = document.querySelector('#versions-list');

function fileType(name) {
  const extension = name.split('.').pop().toLowerCase();
  if (['png', 'jpg', 'jpeg'].includes(extension)) return { type: 'image', extension: extension.toUpperCase() };
  return { type: 'document', extension: extension.slice(0, 3).toUpperCase() || 'FILE' };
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

async function apiRequest(url, options = {}) {
  return readJson(await fetch(url, options));
}

function displayUser(user) {
  currentUser = user;
  const initials = user.username.slice(0, 2).toUpperCase();
  document.querySelector('#sidebar-avatar').textContent = initials;
  document.querySelector('#top-avatar').textContent = initials;
  document.querySelector('#sidebar-username').textContent = user.username;
  document.querySelector('#sidebar-role').textContent = user.role === 'admin' ? 'Administrator' : 'Member';
  document.querySelector('#current-user').textContent = user.username;
  document.querySelector('#welcome-name').textContent = user.username;

  const isAdmin = user.role === 'admin';
  document.querySelector('#admin-access-link').hidden = !isAdmin;
  document.querySelector('#upload-link').hidden = !isAdmin;
  document.querySelector('.welcome-row .button').hidden = !isAdmin;
  document.querySelector('#access-management').hidden = !isAdmin;
  document.querySelector('#upload').hidden = !isAdmin;
  document.querySelector('#backup-recovery').hidden = !isAdmin;
  document.querySelector('#search-input').placeholder = isAdmin ? 'Search files...' : 'Search shared files...';
  document.querySelector('#files-title').textContent = isAdmin ? 'My Files' : 'Shared with me';
  document.querySelector('#recent-title').textContent = isAdmin ? 'Recently modified' : 'Recently shared';
  document.querySelector('#login-screen').hidden = true;
  document.querySelector('#app-shell').hidden = false;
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
        ${currentUser.role === 'admin' ? `<button class="more-button" type="button" data-action="delete" data-filename="${escapeHtml(file.filename)}" aria-label="Delete ${escapeHtml(file.filename)}" title="Delete">×</button>` : ''}
      </div></td>
    </tr>`).join('');
  emptyState.hidden = visibleFiles.length !== 0;
  if (files.length === 0) {
    emptyState.textContent = currentUser.role === 'member'
      ? 'No files have been shared with your account yet.'
      : 'No files are currently stored in the CloudVault S3 prefix.';
  } else {
    emptyState.textContent = 'No matching files. Try another search or filter.';
  }
  document.querySelector('#total-files').textContent = String(files.length).padStart(2, '0');
  document.querySelector('#all-count').textContent = files.length;
  document.querySelector('#storage-used').textContent = formatSize(files.reduce((total, file) => total + Number(file.size), 0));
  renderRecent();
}

function renderRecent() {
  const recent = [...files].sort((a, b) => Date.parse(b.last_modified) - Date.parse(a.last_modified)).slice(0, 3);
  document.querySelector('#recent-list').innerHTML = recent.map((file) => `
    <article class="recent-card">
      <span class="file-type-icon ${file.type}">${escapeHtml(file.extension)}</span>
      <div class="recent-card-copy"><strong>${escapeHtml(file.filename)}</strong><span>Modified ${escapeHtml(formatDate(file.last_modified))}</span></div>
    </article>`).join('');
}

async function loadRecovery() {
  try {
    const data = await apiRequest('/api/recovery');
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

function renderAccessManagement(data) {
  accessMembers = data.members;
  const fileSelect = document.querySelector('#share-file');
  const memberSelect = document.querySelector('#share-member');
  fileSelect.innerHTML = data.files.length
    ? data.files.map((file) => `<option value="${file.id}">${escapeHtml(file.filename)}</option>`).join('')
    : '<option value="">No current files</option>';
  memberSelect.innerHTML = data.members.length
    ? data.members.map((member) => `<option value="${member.id}">${escapeHtml(member.username)}</option>`).join('')
    : '<option value="">No members registered</option>';
  fileSelect.disabled = data.files.length === 0;
  memberSelect.disabled = data.members.length === 0;
  document.querySelector('#share-form button').disabled = data.files.length === 0 || data.members.length === 0;
  if (data.files.length === 0) {
    document.querySelector('#permissions-list').innerHTML = '<p class="empty-state">Upload a file to manage its access.</p>';
    return;
  }
  document.querySelector('#permissions-list').innerHTML = data.files.map((file) => `
    <article class="permission-row">
      <div class="permission-file">
        <strong>${escapeHtml(file.filename)}</strong>
        <span>${escapeHtml(formatSize(file.size))} · ${escapeHtml(formatDate(file.last_modified))}</span>
      </div>
      <div class="permission-members">
        ${file.members.length
          ? file.members.map((member) => `
            <span class="permission-member">${escapeHtml(member.username)}
              <button type="button" data-action="revoke" data-file-id="${file.id}" data-user-id="${member.id}" aria-label="Revoke ${escapeHtml(member.username)} access to ${escapeHtml(file.filename)}">×</button>
            </span>`).join('')
          : '<span class="no-access">Not shared</span>'}
      </div>
    </article>`).join('');
}

async function loadAccessManagement() {
  if (currentUser.role !== 'admin') return;
  try {
    renderAccessManagement(await apiRequest('/api/admin/access'));
  } catch (error) {
    document.querySelector('#permissions-list').innerHTML = `<p class="empty-state status-error">${escapeHtml(error.message)}</p>`;
  }
}

async function loadDashboard(announce = true) {
  if (announce) setStatus('Connecting to S3 and loading files...');
  try {
    const data = await apiRequest('/api/files');
    files = data.files.map((file) => ({ ...file, ...fileType(file.filename) }));
    if (currentUser.role === 'admin') {
      const health = await apiRequest('/api/health');
      document.querySelector('#connection-status').textContent = 'Online';
      document.querySelector('#connection-detail').textContent = 'Private S3 bucket reachable';
      const versionStatus = health.versioning_status || (health.versioning_enabled ? 'enabled' : 'disabled');
      document.querySelector('#version-status').textContent = {
        enabled: 'Enabled',
        disabled: 'Off',
        permission_denied: 'No access'
      }[versionStatus] || 'Unknown';
      await loadRecovery();
      await loadAccessManagement();
      if (announce && health.warning) setStatus(health.warning, 'error');
    } else {
      document.querySelector('#connection-status').textContent = 'Ready';
      document.querySelector('#connection-detail').textContent = 'Shared files only';
      document.querySelector('#version-status').textContent = 'Available';
    }
    renderFiles();
    if (announce && !(currentUser.role === 'admin' && document.querySelector('#connection-status').textContent === 'Online'
      && document.querySelector('#connection-detail').textContent === 'Private S3 bucket reachable'
      && document.querySelector('#version-status').textContent === 'No access')) {
      setStatus(
        files.length
          ? (currentUser.role === 'admin' ? 'Connected to S3. File list is up to date.' : 'Your shared files are up to date.')
          : (currentUser.role === 'member' ? 'No files have been shared with your account.' : 'S3 is reachable; no objects are stored under the CloudVault prefix yet.'),
        'success'
      );
    }
  } catch (error) {
    files = [];
    document.querySelector('#connection-status').textContent = 'Unavailable';
    document.querySelector('#connection-detail').textContent = 'Unable to load authorized files';
    document.querySelector('#version-status').textContent = 'Unknown';
    renderFiles();
    if (currentUser.role === 'admin') {
      recoveryList.innerHTML = '<p class="empty-state">Recovery history is unavailable until S3 connects.</p>';
    }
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
      await apiRequest('/api/upload', { method: 'POST', body: formData });
      uploaded += 1;
    } catch (error) {
      failures.push(`${file.name}: ${error.message}`);
    }
  }
  await loadDashboard(false);
  if (failures.length) setStatus(`${uploaded} uploaded. ${failures.join(' ')}`, 'error');
  else setStatus(`${uploaded} file${uploaded === 1 ? '' : 's'} uploaded to S3.`, 'success');
}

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

async function downloadVersion(filename, versionId) {
  try {
    const response = await fetch(`/api/versions/${encodeURIComponent(filename)}/download?version_id=${encodeURIComponent(versionId)}`);
    if (!response.ok) await readJson(response);
    const objectUrl = URL.createObjectURL(await response.blob());
    const link = document.createElement('a');
    link.href = objectUrl;
    link.download = filename;
    link.click();
    URL.revokeObjectURL(objectUrl);
    setStatus(`Version downloaded for ${filename}.`, 'success');
  } catch (error) {
    setStatus(error.message, 'error');
  }
}

async function deleteFile(filename) {
  if (!window.confirm(`Remove ${filename} from the current file list? Its S3 versions will be retained.`)) return;
  try {
    const result = await apiRequest(`/api/files/${encodeURIComponent(filename)}`, { method: 'DELETE' });
    await loadDashboard(false);
    setStatus(result.message, 'success');
  } catch (error) {
    setStatus(error.message, 'error');
  }
}

function renderVersions(data) {
  if (data.versions.length === 0) {
    versionsList.innerHTML = '<p class="empty-state">No versions found.</p>';
    return;
  }
  versionsList.innerHTML = data.versions.map((version) => `
    <article class="version-row">
      <div><strong>${version.is_latest ? 'Current version' : 'Previous version'}</strong><span>${escapeHtml(formatDate(version.last_modified))} · ${escapeHtml(formatSize(version.size))}</span></div>
      <div class="version-actions">
        <button class="button button-dark" type="button" data-action="version-download" data-filename="${escapeHtml(activeVersionFilename)}" data-version-id="${escapeHtml(version.version_id)}">Download</button>
        ${currentUser.role === 'admin' && !version.is_latest
          ? `<button class="button button-dark" type="button" data-action="restore" data-filename="${escapeHtml(activeVersionFilename)}" data-version-id="${escapeHtml(version.version_id)}">Restore</button>`
          : ''}
      </div>
    </article>`).join('');
}

async function showVersions(filename) {
  activeVersionFilename = filename;
  document.querySelector('#versions-filename').textContent = filename;
  versionsList.innerHTML = '<p class="empty-state">Loading versions...</p>';
  versionsDialog.showModal();
  try {
    renderVersions(await apiRequest(`/api/versions/${encodeURIComponent(filename)}`));
  } catch (error) {
    versionsList.innerHTML = `<p class="empty-state status-error">${escapeHtml(error.message)}</p>`;
  }
}

async function restoreVersion(filename, versionId) {
  if (currentUser.role !== 'admin') {
    setStatus('Access denied. Only an admin can restore versions.', 'error');
    return;
  }
  if (!window.confirm(`Restore a previous version of ${filename}? It will become the current S3 version.`)) return;
  try {
    const result = await apiRequest(`/api/versions/${encodeURIComponent(filename)}/restore`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ version_id: versionId })
    });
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
  if (action === 'version-download') await downloadVersion(filename, versionId);
  if (action === 'delete') await deleteFile(filename);
  if (action === 'versions') await showVersions(filename);
  if (action === 'restore') await restoreVersion(filename, versionId);
  if (action === 'revoke') await revokeAccess(button.dataset.fileId, button.dataset.userId);
}

async function revokeAccess(fileId, userId) {
  try {
    const result = await apiRequest(`/api/admin/shares/${fileId}/${userId}`, { method: 'DELETE' });
    await loadAccessManagement();
    setStatus(result.message, 'success');
  } catch (error) {
    setStatus(error.message, 'error');
  }
}

async function handleLogin(event) {
  event.preventDefault();
  const form = new FormData(event.currentTarget);
  const errorMessage = document.querySelector('#login-error');
  errorMessage.hidden = true;
  try {
    const result = await apiRequest('/api/login', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ username: form.get('username'), password: form.get('password') })
    });
    displayUser(result.user);
    await loadDashboard();
  } catch (error) {
    errorMessage.textContent = error.message;
    errorMessage.hidden = false;
  }
}

async function handleLogout() {
  try {
    await apiRequest('/api/logout', { method: 'POST' });
  } catch (error) {
    setStatus(error.message, 'error');
  }
  currentUser = null;
  files = [];
  document.querySelector('#app-shell').hidden = true;
  document.querySelector('#login-screen').hidden = false;
  document.querySelector('#login-form').reset();
}

async function handleShare(event) {
  event.preventDefault();
  const fileId = Number(document.querySelector('#share-file').value);
  const userId = Number(document.querySelector('#share-member').value);
  try {
    const result = await apiRequest('/api/admin/shares', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ file_id: fileId, user_id: userId })
    });
    await loadAccessManagement();
    setStatus(result.message, 'success');
  } catch (error) {
    setStatus(error.message, 'error');
  }
}

async function handleCreateMember(event) {
  event.preventDefault();
  const form = new FormData(event.currentTarget);
  try {
    const result = await apiRequest('/api/admin/members', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ username: form.get('username'), password: form.get('password') })
    });
    event.currentTarget.reset();
    await loadAccessManagement();
    setStatus(`Member ${result.username} created.`, 'success');
  } catch (error) {
    setStatus(error.message, 'error');
  }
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
document.querySelector('#permissions-list').addEventListener('click', handleAction);
document.querySelector('#login-form').addEventListener('submit', handleLogin);
document.querySelector('#logout-button').addEventListener('click', handleLogout);
document.querySelector('#share-form').addEventListener('submit', handleShare);
document.querySelector('#member-form').addEventListener('submit', handleCreateMember);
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
document.querySelector('#admin-access-link').addEventListener('click', () => {
  document.querySelector('#access-management').scrollIntoView({ behavior: 'smooth' });
});

async function initializeApp() {
  try {
    const result = await apiRequest('/api/session');
    displayUser(result.user);
    await loadDashboard();
  } catch (_error) {
    document.querySelector('#login-screen').hidden = false;
    document.querySelector('#app-shell').hidden = true;
  }
}

initializeApp();
