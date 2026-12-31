/** App state, host bridge wiring, rendering and keyboard triage. */
import { connect, APP_ID } from './bridge.js';
import { demoInvoke } from './demo.js';
import { h, STATUSES } from './dom.js';
import { renderTape, renderBoard, renderSprint, renderObjectives, visibleTasks } from './views.js';
import { renderOps, resetFocus } from './ops.js';
import { taskDialog, projectDialog, commandPalette } from './dialogs.js';

const $ = (id) => document.getElementById(id);
const VIEWS = ['board', 'sprint', 'okrs', 'ops'];

const app = {
  demo: false,
  projects: [],
  projectId: '',
  data: null,
  session: null,
  view: 'board',
  selectedId: '',
  filters: { text: '', priority: '', assignee: '' },
  ops: { standup: null, audit: null, timebox: null, preflight: null, preview: '', note: '', format: 'markdown' },
};

let bridge = null;
let lastInvokeAt = 0;
let refreshing = null;
let toastTimer = 0;

app.api = async (tool, args = {}) => {
  if (app.demo) return demoInvoke(tool, args);
  lastInvokeAt = Date.now();
  try {
    return await bridge.invoke(tool, args);
  } finally {
    lastInvokeAt = Date.now();
  }
};

app.toast = (message) => {
  $('toast').textContent = message;
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => { $('toast').textContent = ''; }, 3500);
};

function banner(message, notice = false) {
  $('banner-text').textContent = message;
  $('banner').classList.toggle('notice', notice);
  $('banner').hidden = !message;
}

app.fail = (err) => {
  banner(err.isRevisionConflict
    ? 'Someone else changed this project first. The latest version is now shown; repeat your change if it still applies.'
    : err.message, err.isRevisionConflict);
};

/** Run one write with optimistic concurrency, then reload. Returns true on success. */
app.mutate = async (tool, args, success) => {
  const payload = { ...args, actor: 'human' };
  if (!app.data || app.demo) return false;
  payload.expected_revision ??= tool === 'session_state' ? app.session.revision : app.data.revision;
  if (tool !== 'task_update' && tool !== 'session_state' && app.projectId) payload.project_id = app.projectId;
  try {
    await app.api(tool, payload);
    banner('');
    app.toast(success);
    await app.refresh();
    return true;
  } catch (err) {
    if (err.isRevisionConflict) await app.refresh();
    app.fail(err);
    return false;
  }
};

async function load() {
  const { projects } = await app.api('project_list');
  app.projects = projects;
  app.session = await app.api('session_state', { action: 'get', limit: 12 });
  if (!projects.some((p) => p.project_id === app.projectId)) {
    const wanted = projects.find((p) => p.project_id === app.session.active_project_id) ?? projects[0];
    app.projectId = wanted?.project_id ?? '';
    app.view = VIEWS.includes(app.session.active_view) ? app.session.active_view : 'board';
    app.selectedId = app.session.active_id;
  }
  if (!app.projectId) {
    app.data = null;
    return;
  }
  const project_id = app.projectId;
  const data = await app.api('project_get', { project_id });
  if (data.truncated || data.tasks.length < data.total_tasks) {
    const tasks = [];
    let offset = 0;
    while (offset !== undefined) {
      const page = await app.api('task_list', { project_id, limit: 100, offset });
      if (page.revision !== data.revision || page.next_offset <= offset) {
        throw new Error('The task list changed during loading. Refresh to get a consistent board.');
      }
      tasks.push(...page.tasks);
      offset = page.next_offset;
    }
    data.tasks = tasks;
  }
  if (project_id !== app.projectId) return;
  app.data = data;
  if (/^[A-Z0-9]+-\d+$/.test(app.selectedId) && !data.tasks.some((t) => t.id === app.selectedId)) app.selectedId = '';
  if (app.view === 'ops') await loadOps();
}

async function loadOps() {
  const args = { project_id: app.projectId };
  const standup = await app.api('daily_standup', args);
  const audit = await app.api('dependency_audit', args);
  const timebox = await app.api('timebox_log', args);
  const preflight = await app.api('preflight');
  if (args.project_id === app.projectId) Object.assign(app.ops, { standup, audit, timebox, preflight });
}

