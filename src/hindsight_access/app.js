const $ = selector => document.querySelector(selector);
const dashboard = $('#dashboard');
const editor = $('#editor');
const result = $('#result');
const revoke = $('#revoke');
const dateFormat = new Intl.DateTimeFormat(undefined, {dateStyle: 'medium', timeStyle: 'short'});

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
  catalog = editing = null;
  resetGrid();
  updateOptions(bankFilter, []);
  updateOptions(toolFilter, []);
  $('#confirm').value = '';
  $('#secret').value = '';
  for (const dialog of document.querySelectorAll('dialog')) dialog.close();
  for (const form of document.forms) form.reset();
  for (const node of document.querySelectorAll('tbody, [role="alert"], [role="status"], #target')) {
    node.replaceChildren();
  }
  dashboard.hidden = $('#empty').hidden = $('#grid').hidden = $('#no-banks').hidden = true;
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
  // Revoked and invalid keys can still reference banks or tools removed from the catalog.
  updateOptions(bankFilter, [...banks, ...keys.flatMap(key => Object.keys(key.grants))]);
  updateOptions(toolFilter, [...Object.values(catalog.tools).flat(),
    ...keys.flatMap(allTools)]);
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

const pageSize = 10;
const query = $('#query');
const bankFilter = $('#bank');
const toolFilter = $('#tool');
const statusFilter = $('#status');
const sort = $('#sort');
const headings = document.querySelectorAll('[data-sort]');
let descending = true;
let page = 0;

function allTools(key) {
  return key.create_tools.concat(...Object.values(key.grants));
}

function keyStatus(key) {
  if (key.revoked_at || key.revoked) return 'Revoked';
  if (key.expires_at && Date.parse(key.expires_at) <= Date.now()) return 'Expired';
  return key.banks_valid === false ? 'Invalid' : 'Active';
}

function updateOptions(select, values) {
  const selected = select.value;
  select.replaceChildren(select.options[0]);
  for (const value of [...new Set(values)].sort()) select.add(new Option(value, value));
  select.value = selected;
  if (select.selectedIndex < 0) select.selectedIndex = 0;
}

function resetGrid() {
  query.value = bankFilter.value = toolFilter.value = statusFilter.value = '';
  sort.value = 'created_at';
  descending = true;
  page = 0;
}

function changeSort(column, reverse = column === sort.value) {
  descending = reverse ? !descending : column.endsWith('_at');
  sort.value = column;
  page = 0;
  renderKeys();
}

for (const button of headings) {
  sort.add(new Option('Sort by ' + button.textContent, button.dataset.sort));
  button.onclick = () => changeSort(button.dataset.sort);
}
resetGrid();
sort.onchange = () => changeSort(sort.value, false);
$('#direction').onclick = () => changeSort(sort.value);
$('#filters').oninput = () => {
  page = 0;
  renderKeys();
};
$('#reset').onclick = () => {
  resetGrid();
  renderKeys();
  query.focus();
};
$('#previous').onclick = () => { page--; renderKeys(); };
$('#next').onclick = () => { page++; renderKeys(); };

function grantGroup(label, tools) {
  const group = element('div', null, 'group');
  for (const tool of tools) group.append(element('span', tool));
  if (tools.length > 4) {
    const details = element('details');
    details.append(element('summary', label + ' · ' + tools.length + ' tools'), group);
    return details;
  }
  group.prepend(element('strong', label));
  return group;
}

function renderKeys() {
  $('#empty').hidden = !!keys.length;
  $('#grid').hidden = !keys.length;
  const bank = bankFilter.value;
  const tool = toolFilter.value;
  const terms = query.value.trim().toLowerCase().split(/\s+/);
  const rows = keys.filter(key => {
    if (statusFilter.value && keyStatus(key) !== statusFilter.value) return false;
    if (bank && !Object.hasOwn(key.grants, bank)) return false;
    const tools = bank ? key.grants[bank] : allTools(key);
    if (tool && !tools.includes(tool)) return false;
    const text = [key.name, key.prefix, key.description, ...Object.keys(key.grants), ...tools]
      .join(' ').toLowerCase();
    return terms.every(term => text.includes(term));
  });

  const column = sort.value;
  for (const button of headings) {
    const active = button.dataset.sort === column;
    button.parentElement.setAttribute('aria-sort', active ? (descending ? 'descending' : 'ascending') : 'none');
  }
  $('#direction').textContent = descending ? '↓' : '↑';
  rows.sort((a, b) => {
    const left = column === 'status' ? keyStatus(a) : a[column];
    const right = column === 'status' ? keyStatus(b) : b[column];
    // "Never" stays at the bottom in both directions.
    if (!left || !right) return Number(!left) - Number(!right);
    const order = column.endsWith('_at') ? Date.parse(left) - Date.parse(right) :
      left.localeCompare(right, undefined, {numeric: true, sensitivity: 'base'});
    return descending ? -order : order;
  });

  page = Math.max(0, Math.min(page, Math.ceil(rows.length / pageSize) - 1));
  const start = page * pageSize;
  const end = Math.min(start + pageSize, rows.length);
  $('#keys').hidden = !rows.length;
  $('#no-match').hidden = !!rows.length;
  $('#previous').disabled = !page;
  $('#next').disabled = end === rows.length;
  $('#pager .buttons').hidden = rows.length <= pageSize;
  const range = rows.length > pageSize ? (start + 1) + '–' + end + ' of ' : '';
  const total = keys.length === rows.length ? '' : ' (filtered from ' + keys.length + ')';
  $('#count').textContent = range + rows.length + (rows.length === 1 ? ' key' : ' keys') + total;
  const body = $('#keys tbody');
  body.replaceChildren();
  for (const key of rows.slice(start, end)) {
    const row = body.insertRow();
    const info = row.insertCell();
    info.append(element('strong', key.name), element('code', key.prefix + '…'));
    if (key.description) info.append(element('p', key.description));
    const permissions = row.insertCell();
    for (const [bank, actions] of Object.entries(key.grants)) {
      permissions.append(grantGroup(bank, actions));
    }
    if (key.create_tools.length) permissions.append(grantGroup('Bank creation', key.create_tools));
    const status = keyStatus(key);
    const state = row.insertCell();
    state.append(element('span', status, 'badge ' + status.toLowerCase()));
    if (key.revoked_at) state.append(date(key.revoked_at));
    row.insertCell().append(date(key.created_at));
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
    resetGrid();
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

$('#copy-key').onclick = async () => {
  const feedback = $('#result [role="status"]');
  try {
    await navigator.clipboard.writeText($('#secret').value);
    feedback.textContent = 'API key copied.';
  } catch {
    $('#secret').select();
    feedback.textContent = 'Clipboard unavailable. Copy the selected text manually.';
  }
};

// A deferred module can execute after the first pageshow.
window.addEventListener('pageshow', event => {
  if (event.persisted) {
    loadTheme();
    openDashboard();
  }
});
openDashboard();
