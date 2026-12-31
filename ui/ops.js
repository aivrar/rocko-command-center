/** Focus timer, standup digest, dependency audit, export and activity. */
import { h, field, options } from './dom.js';

export const timer = { minutes: 25, taskId: '', endsAt: 0, remaining: 25 * 60, handle: 0 };

function clock() {
  const left = timer.endsAt ? Math.max(0, Math.round((timer.endsAt - Date.now()) / 1000)) : timer.remaining;
  return `${String(Math.floor(left / 60)).padStart(2, '0')}:${String(left % 60).padStart(2, '0')}`;
}

function stopTimer() {
  if (timer.endsAt) timer.remaining = Math.max(0, Math.round((timer.endsAt - Date.now()) / 1000));
  timer.endsAt = 0;
  clearInterval(timer.handle);
}

export function resetFocus() {
  stopTimer();
  timer.taskId = '';
  timer.remaining = timer.minutes * 60;
}

function toggleTimer(app) {
  if (timer.endsAt) stopTimer();
  else {
    if (timer.remaining <= 0) timer.remaining = timer.minutes * 60;
    timer.endsAt = Date.now() + timer.remaining * 1000;
    timer.handle = setInterval(() => {
      const face = document.getElementById('timer-face');
      if (face) face.textContent = clock();
      if (Date.now() >= timer.endsAt) {
        stopTimer();
        app.toast('Focus block complete. Log it when ready.');
        app.render();
      }
    }, 500);
  }
  app.render();
}

function focusPanel(app) {
  const open = app.data.tasks.filter((t) => t.status !== 'done');
  const totals = app.ops.timebox;
  const manual = h('input', { class: 'control num', type: 'number', min: '1', max: '600', disabled: Boolean(timer.endsAt), value: String(timer.minutes), 'data-focus': 'focus-minutes',
    onchange: (e) => {
      timer.minutes = Math.min(600, Math.max(1, Math.round(e.target.valueAsNumber || 25)));
      if (!timer.endsAt) timer.remaining = timer.minutes * 60;
      app.render();
    } });
  const note = h('input', { class: 'control', maxlength: '300', value: app.ops.note, 'data-focus': 'focus-note',
    oninput: (e) => { app.ops.note = e.target.value; } });
  const task = h('select', { class: 'control', value: timer.taskId, 'data-focus': 'focus-task', onchange: (e) => { timer.taskId = e.target.value; } },
    h('option', { value: '' }, 'Project-level focus'), open.map((t) => h('option', { value: t.id }, `${t.id} ${t.title}`)));
  const elapsed = Math.round((timer.minutes * 60 - timer.remaining) / 60);

  return h('section', { class: 'panel' }, h('h2', {}, 'Focus block'),
    h('div', { class: 'row' },
      h('span', { class: 'timer', id: 'timer-face', role: 'timer' }, clock()),
      h('span', { class: 'spacer' }),
      h('button', { type: 'button', class: 'btn primary', 'data-focus': 'timer-toggle', onclick: () => toggleTimer(app) }, timer.endsAt ? 'Pause' : 'Start'),
      h('button', { type: 'button', class: 'btn', onclick: () => { stopTimer(); timer.remaining = timer.minutes * 60; app.render(); } }, 'Reset')),
    h('div', { class: 'form' }, field('Task', task, true), field('Minutes', manual), field('Note', note)),
    h('div', { class: 'row' }, h('button', { type: 'button', class: 'btn', disabled: app.demo, onclick: async () => {
      stopTimer();
      const spent = timer.remaining < timer.minutes * 60 ? Math.max(1, Math.round((timer.minutes * 60 - timer.remaining) / 60)) : timer.minutes;
      const args = { minutes: spent, note: app.ops.note };
      if (timer.taskId) args.task_id = timer.taskId;
      if (await app.mutate('timebox_log', args, `Logged ${spent} minutes`)) {
        app.ops.note = '';
        timer.remaining = timer.minutes * 60;
        app.render();
      }
    } }, 'Log focus'), elapsed > 0 ? h('span', { class: 'meta' }, `${elapsed} min elapsed`) : null),
    totals ? [
      h('div', { class: 'stats' },
        h('div', {}, h('span', { class: 'stat-value' }, String(totals.today_minutes)), h('span', { class: 'stat-label' }, 'minutes today')),
        h('div', {}, h('span', { class: 'stat-value' }, String(totals.week_minutes)), h('span', { class: 'stat-label' }, 'last 7 days'))),
      h('ul', { class: 'list' }, totals.by_task.slice(0, 5).map((row) => h('li', {},
        h('span', { class: 'grow' }, row.task_id || 'Project-level'), h('span', { class: 'meta' }, `${row.minutes} min`)))),
    ] : null);
}

function standupPanel(app) {
  const { standup } = app.ops;
  return h('section', { class: 'panel' },
    h('div', { class: 'panel-head' }, h('h2', {}, 'Standup'),
      standup ? h('button', { type: 'button', class: 'btn', onclick: () => app.copy(standup.markdown) }, 'Copy Markdown') : null),
    standup?.truncated ? h('p', { role: 'status' }, 'Partial digest. The report exceeded the size limit.') : null,
    standup ? h('pre', { tabindex: '0' }, standup.markdown) : h('p', { class: 'meta' }, 'Loading digest…'));
}