app.runPreflight = async () => {
  try {
    app.ops.preflight = await app.api('preflight');
    const info = app.ops.preflight;
    app.toast(info.storage_ok
      ? `Preflight OK · SQLite ${info.journal_mode.toUpperCase()} · ${info.totals.open_tasks} open tasks`
      : 'Preflight reported a storage issue');
    if (app.view === 'ops' && app.data) app.render();
  } catch (err) {
    app.fail(err);
  }
};

app.refresh = () => {
  // Coalesce concurrent callers; a request made mid-load triggers exactly one more pass.
  if (refreshing) {
    refreshing.again = true;
    return refreshing.done;
  }
  const run = { again: false };
  refreshing = run;
  $('main').setAttribute('aria-busy', 'true');
  run.done = (async () => {
    try {
      do {
        run.again = false;
        await load();
      } while (run.again);
      app.render();
    } catch (err) {
      app.fail(err);
      if (!app.data) {
        $('main').replaceChildren(h('div', { class: 'empty' }, h('p', {}, 'The workspace did not load.'),
          h('button', { type: 'button', class: 'btn', onclick: () => app.refresh() }, 'Try again')));
      }
    } finally {
      refreshing = null;
      $('main').setAttribute('aria-busy', 'false');
    }
  })();
  return run.done;
};

function fillSelect(select, entries, value) {
  select.replaceChildren(...entries.map(([v, label]) => h('option', { value: v }, label)));
  select.value = value;
}

app.render = () => {
  const focusKey = document.activeElement?.dataset?.focus;
  fillSelect($('project-select'), app.projects.map((p) => [p.project_id, `${p.project_id} · ${p.name}`]), app.projectId);
  for (const button of document.querySelectorAll('[data-view]')) {
    if (button.dataset.view === app.view) button.setAttribute('aria-current', 'page');
    else button.removeAttribute('aria-current');
  }
  $('new-task').disabled = !app.data;
  $('filters').hidden = app.view !== 'board';
  if (!app.data) {
    $('sprint-tape').replaceChildren();
    $('main').replaceChildren(h('div', { class: 'empty' }, h('h2', {}, 'No projects yet'),
      h('p', {}, 'A project holds tasks, sprints and objectives under one key prefix.'),
      h('button', { type: 'button', class: 'btn primary', onclick: () => projectDialog(app) }, 'Create a project')));
    return;
  }
  const names = [...new Set(app.data.tasks.map((t) => t.assignee).filter(Boolean))].sort();
  if (!names.includes(app.filters.assignee)) app.filters.assignee = '';
  fillSelect($('filter-assignee'), [['', 'Anyone'], ...names.map((n) => [n, n])], app.filters.assignee);
  $('filter-count').textContent = `${visibleTasks(app).length} of ${app.data.tasks.length} tasks`;
  renderTape(app, $('sprint-tape'));
  const render = { board: renderBoard, sprint: renderSprint, okrs: renderObjectives, ops: renderOps }[app.view];
  $('main').replaceChildren(render(app));
  if (focusKey) document.querySelector(`[data-focus="${CSS.escape(focusKey)}"]`)?.focus({ preventScroll: true });
};

/** Publish view state so agents can follow along; coalesced behind in-flight load/refresh. */
let publishing = Promise.resolve();
let publishQueued = false;
let publishInFlight = false;
function publish() {
  if (app.demo || !app.data || !app.session) return;
  if (publishQueued) return;
  publishQueued = true;
  publishing = publishing.then(async () => {
    publishQueued = false;
    while (refreshing) {
      try { await refreshing.done; } catch { /* handled by refresh */ }
    }
    if (app.demo || !app.data || !app.session) return;
    const state = { active_project_id: app.projectId, active_view: app.view, active_id: app.selectedId };
    if (
      app.session.active_project_id === state.active_project_id &&
      app.session.active_view === state.active_view &&
      app.session.active_id === state.active_id
    ) {
      return;
    }
    publishInFlight = true;
    try {
      app.session = await app.api('session_state', {
        ...state, action: 'update', expected_revision: app.session.revision, actor: 'human',
      });
    } finally {
      publishInFlight = false;
    }
  }).catch(async (err) => {
    publishQueued = false;
    publishInFlight = false;
    if (err.isRevisionConflict) await app.refresh();
    else app.fail(err);
  });
}

