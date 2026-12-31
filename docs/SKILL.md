# Rocko Command Center — Agent Co-Drive Skill (`rocko-command-center`)

This operational skill teaches any Agent Rocko role (Master Rocko, sub-orchestrators, workers, and reviewers) how to co-drive **`rocko-command-center`** cleanly alongside a human operator in the Canvas UI.

## Core Rule: Drive via Typed Tools, Never UI Clicks

The host’s `context["db_path"]` takes precedence over directory defaults. Both the human's Canvas UI and every agent role operate on the same private SQLite database (`data/app.sqlite3`, using app-owned `cc_*` tables isolated from the host's `app_state` / `app_activity` tables). Always pass an informative `actor` string (for example `"master-rocko"`, `"sprint-planner"`, `"ops-worker"`, `"reviewer"`) so every timeline entry in the Activity panel tells the human exactly who acted.

### Three Revision Scopes

`rocko-command-center` tracks three separate monotonic integer revisions so independent activities do not create false conflicts:

1. **Project `revision`** (`cc_projects.revision`): guards `task_create`, `task_update`, `sprint_manage` (write actions), and `okr_manage` (write actions). `timebox_log` validates `expected_revision` against project `revision` if you pass it, **but does not increment project `revision`** so a running focus timer never invalidates someone's open task edit.
2. **Workspace `workspace_revision`** (`cc_meta.workspace_revision`): incremented by `project_create`, any project mutation, and `timebox_log` writes. Guards `project_create` when `expected_revision` is supplied. The Canvas UI watches `workspace_revision` to know when to reload.
3. **Session `revision`** (`cc_meta.session_revision`): guards `session_state` (`update` and `clear_activity`). Tracks shared `active_project_id`, `active_view`, `active_id`, and `activity` independently of project edits.

## 14-Tool Side-Effect Matrix

| Tool | Permissions | DB / Disk Effect | Activity Log | Project `revision` | Workspace `revision` | Session `revision` | `expected_revision` Scope |
| --- | --- | --- | --- | --- | --- | --- | --- |
| `preflight` | `data.read` | None (SQLite `quick_check`, WAL check, totals, cycle count) | None | No | No | No | N/A |
| `project_list` | `data.read` | None | None | No | No | No | N/A |
| `project_get` | `data.read` | None (tasks as cards with `excerpt`, sprints, OKRs, 10 timeboxes) | None | No | No | No | N/A |
| `task_list` | `data.read` | None (returns full `description` when `task_id` is passed) | None | No | No | No | N/A |
| `daily_standup` | `data.read` | None (computed brief + Markdown) | None | No | No | No | N/A |
| `dependency_audit` | `data.read` | None (Tarjan SCC cycles, holds, overdue critical, workload) | None | No | No | No | N/A |
| `project_create` | `data.read`, `data.write` | Inserts project; sets `active_project_id` | Appends `project_create` | Initializes `1` | **Yes** | **Yes** | `workspace_revision` |
| `task_create` | `data.read`, `data.write` | Inserts task + validates/inserts `cc_deps` (blocks cycles) | Appends `task_create` | **Yes** | **Yes** | No | Project `revision` |
| `task_update` | `data.read`, `data.write` | Updates task/deps or cascades `delete: true` (clears timebox `task_id`) | Appends `task_update` / `task_delete` | **Yes** | **Yes** | If deleting the selection | Project `revision` |
| `sprint_manage` (`list`, `report`) | `data.read`, `data.write` | None (read-only actions) | None | No | No | No | Ignored |
| `sprint_manage` (`create`, `activate`, `close`, `assign`, `unassign`) | `data.read`, `data.write` | Mutates `cc_sprints` & `cc_tasks.sprint_id`; `close` freezes metrics & unassigns unfinished tasks | Appends `sprint_<action>` | **Yes** | **Yes** | No | Project `revision` |
| `timebox_log` (no `minutes`) | `data.read`, `data.write` | None (returns today/7-day totals + recent sessions) | None | No | No | No | Ignored |
| `timebox_log` (with `minutes`) | `data.read`, `data.write` | Appends focus session to `cc_timeboxes` | Appends `timebox_log` | **No** | **Yes** | No | Project `revision` (optional) |
| `okr_manage` (`list`) | `data.read`, `data.write` | None (read-only action) | None | No | No | No | Ignored |
| `okr_manage` (write actions) | `data.read`, `data.write` | Creates/updates/deletes objectives or key results (`delete_objective` cascades KRs) | Appends `okr_<action>` | **Yes** | **Yes** | No | Project `revision` |
| `export_report` (`destination: "inline"`) | `data.read`, `workspace.write` | None (returns Markdown, CSV, or HTML inline) | None | No | No | No | N/A |
| `export_report` (`destination: "file"`) | `data.read`, `workspace.write` | Atomic publication of a unique `.part` file under `<workspace_or_data>/exports/` (blocks `C:`, `/mnt/c`, traversal, symlinks) | None | No | No | No | N/A |
| `session_state` (`action: "get"`) | `data.read`, `data.write` | None | None | No | No | No | N/A |
| `session_state` (`update`, `clear_activity`) | `data.read`, `data.write` | Updates `active_project_id`, `active_view`, `active_id`, `actor`; or clears `cc_activity` | Logs `note` or clears log | No | No | **Yes** | Session `revision` |