function auditPanel(app) {
  const { audit } = app.ops;
  const item = (chip, kind, text) => h('li', {}, h('span', { class: `chip ${kind}` }, chip), h('span', { class: 'grow' }, text));
  const rows = audit ? [
    audit.cycles.map((c) => item('Cycle', 'late', c.task_ids.join(', '))),
    audit.overdue_critical.map((t) => item('Overdue', 'late', `${t.id} ${t.title}`)),
    audit.blocked_by_predecessors.map((t) => item('Held', 'hold', `${t.task_id} waits on ${t.waiting_on.join(', ')}`)),
    audit.imbalance_flagged ? item('Load', 'hold', audit.imbalance_message) : null,
  ].flat().filter(Boolean) : [];
  return h('section', { class: 'panel' }, h('h2', {}, 'Dependency audit'),
    !audit ? h('p', { class: 'meta' }, 'Running audit…') : [
      h('p', { class: 'meta' }, audit.healthy ? 'No cycles, holds or overdue critical work.' : `${audit.risk_count} risks to clear`),
      audit.truncated ? h('p', { role: 'status' }, 'Only part of the audit fits here.') : null,
      h('ul', { class: 'list' }, rows),
      audit.workload.length ? h('ul', { class: 'list', 'aria-label': 'Workload' }, audit.workload.map((w) => h('li', {},
        h('span', { class: 'grow' }, w.assignee), h('span', { class: 'meta' }, `${w.open_tasks} tasks · ${w.open_pts} pts`)))) : null,
    ]);
}

function exportPanel(app) {
  const format = h('select', { class: 'control', 'aria-label': 'Export format', value: app.ops.format, 'data-focus': 'export-format',
    onchange: (e) => { app.ops.format = e.target.value; } },
    options(['markdown', 'csv', 'html'], { markdown: 'Markdown brief', csv: 'CSV task table', html: 'HTML dashboard' }));
  const overwrite = h('input', { type: 'checkbox', disabled: app.demo });
  const run = async (destination) => {
    const args = { format: app.ops.format, destination, project_id: app.projectId };
    if (destination === 'file') args.overwrite = overwrite.checked;

    try {
      const result = await app.api('export_report', args);
      if (app.projectId !== args.project_id) return;
      app.ops.preview = destination === 'file' ? `Saved ${result.path}` : result.content + (result.truncated ? '\n… preview truncated; save the file for the full report.' : '');
      app.render();
    } catch (err) {
      app.fail(err);
    }
  };
  return h('section', { class: 'panel' }, h('h2', {}, 'Export'),
    h('div', { class: 'row' }, format,
      h('button', { type: 'button', class: 'btn', disabled: app.demo, onclick: () => run('inline') }, 'Preview'),
      h('button', { type: 'button', class: 'btn', disabled: app.demo, onclick: () => run('file') }, 'Save file')),
    h('label', { class: 'check' }, overwrite, 'Replace existing report'),
    app.ops.preview ? h('pre', { tabindex: '0' }, app.ops.preview) : null);
}

function activityPanel(app) {
  const activity = app.session?.activity ?? [];
  return h('section', { class: 'panel' },
    h('div', { class: 'panel-head' }, h('h2', {}, 'Activity'),
      h('button', { type: 'button', class: 'btn ghost', disabled: app.demo || !activity.length,
        onclick: () => app.mutate('session_state', { action: 'clear_activity' }, 'Activity cleared') }, 'Clear')),
    activity.length ? h('ul', { class: 'list' }, activity.slice(0, 12).map((a) => h('li', {},
      h('span', { class: 'chip' }, a.actor), h('span', { class: 'grow' }, `${a.action.replaceAll('_', ' ')} · ${a.detail}`),
      h('span', { class: 'meta' }, new Date(a.at).toLocaleTimeString(undefined, { hour: '2-digit', minute: '2-digit' })))))
      : h('p', { class: 'meta' }, 'Changes by you and by agents show up here.'));
}

function preflightPanel(app) {
  const info = app.ops.preflight;
  const totals = info?.totals;
  return h('section', { class: 'panel' },
    h('div', { class: 'panel-head' }, h('h2', {}, 'Workspace health'),
      h('button', { type: 'button', class: 'btn ghost', onclick: () => app.runPreflight() }, 'Run preflight')),
    !info ? h('p', { class: 'meta' }, 'Checking storage and graph integrity…') : [
      h('p', { class: 'meta' }, `${info.storage_ok ? 'SQLite OK' : 'Storage issue'} · ${info.journal_mode.toUpperCase()} · ${info.cycle_count} cycles · rev ${info.workspace_revision}`),
      totals ? h('div', { class: 'stats' },
        h('div', {}, h('span', { class: 'stat-value' }, String(totals.projects)), h('span', { class: 'stat-label' }, 'projects')),
        h('div', {}, h('span', { class: 'stat-value' }, String(totals.open_tasks)), h('span', { class: 'stat-label' }, 'open tasks')),
        h('div', {}, h('span', { class: 'stat-value' }, String(totals.sprints)), h('span', { class: 'stat-label' }, 'sprints')),
        h('div', {}, h('span', { class: 'stat-value' }, String(totals.objectives)), h('span', { class: 'stat-label' }, 'objectives'))) : null,
    ]);
}

export function renderOps(app) {
  return h('div', { class: 'grid' },
    h('div', { class: 'stack' }, standupPanel(app), auditPanel(app), exportPanel(app)),
    h('div', { class: 'stack' }, focusPanel(app), activityPanel(app), preflightPanel(app)));
}
