/** Native <dialog> forms: task editor, project, sprint, objective, key result, command palette. */
import { h, field, options, STATUSES, PRIORITIES, LABELS } from './dom.js';

const dialog = () => document.getElementById('dialog');

function open(title, ...content) {
  const node = dialog();
  node.replaceChildren(
    h('div', { class: 'panel-head' }, h('h2', { id: 'dialog-title' }, title),
      h('button', { type: 'button', class: 'btn ghost', onclick: () => node.close() }, 'Close')),
    ...content);
  if (!node.open) node.showModal();
  // The autofocus attribute is ignored in cross-origin frames, so focus explicitly.
  node.querySelector('[data-autofocus]')?.focus();
}

/**
 * Field group whose failed save keeps the dialog (and the draft) open.
 * Deliberately not a <form>: a sandboxed frame without allow-forms never fires submit.
 */
function form(app, fields, submitLabel, onSubmit, extra = []) {
  const projectId = app.projectId;
  let expected = app.data?.revision;
  let workspace = app.session?.workspace_revision;
  const error = h('p', { class: 'form-error wide', role: 'alert' });
  const submit = h('button', { type: 'button', class: 'btn primary', disabled: app.demo }, submitLabel);
  const save = async () => {
    if (submit.disabled) return;
    error.textContent = '';
    submit.disabled = true;
    try {
      if (projectId !== app.projectId) throw new Error('Project changed. Reopen this dialog.');
      await onSubmit(error, expected, workspace);
    } catch (err) {
      if (err.isRevisionConflict) {
        await app.refresh();
        expected = app.data?.revision;
        workspace = app.session?.workspace_revision;
      }
      error.textContent = err.message;
    } finally {
      submit.disabled = app.demo;
    }
  };
  submit.addEventListener('click', save);
  return h('div', { class: 'form', role: 'group', 'aria-labelledby': 'dialog-title', onkeydown: (event) => {
    const enter = event.key === 'Enter' && !event.isComposing;
    if (enter && (event.ctrlKey || event.metaKey || event.target.matches('input:not([type="checkbox"])'))) {
      event.preventDefault();
      save();
    }
  } }, fields, error, h('div', { class: 'form-actions wide' }, extra, submit));
}

const input = (props) => h('input', { class: 'control', ...props });
const list = (text) => text.split(',').map((s) => s.trim()).filter(Boolean);