app.setView = async (view) => {
  app.view = view;
  if (app.data) app.render();
  publish();
  if (view === 'ops' && app.data) {
    try {
      await loadOps();
      app.render();
    } catch (err) {
      app.fail(err);
    }
  }
};

function changeProject(projectId) {
  if (projectId === app.projectId) return;
  app.projectId = projectId;
  app.data = null;
  app.selectedId = '';
  resetFocus();
  Object.assign(app.ops, { preview: '', note: '', standup: null, audit: null, timebox: null });
  $('main').replaceChildren(h('p', { class: 'loading' }, 'Loading project…'));
  $('sprint-tape').replaceChildren();
}

app.switchProject = async (projectId) => {
  changeProject(projectId);
  await app.refresh();
  publish();
};

app.select = (taskId) => {
  app.selectedId = taskId;
  for (const card of document.querySelectorAll('[data-task]')) {
    const on = card.dataset.task === taskId;
    card.classList.toggle('selected', on);
    if (on) card.setAttribute('aria-current', 'true');
    else card.removeAttribute('aria-current');
  }
};

app.openTask = async (taskId) => {
  if (!app.data) return;
  if (taskId) app.select(taskId);
  try {
    await taskDialog(app, taskId);
  } catch (err) {
    app.fail(err);
  }
};

app.moveTask = (taskId, status) => {
  if (!app.data || app.demo) return;
  const task = app.data.tasks.find((t) => t.id === taskId);
  if (!task || task.status === status) return;
  app.select(taskId);
  app.mutate('task_update', { task_id: taskId, status }, `${taskId} moved`);
};

app.closeSprint = (sprint) => {
  const unfinished = app.data.tasks.filter((t) => t.sprint_id === sprint.sprint_id && t.status !== 'done').length;
  const dialog = $('dialog');
  dialog.replaceChildren(
    h('h2', { id: 'dialog-title' }, `Close ${sprint.name}?`),
    h('p', { class: 'meta' }, `${unfinished} unfinished tasks leave the sprint. A closed sprint cannot be reopened.`),
    h('div', { class: 'form-actions' },
      h('button', { type: 'button', class: 'btn', onclick: () => dialog.close() }, 'Keep open'),
      h('button', { type: 'button', class: 'btn danger', onclick: () => { dialog.close(); app.mutate('sprint_manage', { action: 'close', sprint_id: sprint.sprint_id }, 'Sprint closed'); } }, 'Close sprint')));
  dialog.showModal();
};

app.addStarterTasks = async () => {
  try {
    const project_id = app.projectId;
    let revision = app.data.revision;
    let previous = '';
    for (const [title, status] of [['Define the outcome and scope', 'todo'], ['Build the first slice', 'backlog'], ['Verify and ship', 'backlog']]) {
      const result = await app.api('task_create', { project_id, expected_revision: revision, title, status, depends_on: previous ? [previous] : [], actor: 'human' });
      revision = result.revision;
      previous = result.task.id;
    }
    await app.refresh();
  } catch (err) {
    app.fail(err);
  }
};

app.copy = async (text) => {
  try {
    await navigator.clipboard.writeText(text);
    app.toast('Copied');
  } catch {
    app.toast('Clipboard is unavailable here. Select the text and copy it.');
  }
};

function moveSelection(step) {
  const cards = [...document.querySelectorAll('[data-task]')];
  if (!cards.length) return;
  const at = cards.findIndex((c) => c.dataset.task === app.selectedId);
  const next = cards[at === -1 ? (step > 0 ? 0 : cards.length - 1) : (at + step + cards.length) % cards.length];
  app.select(next.dataset.task);
  next.focus();
  next.scrollIntoView({ block: 'nearest', inline: 'nearest' });
}

