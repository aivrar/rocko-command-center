"""Tool registry: maps every manifest tool to its handler, plus session and preflight."""
from __future__ import annotations

import engine
import planning
import reports
from storage import (
    AppError, check_revision, clean, log_activity, meta_get, meta_set, today, workspace_revision,
)

VIEWS = ("board", "sprint", "okrs", "ops")


def _session_snapshot(conn, limit: int) -> dict:
    activity = [dict(row) for row in conn.execute(
        "SELECT at, actor, action, detail FROM cc_activity ORDER BY id DESC LIMIT ?", (limit,))]
    return {
        "revision": int(meta_get(conn, "session_revision", "1")),
        "workspace_revision": workspace_revision(conn),
        "active_project_id": meta_get(conn, "active_project_id"),
        "active_view": meta_get(conn, "active_view", "board"),
        "active_id": meta_get(conn, "active_id"),
        "actor": meta_get(conn, "session_actor", "system"),
        "activity": activity,
    }


def session_state(store, args: dict, actor: str) -> dict:
    action = args.get("action", "get")
    limit = args.get("limit", 20)
    if action == "get":
        with store.read() as conn:
            return _session_snapshot(conn, limit)
    with store.write() as conn:
        revision = int(meta_get(conn, "session_revision", "1"))
        check_revision(revision, args.get("expected_revision"), "Session state")
        if action == "clear_activity":
            conn.execute("DELETE FROM cc_activity")
        else:
            if args.get("active_project_id"):
                project_id = engine.resolve_project(conn, args["active_project_id"])["id"]
                if project_id != meta_get(conn, "active_project_id"):
                    meta_set(conn, "active_id", "")
                meta_set(conn, "active_project_id", project_id)
            if "active_view" in args:
                meta_set(conn, "active_view", args["active_view"])
            if "active_id" in args:
                meta_set(conn, "active_id", clean(args["active_id"]))
            if args.get("note"):
                log_activity(conn, actor, "note", clean(args["note"]))
        meta_set(conn, "session_actor", actor)
        meta_set(conn, "session_revision", revision + 1)
        return _session_snapshot(conn, limit)


def preflight(store, args: dict, actor: str) -> dict:
    with store.read() as conn:
        def count(sql: str) -> int:
            return conn.execute(sql).fetchone()[0]

        integrity = conn.execute("PRAGMA quick_check(1)").fetchone()[0]
        graph = {}
        for task, predecessor in conn.execute("SELECT task_id, depends_on FROM cc_deps"):
            graph.setdefault(task, []).append(predecessor)
        cycles = len(reports.find_cycles(graph))
        totals = {
            "projects": count("SELECT COUNT(*) FROM cc_projects"),
            "tasks": count("SELECT COUNT(*) FROM cc_tasks"),
            "open_tasks": count("SELECT COUNT(*) FROM cc_tasks WHERE status != 'done'"),
            "sprints": count("SELECT COUNT(*) FROM cc_sprints"),
            "objectives": count("SELECT COUNT(*) FROM cc_objectives"),
            "timeboxes": count("SELECT COUNT(*) FROM cc_timeboxes"),
        }
        return {
            "storage_ok": integrity == "ok",
            "journal_mode": conn.execute("PRAGMA journal_mode").fetchone()[0],
            "totals": totals,
            "cycle_count": cycles,
            "audit_ready": integrity == "ok" and totals["tasks"] > 0,
            "today": today().isoformat(),
            "workspace_revision": workspace_revision(conn),
        }


HANDLERS = {
    "project_list": engine.project_list,
    "project_create": engine.project_create,
    "project_get": engine.project_get,
    "task_create": engine.task_create,
    "task_update": engine.task_update,
    "task_list": engine.task_list,
    "sprint_manage": planning.sprint_manage,
    "daily_standup": reports.daily_standup,
    "timebox_log": planning.timebox_log,
    "okr_manage": planning.okr_manage,
    "dependency_audit": reports.dependency_audit,
    "export_report": reports.export_report,
    "session_state": session_state,
    "preflight": preflight,
}


def run(store, tool: str, arguments: dict, actor: str) -> dict:
    handler = HANDLERS.get(tool)
    if handler is None:
        raise AppError("apps.unknown_tool", f"Unknown tool: {tool}")
    return handler(store, arguments, actor)
