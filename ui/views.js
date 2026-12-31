/** Sprint tape, Kanban board, sprint charts and objectives. */
import { h, svg, STATUSES, LABELS, localDate, shortDate } from './dom.js';
import { sprintDialog, objectiveDialog, keyResultDialog } from './dialogs.js';

function priorityGlyph(priority) {
  const level = { urgent: 3, high: 3, medium: 2, low: 1 }[priority];
  const node = svg('svg', { viewBox: '0 0 12 12', class: `prio ${priority}`, role: 'img', 'aria-label': `${LABELS[priority]} priority` });
  [[0, 7, 5], [4.5, 4, 8], [9, 1, 11]].forEach(([x, y, height], i) => {
    node.append(svg('rect', { x, y, width: 3, height, rx: 1, class: i < level ? 'on' : '' }));
  });
  return node;
}

export function visibleTasks(app) {
  const { text, priority, assignee } = app.filters;
  const needle = text.trim().toLowerCase();
  return (app.data?.tasks ?? []).filter((t) =>
    (!priority || t.priority === priority)
    && (!assignee || t.assignee === assignee)
    && (!needle || `${t.id} ${t.title} ${t.excerpt} ${t.assignee} ${t.tags.join(' ')}`.toLowerCase().includes(needle)));
}

export function renderTape(app, host) {
  const sprint = app.data?.sprints.find((s) => s.status === 'active');
  if (!sprint) {
    host.replaceChildren(h('span', { class: 'meta' }, 'No active sprint.'),
      h('button', { type: 'button', class: 'btn', disabled: app.demo, onclick: () => sprintDialog(app) }, 'Start a sprint'));
    return;
  }
  const burndown = sprint.burndown ?? [];
  const today = localDate();
  const ticks = svg('svg', { class: 'tape-days', preserveAspectRatio: 'none', viewBox: `0 0 ${Math.max(burndown.length, 1) * 10} 16`, role: 'img',
    'aria-label': `Sprint runs ${sprint.start_date} to ${sprint.end_date}` });
  burndown.forEach((point, i) => {
    const kind = point.date === today ? ' today' : point.date < today ? ' past' : '';
    ticks.append(svg('rect', { x: i * 10 + 2, y: kind === ' today' ? 0 : 4, width: 6, height: kind === ' today' ? 16 : 8, class: `tick${kind}` }));
  });
  const daysLeft = burndown.filter((p) => p.date > today).length;
  host.replaceChildren(
    h('span', { class: 'tape-name' }, sprint.name),
    ticks,
    h('span', { class: 'tape-figure' }, h('strong', {}, String(sprint.committed_pts - sprint.completed_pts)), h('span', { class: 'meta' }, `of ${sprint.committed_pts} pts left`)),
    h('span', { class: 'meta' }, `${daysLeft} days after today · ends ${shortDate(sprint.end_date)}`),
  );
}

function taskCard(app, task) {
  const late = task.due_date && task.status !== 'done' && task.due_date < localDate();
  return h('button', {
    type: 'button',
    class: task.id === app.selectedId ? 'card selected' : 'card',
    'data-task': task.id,
    'data-focus': `task-${task.id}`,
    'aria-current': task.id === app.selectedId ? 'true' : undefined,
    draggable: app.demo ? 'false' : 'true',
    ondragstart: (e) => e.dataTransfer.setData('application/x-rocko-task', task.id),
    onclick: () => app.openTask(task.id),
    onfocus: () => app.select(task.id),
  },
  h('span', { class: 'card-row' }, priorityGlyph(task.priority), h('span', { class: 'key' }, task.id), h('span', { class: 'spacer' }),
    task.estimate_pts ? h('span', { class: 'meta' }, `${task.estimate_pts} pt`) : null),
  h('span', { class: 'card-title' }, task.title),
  h('span', { class: 'card-row' },
    task.blocked_by.length ? h('span', { class: 'chip hold' }, `Held by ${task.blocked_by.join(', ')}`) : null,
    task.due_date ? h('span', { class: late ? 'chip late' : 'chip' }, `${late ? 'Overdue' : 'Due'} ${shortDate(task.due_date)}`) : null,
    task.assignee ? h('span', { class: 'chip' }, task.assignee) : null,
    task.tags.slice(0, 3).map((tag) => h('span', { class: 'chip' }, `#${tag}`))));
}