## Keyboard Triage & Canvas Co-Drive Guide

The Canvas UI is built for rapid keyboard triage and stays synchronized with agent tool calls:

| Shortcut | Scope | Action |
| --- | --- | --- |
| `1` / `2` / `3` / `4` | Global | Switch view: **Board** (`1`), **Sprint** (`2`), **Objectives** (`3`), **Ops** (`4`) |
| `Ctrl+K` (`Cmd+K`) | Global | Open Command Palette (jump to any command, project, task, or preflight check) |
| `C` | Global | Open **New task** dialog |
| `/` | Global | Jump to Board and focus search filter |
| `R` | Global | Refresh workspace from SQLite |
| `J` / `K` | Board view | Select next / previous task card |
| `[` / `]` | Board view (task selected) | Move selected task one lane left / right (`backlog` → `todo` → `in_progress` → `review` → `done` → `blocked`) |
| `Enter` / `Ctrl+Enter` | Dialogs | Save active form (sandbox-safe button dispatch, keeps draft on error/conflict) |
| `Esc` | Global / Inputs / Dialogs | Close dialog, blur input, or clear card selection |

When an agent updates `session_state` with `actor != "human"`, the Canvas UI follows the agent's `active_project_id`, `active_view`, and `active_id` on its next sync (unless the human currently has an open dialog or is actively typing in an input).

## Recommended Co-Drive Workflow

1. **Preflight & Orient**
   - Call `preflight` to verify SQLite WAL health, global totals, and zero dependency cycles.
   - Call `project_list` and `session_state` (`action: "get"`) to see which project, view, and task the human is currently focused on.
   - Call `project_get` for the target project and record its `revision`. If `truncated` is `true` or `len(tasks) < total_tasks`, page through `task_list` using `limit` and `next_offset`.

2. **Inspect Full Details Before Editing**
   - `project_get` and unfiltered `task_list` return compact task cards with `excerpt` (<= 140 chars) to stay comfortably within the host stdout budget.
   - Before editing a task's description or dependencies, call `task_list` with `{"task_id": "RCK-4"}` to fetch the full `description` and latest project `revision`.

3. **Mutate Cleanly with Optimistic Concurrency**
   - Pass `expected_revision` and an informative `actor` on every `task_create`, `task_update`, `sprint_manage` write, and `okr_manage` write.
   - Use `add_depends_on` / `remove_depends_on` on `task_update` for incremental dependency edits rather than replacing the whole `depends_on` array unless intentional.
   - Keep only one sprint `active` per project at a time (`sprint_manage` rejects activating a second active sprint until the current one is closed). Closing a sprint automatically carries unfinished tasks back to unassigned (`sprint_id = ""`) and freezes points, scope count and burndown. Velocity averages the latest eight closed sprints while the count includes all closed sprints.
   - For OKRs, `okr_manage` automatically calculates percentage progress for both **increasing** targets (`0 → 10`) and **decreasing** targets (`9 → 0` open bugs), clamped cleanly to `0%–100%`.

4. **Audit, Digest & Export**
   - Run `dependency_audit` before standups or sprint close to flag predecessor holds, overdue `urgent`/`high` tasks, unassigned work, and assignee workload imbalance.
   - Run `daily_standup` (optional `since_days`, default `3`, inclusive from that many local calendar days ago through today) for structured status buckets plus paste-ready Markdown.
   - Use `timebox_log` (with `minutes: 1..600`, optional `task_id`, `note`) to log deep-work sessions, or omit `minutes` to inspect daily and 7-day totals.
   - Use `export_report` (`format`: `"markdown"`, `"csv"`, or `"html"`) with `destination: "inline"` for chat replies or `destination: "file"` for atomic off-`C:` exports under `exports/`. Always pass `overwrite: true` only when intentionally replacing an existing export file.