export async function taskDialog(app, taskId) {
  let original = { title: '', description: '', status: 'todo', priority: 'medium', assignee: '', tags: [], estimate_pts: 0, due_date: '', depends_on: [] };
  let revision = app.data.revision;
  if (taskId) {
    const result = await app.api('task_list', { task_id: taskId });
    if (dialog().open || result.tasks[0]?.project_id !== app.projectId) return;
    original = result.tasks[0];
    revision = result.revision;
  }
  const controls = {
    title: input({ maxlength: '160', value: original.title, required: true, 'data-autofocus': true }),
    description: h('textarea', { class: 'control', maxlength: '4000', value: original.description ?? '' }),
    status: h('select', { class: 'control', value: original.status }, options(STATUSES)),
    priority: h('select', { class: 'control', value: original.priority }, options(PRIORITIES)),
    assignee: input({ maxlength: '60', value: original.assignee }),
    estimate_pts: input({ type: 'number', min: '0', max: '100', value: String(original.estimate_pts) }),
    due_date: input({ type: 'date', value: original.due_date }),
    tags: input({ value: original.tags.join(', ') }),
    depends_on: input({ value: original.depends_on.join(', '), placeholder: 'RCK-2, RCK-5' }),
  };
  const read = () => ({
    title: controls.title.value.trim(),
    description: controls.description.value.trim(),
    status: controls.status.value,
    priority: controls.priority.value,
    assignee: controls.assignee.value.trim(),
    estimate_pts: Math.min(100, Math.max(0, Math.round(controls.estimate_pts.valueAsNumber || 0))),
    due_date: controls.due_date.value,
    tags: list(controls.tags.value).map((t) => t.toLowerCase()),
    depends_on: list(controls.depends_on.value).map((t) => t.toUpperCase()),
  });
  const before = read();

  // On a stale write: keep the draft, show what changed, and let the next Save apply only the user's edits.
  const explainConflict = async (error) => {
    const latest = await app.api('task_list', { task_id: taskId });
    const now = latest.tasks[0];
    const changed = Object.keys(before).filter((k) => String(now[k]) !== String(original[k]));
    revision = latest.revision;
    original = now;
    error.textContent = changed.length
      ? `This task changed while you were editing.\n${changed.map((k) => `${k} is now: ${String(now[k]) || '(empty)'}`).join('\n')}\nSave again to apply your edits, or Close to keep theirs.`
      : 'Another part of this project changed. Your draft is intact; save again.';
  };

  const save = async (error, expected_revision) => {
    const draft = read();
    if (!draft.title) throw new Error('Give the task a title.');
    try {
      if (taskId) {
        const patch = Object.fromEntries(Object.entries(draft).filter(([k, v]) => String(v) !== String(before[k])));
        if (Object.keys(patch).length) await app.api('task_update', { ...patch, task_id: taskId, expected_revision: revision, actor: 'human' });
      } else {
        // Keep the draft intact when the board changes.
        const result = await app.api('task_create', { ...draft, expected_revision, project_id: app.projectId, actor: 'human' });
        app.selectedId = result.task.id;
      }
    } catch (err) {
      if (!taskId || !err.isRevisionConflict) throw err;
      await explainConflict(error);
      return;
    }
    dialog().close();
    app.toast(taskId ? `${taskId} saved` : 'Task created');
    await app.refresh();
  };

  let armed = false;
  const remove = taskId ? h('button', { type: 'button', class: 'btn danger', disabled: app.demo, onclick: async (event) => {
    if (!armed) {
      armed = true;
      event.target.textContent = `Delete ${taskId} permanently?`;
      return;
    }
    armed = false;
    event.target.textContent = 'Delete';
    event.target.disabled = true;
    try {
      await app.api('task_update', { task_id: taskId, delete: true, expected_revision: revision, actor: 'human' });
      dialog().close();
      app.select('');
      await app.refresh();
    } catch (err) {
      const error = dialog().querySelector('.form-error');
      if (err.isRevisionConflict) error.textContent = 'The project changed. Reopen the task to review it before deleting.';
      else error.textContent = err.message;
    } finally {
      event.target.disabled = app.demo;
    }
  } }, 'Delete') : null;

  open(taskId ? `Edit ${taskId}` : 'New task', form(app, [
    field('Title', controls.title, true),
    field('Description', controls.description, true),
    field('Status', controls.status), field('Priority', controls.priority),
    field('Assignee', controls.assignee), field('Estimate (points)', controls.estimate_pts),
    field('Due date', controls.due_date), field('Tags, comma separated', controls.tags),
    field('Depends on (task ids)', controls.depends_on, true),
  ], taskId ? 'Save task' : 'Create task', save, [remove]));
}

export function projectDialog(app) {
  const name = input({ maxlength: '80', required: true, 'data-autofocus': true });
  const key = input({ maxlength: '8', placeholder: 'OPS', required: true });
  const target = input({ type: 'date' });
  const description = h('textarea', { class: 'control', maxlength: '1000' });
  open('New project', form(app, [field('Name', name, true), field('Key prefix', key), field('Target date', target), field('Description', description, true)],
    'Create project', async (_, projectRevision, expected_revision) => {
      const result = await app.api('project_create', { expected_revision, name: name.value, key: key.value, target_date: target.value, description: description.value, actor: 'human' });
      dialog().close();
      await app.switchProject(result.project.project_id);
    }));
}

export function sprintDialog(app) {
  if (!app.data) return;
  const hasActive = app.data.sprints.some((s) => s.status === 'active');
  const name = input({ maxlength: '80', value: `Sprint ${app.data.sprints.length + 1}`, 'data-autofocus': true });
  const goal = input({ maxlength: '300' });
  const start = input({ type: 'date' });
  const end = input({ type: 'date' });
  const activate = h('input', { type: 'checkbox' });
  activate.checked = !hasActive;
  activate.disabled = hasActive;
  open('New sprint', form(app, [field('Name', name, true), field('Goal', goal, true), field('Starts (default today)', start), field('Ends (default two weeks)', end),
    h('label', { class: 'check wide' }, activate, hasActive ? 'Close the active sprint before activating a new one' : 'Activate now')],
    'Create sprint', async (_, expected_revision) => {
      await app.api('sprint_manage', { expected_revision, action: 'create', project_id: app.projectId, name: name.value, goal: goal.value, start_date: start.value, end_date: end.value,
        activate: activate.checked, actor: 'human' });
      dialog().close();
      await app.refresh();
    }));
}