export function renderBoard(app) {
  if (!app.data.tasks.length) {
    return h('div', { class: 'empty' },
      h('h2', {}, `${app.data.project.name} has no tasks yet`),
      h('p', {}, 'Add three starter tasks (scope, build, verify) linked in order, or write your own.'),
      h('div', { class: 'row' },
        h('button', { type: 'button', class: 'btn primary', disabled: app.demo, onclick: () => app.addStarterTasks() }, 'Add starter tasks'),
        h('button', { type: 'button', class: 'btn', onclick: () => app.openTask() }, 'New task')));
  }
  const tasks = visibleTasks(app);
  return h('div', { class: 'board' }, STATUSES.map((status) => {
    const items = tasks.filter((t) => t.status === status);
    const lane = h('section', { class: 'lane', 'aria-label': LABELS[status] },
      h('div', { class: 'lane-head' }, h('h3', {}, LABELS[status]), h('span', { class: 'lane-count' }, String(items.length))),
      items.length
        ? h('ul', {}, items.map((t) => h('li', {}, taskCard(app, t))))
        : h('p', { class: 'lane-empty' }, 'Nothing here'));
    lane.addEventListener('dragover', (e) => { e.preventDefault(); lane.classList.add('over'); });
    lane.addEventListener('dragleave', () => lane.classList.remove('over'));
    lane.addEventListener('drop', (e) => {
      e.preventDefault();
      lane.classList.remove('over');
      app.moveTask(e.dataTransfer.getData('application/x-rocko-task'), status);
    });
    return lane;
  }));
}

function burndownChart(points, committed) {
  const width = 600; const height = 220; const left = 32; const bottom = 24;
  const peak = Math.max(committed, ...points.map((p) => p.remaining ?? 0), 1);
  const x = (i) => left + (i * (width - left - 8)) / Math.max(points.length - 1, 1);
  const y = (v) => 8 + (1 - v / peak) * (height - bottom - 8);
  const path = (key) => points.map((p, i) => (p[key] === undefined ? null : `${x(i)},${y(p[key])}`)).filter(Boolean).join(' ');
  const actual = points.filter((p) => p.remaining !== undefined);
  const label = actual.length ? `${actual.at(-1).remaining} of ${committed} points remaining` : `${committed} points planned`;
  const chart = svg('svg', { class: 'chart', viewBox: `0 0 ${width} ${height}`, role: 'img', 'aria-label': `Burndown: ${label}` },
    svg('path', { class: 'axis', d: `M${left} 8V${height - bottom}H${width - 8}` }),
    svg('polyline', { class: 'ideal', points: path('ideal') }),
    svg('polyline', { class: 'actual', points: path('remaining') }));
  actual.forEach((p) => chart.append(svg('circle', { class: 'dot', r: 3, cx: x(points.indexOf(p)), cy: y(p.remaining) },
    svg('title', {}, `${p.date}: ${p.remaining} points remaining`))));
  const text = (content, tx, ty, anchor) => {
    const node = svg('text', { x: tx, y: ty, 'text-anchor': anchor });
    node.textContent = content;
    chart.append(node);
  };
  text(String(peak), left - 6, 14, 'end');
  text('0', left - 6, height - bottom, 'end');
  if (points.length) {
    text(shortDate(points[0].date), left, height - 6, 'start');
    text(shortDate(points.at(-1).date), width - 8, height - 6, 'end');
  }
  return chart;
}

