"""Projects, tasks and the dependency graph."""
from __future__ import annotations

import json
import re
import sqlite3
from datetime import timedelta

from storage import (
    AppError, bump_workspace, check_revision, clean, log_activity, meta_get, meta_set,
    now_iso, parse_date, require_text, today, touch_project, workspace_revision,
)

STATUSES = ("backlog", "todo", "in_progress", "review", "done", "blocked")
PRIORITIES = ("urgent", "high", "medium", "low")
KEY_PATTERN = re.compile(r"^[A-Z][A-Z0-9]{1,7}\Z")
DUE_SOON_DAYS = 3


def resolve_project(conn: sqlite3.Connection, project_id: object = None) -> sqlite3.Row:
    """Look up a project by key; without one, use the active (else first) project."""
    wanted = clean(project_id).upper()
    if wanted:
        row = conn.execute("SELECT * FROM cc_projects WHERE id = ?", (wanted,)).fetchone()
        if row is None:
            raise AppError("projects.not_found", f"No project with id {wanted}")
        return row
    row = conn.execute(
        "SELECT * FROM cc_projects WHERE id = ?", (meta_get(conn, "active_project_id"),)
    ).fetchone() or conn.execute("SELECT * FROM cc_projects ORDER BY created_at, id LIMIT 1").fetchone()
    if row is None:
        raise AppError("projects.not_found", "No projects exist yet; call project_create first")
    return row


def task_row(conn: sqlite3.Connection, task_id: object) -> sqlite3.Row:
    wanted = clean(task_id).upper()
    row = conn.execute("SELECT * FROM cc_tasks WHERE id = ?", (wanted,)).fetchone()
    if row is None:
        raise AppError("tasks.not_found", f"No task with id {wanted or '(empty)'}")
    return row


def load_tasks(conn: sqlite3.Connection, project_id: str | None = None) -> list[dict]:
    """All tasks (optionally one project) with dependencies resolved, in seq order."""
    where, params = ("WHERE t.project_id = ?", (project_id,)) if project_id else ("", ())
    edges: dict[str, list[tuple[str, str]]] = {}
    for row in conn.execute(
        "SELECT d.task_id, d.depends_on, p.status FROM cc_deps d "
        "JOIN cc_tasks t ON t.id = d.task_id JOIN cc_tasks p ON p.id = d.depends_on "
        f"{where} ORDER BY p.seq", params,
    ):
        edges.setdefault(row["task_id"], []).append((row["depends_on"], row["status"]))
    tasks = []
    for row in conn.execute(f"SELECT t.* FROM cc_tasks t {where} ORDER BY t.project_id, t.seq", params):
        task = {key: row[key] for key in (
            "id", "project_id", "title", "description", "status", "priority", "assignee",
            "estimate_pts", "due_date", "sprint_id", "updated_at", "completed_on")}
        task["tags"] = json.loads(row["tags"])
        task["depends_on"] = [dep for dep, _ in edges.get(row["id"], [])]
        task["blocked_by"] = [] if row["status"] == "done" else [
            dep for dep, status in edges.get(row["id"], []) if status != "done"]
        tasks.append(task)
    return tasks


def card(task: dict) -> dict:
    """List representation: a short excerpt instead of the full description."""
    out = {key: value for key, value in task.items() if key != "description"}
    out["excerpt"] = " ".join(task["description"].split())[:140]
    return out


def sort_key(task: dict) -> tuple:
    return (
        task["status"] == "done", STATUSES.index(task["status"]), PRIORITIES.index(task["priority"]),
        task["due_date"] or "9999", int(task["id"].rsplit("-", 1)[1]),
    )


def full_task(conn: sqlite3.Connection, task_id: str, project_id: str) -> dict:
    return next(t for t in load_tasks(conn, project_id) if t["id"] == task_id)


def _project_summary(conn: sqlite3.Connection, row: sqlite3.Row) -> dict:
    counts = {status: 0 for status in STATUSES}
    for item in conn.execute(
        "SELECT status, COUNT(*) AS n FROM cc_tasks WHERE project_id = ? GROUP BY status", (row["id"],)
    ):
        counts[item["status"]] = item["n"]
    summary = {
        "project_id": row["id"], "name": row["name"], "description": row["description"],
        "target_date": row["target_date"], "revision": row["revision"],
        "task_total": sum(counts.values()), "counts": counts,
        "active_sprint_id": "", "active_sprint_name": "",
    }
    sprint = conn.execute(
        "SELECT id, name FROM cc_sprints WHERE project_id = ? AND status = 'active'", (row["id"],)
    ).fetchone()
    if sprint:
        summary["active_sprint_id"], summary["active_sprint_name"] = sprint["id"], sprint["name"]
    return summary


def project_list(store, args: dict, actor: str) -> dict:
    with store.read() as conn:
        rows = conn.execute("SELECT * FROM cc_projects ORDER BY created_at, id").fetchall()
        projects = [_project_summary(conn, row) for row in rows]
        return {"projects": projects, "total": len(projects), "workspace_revision": workspace_revision(conn)}


