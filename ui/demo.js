/** Read-only sample shown when the page is opened outside Agent Rocko Canvas. */
import { BridgeError } from './bridge.js';
import { localDate } from './dom.js';

const task = (n, title, status, priority, assignee, pts, due, blocked = []) => ({
  id: `RCK-${n}`, project_id: 'RCK', title, status, priority, assignee, estimate_pts: pts,
  due_date: due === null ? '' : localDate(due), sprint_id: n === 8 ? '' : 'RCK-S1', tags: [], depends_on: blocked,
  blocked_by: blocked, updated_at: '', completed_on: status === 'done' ? localDate(-3) : '', excerpt: '', description: '',
});

const tasks = [
  task(1, 'Freeze Q1 launch scope', 'done', 'high', 'Maya', 3, -4),
  task(2, 'Write install smoke test for Canvas apps', 'review', 'urgent', 'Devon', 5, 1),
  task(3, 'Draft launch announcement', 'in_progress', 'medium', 'Priya', 3, 3, ['RCK-2']),
  task(4, 'Harden tool timeout handling', 'in_progress', 'high', 'Devon', 8, 2),
  task(5, 'Publish operator runbook', 'todo', 'high', 'Maya', 3, 4),
  task(6, 'Record 90-second demo', 'todo', 'medium', 'Priya', 2, 6, ['RCK-3']),
  task(7, 'Go / no-go review', 'blocked', 'urgent', 'Maya', 2, 7, ['RCK-2', 'RCK-5']),
  task(8, 'Collect post-launch feedback themes', 'backlog', 'low', '', 3, null),
];

const burndown = Array.from({ length: 14 }, (_, i) => ({
  date: localDate(i - 5), ideal: Math.round((26 * (13 - i)) / 13 * 10) / 10, ...(i <= 5 ? { remaining: i < 2 ? 26 : 23 } : {}),
}));

const project = { project_id: 'RCK', name: 'Agent Rocko Q1 Launch Ops', revision: 1 };
const objective = (n, title, pct, krs) => ({
  objective_id: `RCK-O${n}`, title, period: 'Q1', progress_pct: pct,
  key_results: krs.map(([name, start, current, target, unit, progress], i) => ({
    key_result_id: `RCK-O${n}-K${i + 1}`, title: name, start_value: start, current_value: current, target_value: target, unit, progress_pct: progress,
  })),
});

const responses = {
  project_list: { projects: [project], total: 1 },
  project_get: {
    project, tasks, total_tasks: tasks.length, revision: 1, timeboxes: [],
    sprints: [{ sprint_id: 'RCK-S1', name: 'Sprint 1 · Launch readiness', goal: 'Pass go / no-go with a tested install path and a written rollback.',
      status: 'active', start_date: localDate(-5), end_date: localDate(8), committed_pts: 26, completed_pts: 3, task_count: 7, burndown }],
    objectives: [
      objective(1, 'Ship a launch nobody has to firefight', 62.8, [['Install smoke tests passing', 0, 7, 10, 'tests', 70], ['Open urgent defects', 9, 4, 0, 'bugs', 55.6]]),
      objective(2, 'Make the first run obviously useful', 52.2, [['Apps with starter content', 0, 3, 5, 'apps', 60], ['Median time to first successful tool call', 12, 8, 3, 'min', 44.4]]),
    ],
  },
  session_state: { revision: 1, workspace_revision: 1, active_project_id: 'RCK', active_view: 'board', active_id: '', actor: 'system', activity: [] },
  timebox_log: { today_minutes: 25, week_minutes: 75, by_task: [{ task_id: 'RCK-4', minutes: 50 }, { task_id: 'RCK-2', minutes: 25 }] },
  daily_standup: { markdown: '# Standup (sample)\n\n## In progress\n- RCK-4 Harden tool timeout handling — Devon\n\n## Blocked\n- RCK-7 Go / no-go review [waiting on RCK-2, RCK-5]' },
  dependency_audit: { cycles: [], overdue_critical: [], imbalance_flagged: false, imbalance_message: '', healthy: false, risk_count: 3, workload: [],
    blocked_by_predecessors: tasks.filter((t) => t.blocked_by.length).map((t) => ({ task_id: t.id, waiting_on: t.blocked_by })) },
  preflight: {
    storage_ok: true, journal_mode: 'wal', cycle_count: 0, audit_ready: true,
    today: localDate(), workspace_revision: 1,
    totals: { projects: 1, tasks: tasks.length, open_tasks: tasks.filter((t) => t.status !== 'done').length, sprints: 1, objectives: 2, timeboxes: 2 },
  },
};

export async function demoInvoke(tool, args = {}) {
  if (tool === 'task_list' && args.task_id) return { tasks: tasks.filter((t) => t.id === args.task_id), revision: 1 };
  const readOnly = responses[tool] && args.minutes === undefined && (args.action === undefined || args.action === 'get');
  if (readOnly) return structuredClone(responses[tool]);
  throw new BridgeError('This is a read-only sample. Open the app in Agent Rocko Canvas to make changes.', 'demo.read_only');
}