export function renderSprint(app) {
  const { sprints, tasks } = app.data;
  const active = sprints.find((s) => s.status === 'active');
  const closed = sprints.filter((s) => s.status === 'closed').slice(0, 8).reverse();
  const average = closed.length ? Math.round(10 * closed.reduce((n, s) => n + s.completed_pts, 0) / closed.length) / 10 : 0;
  const unassigned = tasks.filter((t) => active && !t.sprint_id && t.status !== 'done').slice(0, 12);
  const stat = (value, label) => h('div', {}, h('span', { class: 'stat-value' }, String(value)), h('span', { class: 'stat-label' }, label));

  const current = h('section', { class: 'panel' },
    h('div', { class: 'panel-head' },
      h('h2', {}, active ? active.name : 'No active sprint'),
      h('div', { class: 'row' },
        h('button', { type: 'button', class: 'btn', disabled: app.demo, onclick: () => sprintDialog(app) }, 'New sprint'),
        active ? h('button', { type: 'button', class: 'btn', disabled: app.demo, onclick: () => app.closeSprint(active) }, 'Close sprint') : null)),
    active ? [
      h('p', { class: 'meta' }, active.goal || 'No goal written.'),
      h('div', { class: 'stats' }, stat(active.completed_pts, 'points done'), stat(active.committed_pts, 'points in scope'), stat(average, 'average velocity')),
      burndownChart(active.burndown ?? [], active.committed_pts),
      h('p', { class: 'meta' }, 'Solid: remaining points. Dashed: ideal pace.'),
    ] : h('p', { class: 'meta' }, 'Create a sprint or activate a planned one to see its burndown.'));

  const side = h('div', { class: 'stack' },
    h('section', { class: 'panel' }, h('h2', {}, 'All sprints'),
      sprints.length ? h('ul', { class: 'list' }, sprints.map((s) => h('li', {},
        h('span', { class: 'grow' }, s.name),
        h('span', { class: 'meta' }, `${s.status} · ${s.completed_pts}/${s.committed_pts} pts · ${shortDate(s.start_date)}–${shortDate(s.end_date)}`),
        s.status === 'planned' ? h('button', { type: 'button', class: 'btn', disabled: app.demo || Boolean(active), onclick: () => app.mutate('sprint_manage', { action: 'activate', sprint_id: s.sprint_id }, 'Sprint activated') }, 'Activate') : null)))
        : h('p', { class: 'meta' }, 'No sprints yet.')),
    active ? h('section', { class: 'panel' }, h('h2', {}, 'Not in this sprint'),
      unassigned.length ? h('ul', { class: 'list' }, unassigned.map((t) => h('li', {},
        h('span', { class: 'key' }, t.id), h('span', { class: 'grow' }, t.title),
        h('button', { type: 'button', class: 'btn', disabled: app.demo, 'aria-label': `Add ${t.id} to sprint`,
          onclick: () => app.mutate('sprint_manage', { action: 'assign', sprint_id: active.sprint_id, task_ids: [t.id] }, `${t.id} added`) }, 'Add'))))
        : h('p', { class: 'meta' }, 'No unassigned open tasks.')) : null);
  return h('div', { class: 'grid' }, current, side);
}

export function renderObjectives(app) {
  const { objectives } = app.data;
  const add = h('button', { type: 'button', class: 'btn primary', disabled: app.demo, onclick: () => objectiveDialog(app) }, 'New objective');
  if (!objectives.length) {
    return h('div', { class: 'empty' }, h('h2', {}, 'No objectives yet'),
      h('p', {}, 'Name the outcome, then add key results with a start and a target number.'), add);
  }
  return h('div', { class: 'stack' },
    h('div', { class: 'row' }, add),
    objectives.map((obj) => h('section', { class: 'panel' },
      h('div', { class: 'panel-head' },
        h('div', {}, h('span', { class: 'key' }, `${obj.objective_id} · ${obj.period || 'no period'}`), h('h2', {}, obj.title)),
        h('span', { class: 'stat-value' }, `${obj.progress_pct}%`)),
      h('div', {}, obj.key_results.map((kr) => {
        const input = h('input', { class: 'control num', type: 'number', step: 'any', value: String(kr.current_value), disabled: app.demo,
          'aria-label': `Current value of ${kr.title}`, 'data-focus': kr.key_result_id,
          onchange: (e) => {
            const value = e.target.valueAsNumber;
            if (Number.isFinite(value)) app.mutate('okr_manage', { action: 'update_key_result', key_result_id: kr.key_result_id, current_value: value }, 'Key result updated');
          } });
        return h('div', { class: 'kr' },
          h('div', {}, h('div', {}, kr.title), h('div', { class: 'meta' }, `${kr.start_value} → ${kr.target_value} ${kr.unit} · ${kr.progress_pct}%`)),
          input,
          h('progress', { max: '100', value: String(kr.progress_pct), 'aria-label': `${kr.title} progress` }));
      })),
      h('div', { class: 'row' }, h('button', { type: 'button', class: 'btn', disabled: app.demo, onclick: () => keyResultDialog(app, obj) }, 'Add key result')))));
}