def project_create(store, args: dict, actor: str) -> dict:
    name = require_text(args.get("name"), "name")
    key = clean(args.get("key")).upper()
    if not KEY_PATTERN.match(key):
        raise AppError("apps.invalid_arguments", "key must be 2-8 characters: a letter, then letters or digits")
    target = parse_date(args.get("target_date"), "target_date")
    with store.write() as conn:
        check_revision(workspace_revision(conn), args.get("expected_revision"), "The workspace")
        if conn.execute("SELECT 1 FROM cc_projects WHERE id = ?", (key,)).fetchone():
            raise AppError("projects.duplicate_key", f"A project with key {key} already exists")
        conn.execute(
            "INSERT INTO cc_projects (id, name, description, target_date, created_at) VALUES (?, ?, ?, ?, ?)",
            (key, name, clean(args.get("description")), target, now_iso()),
        )
        meta_set(conn, "active_project_id", key)
        meta_set(conn, "active_id", "")
        meta_set(conn, "session_actor", actor)
        meta_set(conn, "session_revision", int(meta_get(conn, "session_revision", "1")) + 1)
        revision = bump_workspace(conn)
        log_activity(conn, actor, "project_create", f"{key} {name}")
        return {"project": _project_summary(conn, resolve_project(conn, key)),
                "revision": 1, "workspace_revision": revision}


def project_get(store, args: dict, actor: str) -> dict:
    from planning import recent_timeboxes, list_objectives, list_sprints

    with store.read() as conn:
        project = resolve_project(conn, args.get("project_id"))
        tasks = sorted(load_tasks(conn, project["id"]), key=sort_key)
        return {
            "project": _project_summary(conn, project),
            "tasks": [card(t) for t in tasks],
            "total_tasks": len(tasks),
            "sprints": list_sprints(conn, project["id"]),
            "objectives": list_objectives(conn, project["id"]),
            "timeboxes": recent_timeboxes(conn, project["id"], 10),
            "revision": project["revision"],
            "workspace_revision": workspace_revision(conn),
        }


def _tags(value: list | None) -> list[str]:
    seen: list[str] = []
    for raw in value or []:
        tag = clean(raw).lower()
        if tag and tag not in seen:
            seen.append(tag)
    return seen


def _set_dependencies(conn: sqlite3.Connection, task_id: str, project_id: str, wanted: list[str]) -> None:
    """Replace a task's predecessors, rejecting unknown, foreign, self and circular links."""
    deps: list[str] = []
    for raw in wanted:
        dep = task_row(conn, raw)
        if dep["id"] == task_id:
            raise AppError("tasks.dependency_cycle", f"{task_id} cannot depend on itself")
        if dep["project_id"] != project_id:
            raise AppError("tasks.invalid_dependency", f"{dep['id']} belongs to another project")
        if dep["id"] not in deps:
            deps.append(dep["id"])
            if len(deps) > 32:
                raise AppError("apps.invalid_arguments", "A task can have at most 32 dependencies")
    conn.execute("DELETE FROM cc_deps WHERE task_id = ?", (task_id,))
    stack, seen = list(deps), set()
    while stack:
        node = stack.pop()
        if node == task_id:
            raise AppError("tasks.dependency_cycle", f"That dependency would create a cycle through {task_id}")
        if node not in seen:
            seen.add(node)
            stack.extend(r[0] for r in conn.execute("SELECT depends_on FROM cc_deps WHERE task_id = ?", (node,)))
    conn.executemany("INSERT INTO cc_deps VALUES (?, ?)", [(task_id, dep) for dep in deps])


def task_create(store, args: dict, actor: str) -> dict:
    title = require_text(args.get("title"), "title")
    status = args.get("status", "backlog")
    due = parse_date(args.get("due_date"), "due_date")
    with store.write() as conn:
        project = resolve_project(conn, args.get("project_id"))
        check_revision(project["revision"], args.get("expected_revision"), f"Project {project['id']}")
        seq = project["task_seq"] + 1
        task_id = f"{project['id']}-{seq}"
        stamp = now_iso()
        conn.execute("UPDATE cc_projects SET task_seq = ? WHERE id = ?", (seq, project["id"]))
        conn.execute(
            "INSERT INTO cc_tasks (id, project_id, seq, title, description, status, priority, assignee, tags, "
            "estimate_pts, due_date, created_at, updated_at, completed_on) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (task_id, project["id"], seq, title, clean(args.get("description")), status,
             args.get("priority", "medium"), clean(args.get("assignee")), json.dumps(_tags(args.get("tags"))),
             args.get("estimate_pts", 0), due, stamp, stamp, today().isoformat() if status == "done" else ""),
        )
        _set_dependencies(conn, task_id, project["id"], args.get("depends_on", []))
        revision = touch_project(conn, project["id"])
        log_activity(conn, actor, "task_create", f"{task_id} {title}")
        return {"task": full_task(conn, task_id, project["id"]), "revision": revision}


