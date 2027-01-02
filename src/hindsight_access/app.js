const $ = selector => document.querySelector(selector);
const dashboard = $('#dashboard');
const editor = $('#editor');
const result = $('#result');
const revoke = $('#revoke');
const dateFormat = new Intl.DateTimeFormat(undefined, {dateStyle: 'medium', timeStyle: 'short'});

$('#api').value = new URL('v1/default', location.href).href;
$('#mcp').value = new URL('/mcp', location.origin).href;

// Share the theme preference with the Control Plane on this origin.
const theme = $('#theme');
function setTheme(dark) {
  document.documentElement.classList.toggle('dark', dark);
  theme.setAttribute('aria-pressed', String(dark));
}

function loadTheme() {
  let saved;
  try { saved = localStorage.getItem('theme'); } catch { /* Storage is optional. */ }
  setTheme(saved ? saved === 'dark' : matchMedia('(prefers-color-scheme: dark)').matches);
}

loadTheme();
window.addEventListener('storage', event => {
  if (event.key === 'theme' || event.key === null) loadTheme();
});
theme.onclick = () => {
  const dark = !document.documentElement.classList.contains('dark');
  setTheme(dark);
  try { localStorage.setItem('theme', dark ? 'dark' : 'light'); } catch { /* Tab only. */ }
};

let controller;
let keys = [];
let banks = [];
let catalog;
let editing;

function clearDashboard() {
  controller?.abort();
  keys = [];
  banks = [];
  $('#confirm').value = '';
  $('#secret').value = '';
  for (const dialog of document.querySelectorAll('dialog')) dialog.close();
  for (const form of document.forms) form.reset();
  for (const node of document.querySelectorAll('tbody, [role="alert"], [role="status"], #target')) {
    node.replaceChildren();
  }
  dashboard.hidden = $('#empty').hidden = $('#keys').hidden = $('#no-banks').hidden = true;
  $('#create').disabled = true;
}

window.addEventListener('pagehide', clearDashboard);
function openDashboard() {
  controller = new AbortController();
  $('#login').hidden = true;
  dashboard.hidden = false;
  busy(dashboard, load);
}

async function request(path, method = 'GET', body) {
  const headers = {'X-Hindsight-Access': '1'};
  const signal = controller.signal;
  if (body) headers['Content-Type'] = 'application/json';
  const response = await fetch('api/' + path, {
    method, headers, body: JSON.stringify(body), signal,
    cache: 'no-store', credentials: 'same-origin', mode: 'same-origin', redirect: 'error',
  });
  if (response.status === 204) return;
  const data = await response.json().catch(() => null);
  signal.throwIfAborted();
  if (!response.ok || !data) {
    const detail = data?.detail;
    const message = Array.isArray(detail) ? detail.map(item => item.msg).join(' ') : detail;
    const error = new Error(message || 'Unexpected server response (' + response.status + ').');
    error.status = response.status;
    throw error;
  }
  return data;
}

async function busy(area, task) {
  const error = area.querySelector('[role="alert"]');
  error.textContent = '';
  area.inert = true;
  area.setAttribute('aria-busy', 'true');
  try {
    await task();
  } catch (err) {
    if (err.status === 401) {
      clearDashboard();
      $('#login').hidden = false;
      $('#signin a').focus();
    } else if (err.name !== 'AbortError') {
      error.textContent = err.message;
    }
  } finally {
    area.inert = false;
    area.removeAttribute('aria-busy');
  }
}

async function load() {
  const [keyData, bankData] = await Promise.all([request('keys'), request('banks')]);
  keys = keyData.keys;
  banks = bankData.banks;
  catalog = bankData;
  $('#create').disabled = !banks.length && !catalog.tools.create.length;
  $('#no-banks').hidden = !!banks.length;
  renderKeys();
}

$('#refresh').onclick = () => busy(dashboard, load);

function element(tag, text, className) {
  const node = document.createElement(tag);
  if (text != null) node.textContent = text;
  if (className) node.className = className;
  return node;
}

function date(value) {
  const time = element('time', dateFormat.format(new Date(value)));
  time.dateTime = value;
  return time;
}

function renderKeys() {
  $('#empty').hidden = !!keys.length;
  $('#keys').hidden = !keys.length;
  const body = $('#keys tbody');
  body.replaceChildren();
  for (const key of keys) {
    const row = body.insertRow();
    const info = row.insertCell();
    info.append(element('strong', key.name), element('code', key.prefix + '…'));
    if (key.description) info.append(element('p', key.description));
    const created = element('small', 'Created ');
    created.append(date(key.created_at));
    info.append(created);

    const permissions = row.insertCell();
    for (const [bank, actions] of Object.entries(key.grants)) {
      const group = element('div', null, 'group');
      group.append(element('strong', bank));
      for (const action of actions) group.append(element('span', action));
      permissions.append(group);
    }
    if (key.create_tools.length) {
      const group = element('div', null, 'group');
      group.append(element('strong', 'Bank creation'));
      for (const tool of key.create_tools) group.append(element('span', tool));
      permissions.append(group);
    }
    const expired = key.expires_at && Date.parse(key.expires_at) <= Date.now();
    const status = key.revoked_at || key.revoked ? 'Revoked' : expired ? 'Expired' :
      key.banks_valid === false ? 'Invalid' : 'Active';
    const state = row.insertCell();
    state.append(element('span', status, 'badge ' + status.toLowerCase()));
    if (key.revoked_at) state.append(date(key.revoked_at));
    row.insertCell().append(key.last_used_at ? date(key.last_used_at) : 'Never');
    row.insertCell().append(key.expires_at ? date(key.expires_at) : 'Never');

    const actions = row.insertCell();
    if (status === 'Active') {
      const edit = element('button', 'Edit');
      edit.setAttribute('aria-label', 'Edit permissions for ' + key.name);
      edit.onclick = () => openEditor(key);
      actions.append(edit);
    }
    if (status !== 'Revoked') {
      const button = element('button', 'Revoke', 'revoke');
      button.setAttribute('aria-label', 'Revoke ' + key.name);
      button.onclick = () => {
        $('#target').textContent = key.name + ' (' + key.prefix + '…)';
        $('#confirm').value = key.id;
        $('#revoke [role="alert"]').textContent = '';
        revoke.showModal();
      };
      actions.append(button);
    }
  }
}