5. **Guide the Human's Attention**
   - After finishing a triage pass or audit, call `session_state` (`action: "update"`, `active_project_id`, `active_view`, `active_id`, `note`, `actor`, `expected_revision`) so the Canvas UI highlights the exact view or task you want the human to review.

## Handling Optimistic Concurrency Conflicts

If a human or another agent mutates the project or session between your read and write, the tool fails closed with:

```json
{
  "ok": false,
  "error": {
    "code": "apps.revision_conflict",
    "message": "Project RCK changed since you read it (expected revision 4, current revision is 5). Re-read and retry."
  },
  "current_revision": 5
}
```

**Conflict Recovery Protocol:**
1. **Never blindly overwrite** with `current_revision` without re-reading.
2. Re-read the affected entity (`task_list` with `task_id`, `project_get`, or `session_state` with `action: "get"`).
3. Inspect what changed (for example, the human changed `priority` while you edited `title`), merge your delta cleanly so only your intended fields are sent, and retry once with the fresh `revision`.

## Role-Specific Guidance

- **Orchestrators (Master Rocko / Sub-Orchestrators):**
  - Start with `preflight`, `project_list`, `dependency_audit`, and `daily_standup` to build an operational plan without bumping revisions.
  - Create projects (`project_create`), structure milestones/dependencies (`task_create`), manage sprint boundaries (`sprint_manage`), and publish high-level focus pointers via `session_state` (`action: "update"`).
  - Never assign circular dependencies — validate dependency chains before fanning out tasks to workers.
- **Workers:**
  - Read your assigned task via `task_list` (`task_id`) to get full context and current `revision`.
  - Move tasks through `in_progress` → `review` (or `blocked` with clear notes) via `task_update` using `expected_revision`, log focus blocks with `timebox_log`, and update measurable Key Results via `okr_manage` (`update_key_result`) when benchmarks move.
  - Avoid mutating `session_state` view switching unless explicitly handing a result back to the human.
- **Reviewers:**
  - **Read-only tools after first-run schema setup and seeding:** `preflight`, `project_list`, `project_get`, `task_list`, `daily_standup`, `dependency_audit`, `sprint_manage` (`list`/`report`), `okr_manage` (`list`), `timebox_log` (without `minutes`), `export_report` (`destination: "inline"`), and `session_state` (`action: "get"`).
  - Only call mutating tools (`task_update` to move `review` → `done` or back to `in_progress`, or `session_state` `note`) when intentionally recording a review decision with `actor: "reviewer"`.

## Distilled Engineering Lessons

Record and preserve these invariants whenever maintaining or extending `rocko-command-center`:

1. **Respect the 36 KiB / 40 KiB Host Stdout Budget:** Agent Rocko's host runner enforces a `40,960` byte stdout ceiling. `src/main.py` trims large lists/strings down to `<= 36,000` bytes (`MAX_HOST_RESULT_BYTES`), declares only `truncated: true`, and keeps `task_list` pagination honest (`returned` and `next_offset`). Always keep list representations compact (`excerpt` vs full `description`).
2. **Isolate App Tables with `cc_` Prefixes:** Agent Rocko's host stores its own `app_state`, `app_activity`, and `app_jobs` tables inside `data/app.sqlite3`. Prefixing every app table with `cc_`, enabling `WAL`, `busy_timeout = 30000`, `foreign_keys = ON`, `temp_store = MEMORY`, and closing every connection in `try/finally` eliminates host collisions and Windows file locks.
3. **Closed Schemas Only:** `rocko_apps_contracts.py` strictly rejects unsupported JSON Schema keywords (`default`, `format`, `minLength`, `oneOf`, `nullable`, etc.) and requires `additionalProperties: false` plus `ok`/`error` in every tool's `output_schema`. Validate every manifest edit with `load_manifest_file`.
4. **Sandboxed Iframe Craft (`allow-scripts` Only):** Canvas iframes run with opaque origin, strict CSP, and without `allow-forms`. Never use `innerHTML`, inline `style`/`onclick`, or `<form>` submit handlers — build DOM nodes via `document.createElement` + `textContent` and dispatch dialog saves via explicit button clicks + `keydown` handlers.
5. **Off-`C:` & Injection-Safe Exports:** File exports must reject path traversal (`..`, folder separators), symlinks, Windows reserved device names (`CON`, `NUL`, `COM1`, `LPT1`), and any path on `C:` or WSL `/mnt/c`. CSV exports must neutralize spreadsheet formula prefixes (`=`, `+`, `-`, `@`, `\t`, `\r`), and HTML exports must escape all untrusted text and embed a locked-down CSP.