function onKey(event) {
  if (event.defaultPrevented || event.isComposing || event.target.isContentEditable) return;
  if ((event.ctrlKey || event.metaKey) && event.key.toLowerCase() === 'k') {
    event.preventDefault();
    if (!$('dialog').open) commandPalette(app);
    return;
  }
  if (event.ctrlKey || event.metaKey || event.altKey || $('dialog').open) return;
  if (event.target.matches('input, textarea, select')) {
    if (event.key === 'Escape') event.target.blur();
    return;
  }
  const key = event.key.toLowerCase();
  const selected = document.querySelector('[data-task][aria-current="true"]') && app.data?.tasks.find((t) => t.id === app.selectedId);
  let handled = true;
  if (key === 'c') app.openTask();
  else if (key === 'r') app.refresh();
  else if (VIEWS[Number(key) - 1]) app.setView(VIEWS[Number(key) - 1]);
  else if (key === '/') {
    app.setView('board');
    $('filter-text').focus();
  } else if (app.view === 'board' && (key === 'j' || key === 'k')) moveSelection(key === 'j' ? 1 : -1);
  else if (app.view === 'board' && (key === '[' || key === ']') && selected && !event.repeat) {
    const index = STATUSES.indexOf(selected.status) + (key === ']' ? 1 : -1);
    if (STATUSES[index]) app.moveTask(selected.id, STATUSES[index]);
  } else if (key === 'escape') app.select('');
  else handled = false;
  if (handled) event.preventDefault();
}

/** The host reports changes; reload only when the workspace really moved. */
async function syncFromHost() {
  if (app.demo || refreshing || publishInFlight || $('dialog').open || Date.now() - lastInvokeAt < 1500) return;
  if (document.activeElement.matches('input, textarea, select')) return;
  try {
    const session = await app.api('session_state', { action: 'get', limit: 12 });
    if (refreshing || $('dialog').open || document.activeElement.matches('input, textarea, select')) return;
    const previous = app.session;
    if (previous && session.workspace_revision === app.data?.workspace_revision && session.revision === previous.revision) return;
    // Follow an agent that moved the shared view or selection.
    if (previous && session.revision !== previous.revision && session.actor !== 'human') {
      if (session.active_project_id) changeProject(session.active_project_id);
      if (VIEWS.includes(session.active_view)) app.view = session.active_view;
      app.selectedId = session.active_id;
    }
    await app.refresh();
  } catch (err) {
    app.fail(err);
  }
}

function setConnection(state, label) {
  $('connection').dataset.state = state;
  $('connection').textContent = label;
}

function startDemo() {
  app.demo = true;
  app.projectId = '';
  setConnection('demo', 'Sample data');
  banner('Not connected to Agent Rocko Canvas. Showing a read-only sample.', true);
  app.refresh();
}

function goLive() {
  app.demo = false;
  app.projectId = '';
  app.data = null;
  banner('');
  setConnection('live', 'Live');
  app.refresh();
}

$('new-task').addEventListener('click', () => app.openTask());
$('new-project').addEventListener('click', () => projectDialog(app));
$('open-palette').addEventListener('click', () => commandPalette(app));
$('refresh').addEventListener('click', () => app.refresh());
$('banner-close').addEventListener('click', () => banner(''));
$('project-select').addEventListener('change', (e) => app.switchProject(e.target.value));
for (const button of document.querySelectorAll('[data-view]')) button.addEventListener('click', () => app.setView(button.dataset.view));
for (const [id, name] of [['filter-text', 'text'], ['filter-priority', 'priority'], ['filter-assignee', 'assignee']]) {
  $(id).addEventListener('input', (e) => {
    app.filters[name] = e.target.value;
    if (app.data) app.render();
  });
}
document.addEventListener('keydown', onKey);
document.addEventListener('visibilitychange', () => { if (!document.hidden) syncFromHost(); });
window.addEventListener('focus', syncFromHost);
setInterval(() => { if (!document.hidden) syncFromHost(); }, 15000);

if (window.parent === window) {
  startDemo();
} else {
  const fallback = setTimeout(startDemo, 2500);
  let initialized = false;
  bridge = connect(APP_ID, {
    onInit: () => {
      clearTimeout(fallback);
      if (initialized) return;
      initialized = true;
      goLive();
    },
    onState: syncFromHost,
  });
}