$('#confirm').onclick = () => busy(revoke, async () => {
  const id = $('#confirm').value;
  await request('keys/' + encodeURIComponent(id), 'DELETE');
  revoke.close();
  keys.find(key => key.id === id).revoked = true;
  renderKeys();
  await busy(dashboard, load);
});

function toolGroup(bank, kind, selected) {
  const operations = catalog.tools[kind];
  if (!operations.length) return;
  const group = element('details');
  if (bank !== null) group.dataset.bank = bank;
  const summary = element('summary');
  const count = element('span');
  summary.append(element('strong', bank ?? 'Bank creation'),
    element('span', bank === null ? 'Global' : kind === 'memory' ? 'Memory' : 'Knowledge'), count);
  group.append(summary);
  if (bank === null) {
    group.append(element('p', 'Create new banks by ID. Access to their contents requires separate grants.'));
  }
  const choices = element('div', null, 'choices');
  for (const tool of operations) {
    const label = element('label');
    const input = element('input');
    input.type = 'checkbox';
    input.checked = selected.includes(tool);
    input.value = tool;
    input.setAttribute('aria-label', tool + (bank === null ? '' : ' on ' + bank));
    if (catalog.destructive.includes(tool)) label.className = 'destructive';
    label.append(input, element('code', tool));
    choices.append(label);
  }
  group.append(choices);
  function updateCount() {
    const total = choices.querySelectorAll(':checked').length;
    count.textContent = total + ' / ' + operations.length;
    group.classList.toggle('selected', total > 0);
  }
  group.onchange = updateCount;
  updateCount();
  $('#grants').append(group);
}

function openEditor(key) {
  editing = key;
  $('#new-key').reset();
  $('#identity').hidden = !!key;
  for (const input of $('#identity').querySelectorAll('input, textarea')) input.disabled = !!key;
  $('#editor-title').textContent = key ? 'Edit permissions · ' + key.name : 'Create API key';
  $('#editor [type=submit]').textContent = key ? 'Save permissions' : 'Create key';
  $('#editor [role="alert"]').textContent = '';
  $('#grants').replaceChildren();
  for (const bank of banks) {
    toolGroup(bank, catalog.kinds[bank], key?.grants[bank] ?? []);
  }
  toolGroup(null, 'create', key?.create_tools ?? []);
  editor.showModal();
}

$('#create').onclick = () => openEditor(null);

$('#new-key').onsubmit = event => {
  event.preventDefault();
  busy(editor, async () => {
    const grants = Object.create(null);
    let create_tools = [];
    for (const group of $('#grants').children) {
      const selected = Array.from(group.querySelectorAll(':checked'), input => input.value);
      if (group.dataset.bank === undefined) create_tools = selected;
      else if (selected.length) grants[group.dataset.bank] = selected;
    }
    if (!Object.keys(grants).length && !create_tools.length) throw new Error('Choose at least one tool.');
    if (editing) {
      const data = await request('keys/' + encodeURIComponent(editing.id) + '/permissions',
        'PUT', {grants, create_tools});
      Object.assign(editing, data.key);
      editor.close();
      renderKeys();
      return;
    }
    const expires = $('#expires').value;
    if (expires && !(Date.parse(expires) > Date.now())) throw new Error('Choose a future expiration time.');

    const {key, token} = await request('keys', 'POST', {
      name: $('#name').value.trim(),
      description: $('#description').value.trim(),
      grants, create_tools,
      expires_at: expires ? new Date(expires).toISOString() : null,
    });
    editor.close();
    $('#secret').value = token;
    $('#result [role="status"]').textContent = '';
    result.showModal();
    keys.unshift(key);
    renderKeys();
  });
};

for (const button of document.querySelectorAll('[data-close]')) {
  button.onclick = () => button.closest('dialog').close();
}
for (const dialog of [editor, revoke]) {
  dialog.oncancel = event => {
    if (dialog.inert) event.preventDefault();
  };
}
result.onclose = () => { $('#secret').value = ''; };

for (const button of document.querySelectorAll('[data-copy]')) {
  const input = document.getElementById(button.dataset.copy);
  const feedback = button.closest('section, dialog').querySelector('[role="status"]');
  button.onclick = async () => {
    try {
      await navigator.clipboard.writeText(input.value);
      feedback.textContent = (input.labels[0]?.textContent || 'API key') + ' copied.';
    } catch {
      input.select();
      feedback.textContent = 'Clipboard unavailable. Copy the selected text manually.';
    }
  };
}

// A deferred module can execute after the first pageshow.
window.addEventListener('pageshow', event => {
  if (event.persisted) {
    loadTheme();
    openDashboard();
  }
});
openDashboard();
