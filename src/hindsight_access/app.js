const $ = selector => document.querySelector(selector);
const dashboard = $('#dashboard');
const editor = $('#editor');
const result = $('#result');
const revoke = $('#revoke');
const dateFormat = new Intl.DateTimeFormat(undefined, {dateStyle: 'medium', timeStyle: 'short'});

$('#api').value = new URL('v1/default', location.href).href;
$('#mcp').value = new URL('mcp', location.href).href;

let session;
let keys = [];
let banks = [];

function signOut() {
  session?.controller.abort();
  session = null;
  keys = [];
  banks = [];
  $('#confirm').value = '';
  $('#secret').value = '';
  for (const dialog of document.querySelectorAll('dialog')) dialog.close();
  for (const form of document.forms) form.reset();
  for (const node of document.querySelectorAll('tbody, [role="alert"], [role="status"], #target')) {
    node.replaceChildren();
  }
  dashboard.hidden = $('#logout').hidden = true;
  $('#login').hidden = false;
  $('#admin').focus();
}

$('#logout').onclick = signOut;
window.addEventListener('pagehide', signOut);

async function request(path, method = 'GET', body) {
  const headers = {Authorization: 'Bearer ' + session.token};
  const signal = session.controller.signal;
  if (body) headers['Content-Type'] = 'application/json';
  const response = await fetch('api/' + path, {
    method, headers, body: JSON.stringify(body), signal,
    cache: 'no-store', credentials: 'omit', redirect: 'error',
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
    return true;
  } catch (err) {
    if (err.status === 401) signOut();
    if (err.name !== 'AbortError') {
      (dashboard.hidden ? $('#login-error') : error).textContent = err.message;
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
  $('#create').disabled = !banks.length;
  $('#no-banks').hidden = !!banks.length;
  renderKeys();
}

$('#signin').onsubmit = async event => {
  event.preventDefault();
  const token = $('#admin').value.trim();
  $('#admin').value = '';
  if (!token) {
    $('#login-error').textContent = 'Enter your admin token.';
    return;
  }
  session = {token, controller: new AbortController()};
  if (!await busy($('#signin'), load)) {
    session?.controller.abort();
    session = null;
    $('#admin').focus();
    return;
  }
  $('#login').hidden = true;
  dashboard.hidden = $('#logout').hidden = false;
  $('#title').focus();
};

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
    const expired = key.expires_at && Date.parse(key.expires_at) <= Date.now();
    const status = key.revoked_at || key.revoked ? 'Revoked' : expired ? 'Expired' :
      key.banks_valid === false ? 'Invalid' : 'Active';
    const state = row.insertCell();
    state.append(element('span', status, 'badge ' + status.toLowerCase()));
    if (key.revoked_at) state.append(date(key.revoked_at));
    row.insertCell().append(key.last_used_at ? date(key.last_used_at) : 'Never');
    row.insertCell().append(key.expires_at ? date(key.expires_at) : 'Never');

    const actions = row.insertCell();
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

$('#create').onclick = () => {
  $('#new-key').reset();
  $('#editor [role="alert"]').textContent = '';
  $('#grants').replaceChildren();
  for (const bank of banks) {
    const row = $('#grants').insertRow();
    const heading = element('th', bank);
    heading.scope = 'row';
    row.append(heading);
    for (const operation of ['recall', 'retain', 'reflect']) {
      const input = element('input');
      input.type = 'checkbox';
      input.value = operation;
      input.setAttribute('aria-label', operation + ' on ' + bank);
      row.insertCell().append(input);
    }
  }
  editor.showModal();
};

$('#new-key').onsubmit = event => {
  event.preventDefault();
  busy(editor, async () => {
    const grants = Object.create(null);
    for (const row of $('#grants').rows) {
      const selected = Array.from(row.querySelectorAll(':checked'), input => input.value);
      if (selected.length) grants[row.cells[0].textContent] = selected;
    }
    if (!Object.keys(grants).length) throw new Error('Choose at least one bank operation.');
    const expires = $('#expires').value;
    if (expires && !(Date.parse(expires) > Date.now())) throw new Error('Choose a future expiration time.');

    const {key, token} = await request('keys', 'POST', {
      name: $('#name').value.trim(),
      description: $('#description').value.trim(),
      grants,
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
