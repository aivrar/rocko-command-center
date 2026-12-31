![Rocko Command Center — Official Agent Rocko App](docs/hero.png)

<div align="center">
  <h1>Rocko Command Center</h1>

  <p><strong>Keyboard-first daily operations HQ for humans and Agent Rocko roles — uniting multi-project Kanban boards, sprint velocity &amp; burndown charts, measurable OKRs, focus timeboxes, dependency cycle audits, standup digests, and safe off-<code>C:</code> reports.</strong></p>

</div>

---

## Overview

**Rocko Command Center** (`v0.1.1`) is an MIT-licensed, zero-bloat Tier 2 [**Agent Rocko**](https://github.com/aivrar/AgentRocko) app designed for human + agent daily operations co-driving inside Agent Rocko's sandboxed Canvas.

- **Zero External Dependencies:** Pure Python 3.14 standard library backend (`requirements: []`, `isolate_from_shared: true`) and vanilla ES-module Canvas UI (`ui/`) — works completely offline with zero npm, pip, or CDN downloads.
- **Four Focused Operations Views:**
  1. **Board (`1`):** Six-lane Kanban (`Backlog`, `To do`, `In progress`, `In review`, `Done`, `Blocked`) with live sprint day-tick tape, drag-and-drop, instant text/priority/assignee filtering, and full keyboard triage (`J`/`K` select, `[`/`]` move lanes, `C` create, `/` search, `Ctrl+K` command palette).
  2. **Sprint (`2`):** Active sprint burndown SVG chart (ideal pace vs. remaining points), velocity across closed sprints, 1-click backlog assignment, and safe sprint closure that freezes history and carries unfinished work cleanly back to the backlog.
  3. **Objectives (`3`):** Objectives and measurable Key Results with automatic percentage progress for both increasing (`0 → 10`) and decreasing (`9 → 0`) targets, inline numeric updates, and progress bars.
  4. **Ops (`4`):** Daily standup digest (with 1-click Markdown copy), Tarjan SCC dependency & workload imbalance audit, built-in Pomodoro/focus timebox timer with daily & 7-day allocation breakdowns, inline/file report exporter (`Markdown`, `CSV`, `HTML`), shared human + agent Activity timeline, and live Workspace Health preflight checks.
- **Conflict-Safe Human + Agent Co-Driving:** Optimistic concurrency (`expected_revision`) across project, workspace, and session scopes prevents silent overwrites. When an agent edits a task while a human has the editor open, the dialog preserves the human's draft, explains the exact changed fields, and applies only the user's delta on re-save.
- **Strict Sandbox Security & Portable Storage:** Strict CSP with zero inline scripts/styles, zero `innerHTML` XSS vectors, isolated `cc_*` SQLite WAL tables (`PRAGMA temp_store = MEMORY`, `foreign_keys = ON`), CSV formula-injection neutralization, and off-`C:` / off-`/mnt/c` atomic file exports. Opens with a read-only sample dataset when viewed standalone outside Agent Rocko Canvas.

## 14 Typed Agent & UI Tools

All 14 tools are declared with closed JSON Schemas in [`rocko-app.json`](rocko-app.json) and wired cleanly through [`ui/bridge.js`](ui/bridge.js) and [`ui/app.js`](ui/app.js):

| Tool | Permissions | Purpose |
| --- | --- | --- |
| `project_list` | `data.read` | List projects with per-status task counts, active sprint, and workspace revision |
| `project_create` | `data.read`, `data.write` | Create a new project with a 2–8 char key prefix, description, and target date |
| `project_get` | `data.read` | Fetch a project's task cards (`excerpt`), sprints + active burndown, OKRs, and recent timeboxes |
| `task_create` | `data.read`, `data.write` | Create a task with status, priority, assignee, tags, estimate points, due date, and cycle-checked dependencies |
| `task_update` | `data.read`, `data.write` | Patch fields, move status, add/remove/replace dependencies, or cascade-delete a task |
| `task_list` | `data.read` | Filter and paginate tasks by project, status, priority, assignee, tag, sprint, due state, or text (`task_id` returns full `description`) |
| `sprint_manage` | `data.read`, `data.write` | `list`, `create`, `activate`, `close`, `assign`, `unassign`, and `report` sprints with velocity and burndown |
| `daily_standup` | `data.read` | Generate completed, in-progress, blocked, and due-soon buckets plus paste-ready Markdown |
| `timebox_log` | `data.read`, `data.write` | Log a focus block (`1–600` min) or read daily, 7-day, per-task, and per-actor totals |
| `okr_manage` | `data.read`, `data.write` | Create, update, list, or delete Objectives and Key Results with auto progress (supports decreasing targets) |
| `dependency_audit` | `data.read` | Detect dependency cycles (Tarjan SCC), predecessor holds, overdue critical tasks, and assignee workload imbalance |
| `export_report` | `data.read`, `workspace.write` | Export a Markdown sprint brief, formula-safe CSV table, or self-contained HTML dashboard (inline or atomic off-`C:` file) |
| `session_state` | `data.read`, `data.write` | Read or update shared `active_project_id`, `active_view`, `active_id`, and bounded `activity` timeline |
| `preflight` | `data.read` | Verify SQLite integrity (`quick_check`), WAL mode, global totals, and cross-project dependency cycle count |

See [`docs/SKILL.md`](docs/SKILL.md) for the complete 14-tool side-effect matrix, keyboard triage guide, concurrency recovery protocol, and role guidance for Master Rocko, workers, and reviewers.

## Architecture

```text
rocko-command-center/
├── rocko-app.json            # Tier 2 manifest & closed JSON schemas for all 14 tools
├── LICENSE                   # MIT License (Copyright 2026 aivrar)
├── README.md                 # App overview, tool reference & local test guide
├── docs/
│   ├── SKILL.md              # Gold-standard agent co-drive operational skill
│   └── hero.png              # Hero banner artwork
├── src/
│   ├── __init__.py           # Backend package marker
│   ├── main.py               # Host invoke(), CLI flags, stdin JSON/JSONL & 36 KiB stdout fit()
│   ├── storage.py            # Private SQLite WAL store (cc_* tables), revisions & activity log
│   ├── seed.py               # Relative-dated starter workspace ("RCK" launch ops)
│   ├── engine.py             # Projects, tasks, filtering, pagination & write-time cycle guard
│   ├── planning.py           # Sprints (velocity/burndown), OKRs & focus timeboxes
│   ├── reports.py            # Daily standup, Tarjan dependency audit & safe off-C: exports
│   └── tools.py              # 14-tool handler registry, session_state & preflight
├── ui/
│   ├── index.html            # Strict-CSP semantic Canvas shell (zero inline scripts/styles)
│   ├── styles.css            # Obsidian dark design system with tabular figures & concentric radii
│   ├── bridge.js             # rocko-app-bridge v1 postMessage client
│   ├── dom.js                # XSS-safe DOM/SVG builders (text nodes only, zero innerHTML)
│   ├── app.js                # State controller, optimistic mutations, sync loop & keyboard triage
│   ├── views.js              # Sprint tape, 6-lane Kanban board, burndown SVG & OKRs
│   ├── ops.js                # Focus timer, standup, dependency audit, export, activity & health
│   ├── dialogs.js            # Native <dialog> editors & Ctrl+K command palette
│   └── demo.js               # Read-only sample data for standalone browser previews
└── tests/
    └── test_app.py           # Comprehensive pytest suite (manifest, 14 tools, concurrency, CSP)
```

## Install in Agent Rocko

1. Open [**Agent Rocko**](https://github.com/aivrar/AgentRocko) and navigate to **Apps → Discover**.
2. Search for `rocko-command-center` (or install from a local folder) and click **Install**.
3. Click **Open in Canvas** to start co-driving projects, sprints, OKRs, and daily ops alongside Agent Rocko.

## Local Verification & Testing

Run the full automated test suite (on Windows, pin `TEMP`/`TMP` off `C:`):

```powershell
$env:TEMP = 'E:\AgentRocko_tmp\temp'
$env:TMP = 'E:\AgentRocko_tmp\temp'
python -m pytest -q
```

On Linux / macOS:

```bash
python -m pytest -q
```

### Quick CLI & Stdin Smoke Checks

```bash
# List all 14 declared tools
python src/main.py --list-tools

# Run a single tool against a temporary data directory
python src/main.py --data-dir ./data/smoke --tool preflight --arguments '{}'

# Invoke over stdin JSON envelope (host protocol v1)
printf '{"protocol":1,"job_id":"job-1","tool":"daily_standup","arguments":{}}\n' | python src/main.py --data-dir ./data/smoke

# Verify JavaScript syntax across all UI ES modules
for f in ui/*.js; do node --check "$f"; done
```

## License

MIT — see [LICENSE](LICENSE).