export function objectiveDialog(app) {
  const title = input({ maxlength: '160', 'data-autofocus': true });
  const period = input({ maxlength: '40', placeholder: 'Q1' });
  open('New objective', form(app, [field('Objective', title, true), field('Period', period, true)], 'Create objective', async (_, expected_revision) => {
    await app.api('okr_manage', { expected_revision, action: 'create_objective', project_id: app.projectId, title: title.value, period: period.value, actor: 'human' });
    dialog().close();
    await app.refresh();
  }));
}

export function keyResultDialog(app, objective) {
  const title = input({ maxlength: '160', 'data-autofocus': true });
  const start = input({ type: 'number', step: 'any', value: '0' });
  const target = input({ type: 'number', step: 'any' });
  const unit = input({ maxlength: '20' });
  open(`Key result for ${objective.objective_id}`, form(app, [field('Measure', title, true), field('Start value', start), field('Target value', target), field('Unit', unit, true)],
    'Add key result', async (_, expected_revision) => {
      if (!Number.isFinite(target.valueAsNumber)) throw new Error('Enter a target number.');
      await app.api('okr_manage', { expected_revision, action: 'add_key_result', project_id: app.projectId, objective_id: objective.objective_id, title: title.value,
        start_value: start.valueAsNumber || 0, target_value: target.valueAsNumber, unit: unit.value, actor: 'human' });
      dialog().close();
      await app.refresh();
    }));
}

export function commandPalette(app) {
  const commands = [
    ['New task', () => app.openTask()],
    ['New project', () => projectDialog(app)],
    ['New sprint', () => sprintDialog(app)],
    ['Go to Board', () => app.setView('board')],
    ['Go to Sprint', () => app.setView('sprint')],
    ['Go to Objectives', () => app.setView('okrs')],
    ['Go to Ops: standup, audit, focus, export', () => app.setView('ops')],
    ['Run preflight health check', () => { app.setView('ops'); app.runPreflight(); }],
    ['Refresh', () => app.refresh()],
    ...app.projects.map((p) => [`Switch to ${p.project_id} ${p.name}`, () => app.switchProject(p.project_id)]),
    ...(app.data?.tasks ?? []).map((t) => [`${t.id} ${t.title} · ${LABELS[t.status]}`, () => app.openTask(t.id)]),
  ];
  let matches = [];
  let index = 0;
  const results = h('div', { class: 'palette-list', role: 'listbox', id: 'palette-list', 'aria-label': 'Commands' });
  const query = input({ 'data-autofocus': true, role: 'combobox', 'aria-expanded': 'true', 'aria-controls': 'palette-list', 'aria-label': 'Type a command or task', placeholder: 'Type a command or task' });
  const run = (command) => { dialog().close(); command?.[1](); };
  const draw = () => {
    results.replaceChildren(...matches.map((command, i) => h('button', { type: 'button', role: 'option', id: `cmd-${i}`, tabindex: '-1',
      'aria-selected': String(i === index), onclick: () => run(command) }, command[0])));
    query.setAttribute('aria-activedescendant', matches.length ? `cmd-${index}` : '');
    results.children[index]?.scrollIntoView({ block: 'nearest' });
  };
  const search = () => {
    const needle = query.value.trim().toLowerCase();
    matches = commands.filter(([label]) => label.toLowerCase().includes(needle)).slice(0, 30);
    index = 0;
    draw();
  };
  query.addEventListener('input', search);
  query.addEventListener('keydown', (event) => {
    if (event.isComposing) return;
    if (event.key === 'ArrowDown' || event.key === 'ArrowUp') {
      event.preventDefault();
      index = (index + (event.key === 'ArrowDown' ? 1 : -1) + matches.length) % Math.max(matches.length, 1);
      draw();
    } else if (event.key === 'Enter') {
      event.preventDefault();
      if (matches[index]) run(matches[index]);
    }
  });
  open('Commands', h('div', { class: 'stack' }, query, results));
  search();
  query.focus();
}