def task_update(store, args: dict, actor: str) -> dict:
    with store.write() as conn:
        row = task_row(conn, args.get("task_id"))
        task_id, project_id = row["id"], row["project_id"]
        project = resolve_project(conn, project_id)
        check_revision(project["revision"], args.get("expected_revision"), f"Project {project_id}")

        if args.get("delete"):
            conn.execute("DELETE FROM cc_tasks WHERE id = ?", (task_id,))
            if meta_get(conn, "active_id") == task_id:
                meta_set(conn, "active_id", "")
                meta_set(conn, "session_actor", actor)
                meta_set(conn, "session_revision", int(meta_get(conn, "session_revision", "1")) + 1)
            conn.execute("UPDATE cc_timeboxes SET task_id = '' WHERE task_id = ?", (task_id,))
            revision = touch_project(conn, project_id)
            log_activity(conn, actor, "task_delete", f"{task_id} {row['title']}")
            return {"deleted": True, "task_id": task_id, "revision": revision}

        changes: dict[str, object] = {}
        if "title" in args:
            changes["title"] = require_text(args["title"], "title")
        for field in ("description", "assignee"):
            if field in args:
                changes[field] = clean(args[field])
        for field in ("status", "priority", "estimate_pts"):
            if field in args:
                changes[field] = args[field]
        if "tags" in args:
            changes["tags"] = json.dumps(_tags(args["tags"]))
        if "due_date" in args:
            changes["due_date"] = parse_date(args["due_date"], "due_date")
        if "status" in changes and changes["status"] != row["status"]:
            if row["status"] == "done" and conn.execute(
                    "SELECT 1 FROM cc_sprints WHERE id = ? AND status = 'closed'", (row["sprint_id"],)
            ).fetchone():
                changes["sprint_id"] = ""
            changes["completed_on"] = today().isoformat() if changes["status"] == "done" else ""

        dep_keys = ("depends_on", "add_depends_on", "remove_depends_on")
        relink = any(key in args for key in dep_keys)
        if not changes and not relink:
            raise AppError("apps.invalid_arguments", "Nothing to update: pass at least one field or delete=true")
        if relink:
            current = [r[0] for r in conn.execute("SELECT depends_on FROM cc_deps WHERE task_id = ?", (task_id,))]
            wanted = list(args.get("depends_on", current)) + list(args.get("add_depends_on", []))
            removed = {clean(x).upper() for x in args.get("remove_depends_on", [])}
            _set_dependencies(conn, task_id, project_id,
                              [d for d in wanted if clean(d).upper() not in removed])
        changes["updated_at"] = now_iso()
        assignments = ", ".join(f"{column} = ?" for column in changes)  # columns are fixed names above
        conn.execute(f"UPDATE cc_tasks SET {assignments} WHERE id = ?", (*changes.values(), task_id))
        revision = touch_project(conn, project_id)
        detail = f"{task_id} → {changes['status']}" if "status" in changes else f"{task_id} edited"
        log_activity(conn, actor, "task_update", detail)
        return {"task": full_task(conn, task_id, project_id), "task_id": task_id,
                "deleted": False, "revision": revision}


def matches_due(task: dict, due: str) -> bool:
    if due == "no_date":
        return not task["due_date"]
    if not task["due_date"] or task["status"] == "done":
        return False
    now = today()
    if due == "overdue":
        return task["due_date"] < now.isoformat()
    return now.isoformat() <= task["due_date"] <= (now + timedelta(days=DUE_SOON_DAYS)).isoformat()


def task_list(store, args: dict, actor: str) -> dict:
    with store.read() as conn:
        task_id = clean(args.get("task_id")).upper()
        if task_id:
            row = task_row(conn, task_id)
            project = resolve_project(conn, row["project_id"])
            if args.get("project_id") and clean(args["project_id"]).upper() != project["id"]:
                raise AppError("tasks.not_found", "Task is outside the requested project")
        else:
            project = resolve_project(conn, args["project_id"]) if args.get("project_id") else None
        tasks = load_tasks(conn, project["id"] if project else None)
        revision = project["revision"] if project else workspace_revision(conn)

    if task_id:
        tasks = [t for t in tasks if t["id"] == task_id]
    for field in ("status", "priority", "sprint_id"):
        if args.get(field):
            wanted = args[field].upper() if field == "sprint_id" else args[field]
            tasks = [t for t in tasks if t[field] == wanted]
    if "assignee" in args:
        wanted = clean(args["assignee"]).casefold()
        tasks = [t for t in tasks if t["assignee"].casefold() == wanted]
    if args.get("tag"):
        wanted = clean(args["tag"]).lower()
        tasks = [t for t in tasks if wanted in t["tags"]]
    if args.get("due"):
        tasks = [t for t in tasks if matches_due(t, args["due"])]
    needle = clean(args.get("text")).casefold()
    if needle:
        tasks = [t for t in tasks if needle in " ".join(
            (t["id"], t["title"], t["description"], t["assignee"], *t["tags"])).casefold()]

    tasks.sort(key=sort_key)
    offset, limit = args.get("offset", 0), args.get("limit", 50)
    page = tasks[offset:offset + limit]
    result = {"tasks": page if task_id else [card(t) for t in page], "total": len(tasks),
              "offset": offset, "returned": len(page), "revision": revision}
    if offset + len(page) < len(tasks):
        result["next_offset"] = offset + len(page)
    return result
