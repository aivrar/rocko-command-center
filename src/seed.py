"""Starter workspace, dated relative to first launch so it always looks current."""
from __future__ import annotations

import json
import sqlite3
from datetime import timedelta

from storage import log_activity, meta_set, now_iso, today

# (title, description, status, priority, assignee, tags, points, due offset, in sprint, done offset)
_TASKS = (
    ("Freeze Q1 launch scope",
     "Lock the feature list and publish the cut line so nothing new lands without a trade.",
     "done", "high", "Maya", ["planning"], 3, -4, True, -3),
    ("Write install smoke test for Canvas apps",
     "Install a fresh app on a clean profile, open it in Canvas, run one read and one write tool.",
     "review", "urgent", "Devon", ["qa", "apps"], 5, 1, True, None),
    ("Draft launch announcement",
     "One page: what ships, who it is for, how to install. Needs the smoke test result.",
     "in_progress", "medium", "Priya", ["comms"], 3, 3, True, None),
    ("Harden tool timeout handling",
     "Terminate stuck tool processes and surface a clear error instead of a spinner.",
     "in_progress", "high", "Devon", ["runtime"], 8, 2, True, None),
    ("Publish operator runbook",
     "Rollback steps, log locations, and who is on point during launch week.",
     "todo", "high", "Maya", ["docs", "ops"], 3, 4, True, None),
    ("Record 90-second demo",
     "Show a human and an agent co-driving one board.",
     "todo", "medium", "Priya", ["comms"], 2, 6, True, None),
    ("Go / no-go review",
     "Final call. Requires the runbook and a passing smoke test.",
     "blocked", "urgent", "Maya", ["milestone"], 2, 7, True, None),
    ("Collect post-launch feedback themes",
     "Group the first week of reports into three themes for the next sprint.",
     "backlog", "low", "", ["research"], 3, None, False, None),
)

_DEPENDENCIES = ((3, 2), (7, 5), (7, 2), (6, 3))


def seed_starter(conn: sqlite3.Connection) -> None:
    day = today()
    stamp = now_iso()

    def rel(offset: int) -> str:
        return (day + timedelta(days=offset)).isoformat()

    conn.execute(
        "INSERT INTO cc_projects (id, name, description, target_date, task_seq, sprint_seq, okr_seq, created_at) "
        "VALUES ('RCK', 'Agent Rocko Q1 Launch Ops', ?, ?, ?, 1, 2, ?)",
        ("Everything between scope freeze and a calm launch day.", rel(21), len(_TASKS), stamp),
    )
    for seq, (title, desc, status, priority, assignee, tags, pts, due, sprinted, done) in enumerate(_TASKS, 1):
        conn.execute(
            "INSERT INTO cc_tasks (id, project_id, seq, title, description, status, priority, assignee, tags, "
            "estimate_pts, due_date, sprint_id, created_at, updated_at, completed_on) "
            "VALUES (?, 'RCK', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (f"RCK-{seq}", seq, title, desc, status, priority, assignee, json.dumps(tags), pts,
             "" if due is None else rel(due), "RCK-S1" if sprinted else "", stamp, stamp,
             "" if done is None else rel(done)),
        )
    for task, needs in _DEPENDENCIES:
        conn.execute("INSERT INTO cc_deps VALUES (?, ?)", (f"RCK-{task}", f"RCK-{needs}"))
    conn.execute(
        "INSERT INTO cc_sprints (id, project_id, seq, name, goal, status, start_date, end_date) "
        "VALUES ('RCK-S1', 'RCK', 1, 'Sprint 1 · Launch readiness', ?, 'active', ?, ?)",
        ("Pass go / no-go with a tested install path and a written rollback.", rel(-5), rel(8)),
    )

    objectives = (
        ("RCK-O1", 1, "Ship a launch nobody has to firefight",
         (("Install smoke tests passing", 0, 7, 10, "tests"),
          ("Open urgent defects", 9, 4, 0, "bugs"))),
        ("RCK-O2", 2, "Make the first run obviously useful",
         (("Apps with starter content", 0, 3, 5, "apps"),
          ("Median time to first successful tool call", 12, 8, 3, "min"))),
    )
    for objective_id, seq, title, results in objectives:
        conn.execute(
            "INSERT INTO cc_objectives (id, project_id, seq, title, period, kr_seq) VALUES (?, 'RCK', ?, ?, 'Q1', ?)",
            (objective_id, seq, title, len(results)),
        )
        for kr_seq, (kr_title, start, current, target, unit) in enumerate(results, 1):
            conn.execute(
                "INSERT INTO cc_key_results VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (f"{objective_id}-K{kr_seq}", objective_id, kr_seq, kr_title, start, current, target, unit),
            )

    for task_id, minutes, note, actor, offset in (
        ("RCK-4", 50, "Traced the hang to an unclosed pipe.", "human", -1),
        ("RCK-2", 25, "Drafted the smoke checklist.", "agent", 0),
    ):
        conn.execute(
            "INSERT INTO cc_timeboxes (project_id, task_id, minutes, note, actor, day, logged_at) "
            "VALUES ('RCK', ?, ?, ?, ?, ?, ?)",
            (task_id, minutes, note, actor, rel(offset), stamp),
        )
    meta_set(conn, "active_project_id", "RCK")
    meta_set(conn, "workspace_revision", 1)
    log_activity(conn, "system", "seed", "Created starter project RCK")
