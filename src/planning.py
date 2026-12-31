"""Sprints (velocity and burndown), OKRs and focus timeboxes."""
from __future__ import annotations

import json
import sqlite3
from datetime import date, timedelta

from engine import load_tasks, resolve_project, task_row
from storage import (
    AppError, bump_workspace, check_revision, clean, log_activity, now_iso, parse_date,
    meta_set, require_text, today, touch_project,
)

MAX_SPRINT_DAYS = 60
SPRINT_WRITES = ("create", "activate", "close", "assign", "unassign")


# ---------------------------------------------------------------- sprints

def _burndown(sprint: sqlite3.Row, tasks: list[dict]) -> list[dict]:
    """Ideal line for every day; actual remaining points only up to today."""
    start, end = date.fromisoformat(sprint["start_date"]), date.fromisoformat(sprint["end_date"])
    committed = sum(t["estimate_pts"] for t in tasks)
    days = (end - start).days + 1
    as_of = today()
    series = []
    for index in range(days):
        day = start + timedelta(days=index)
        ideal = committed * (1 - index / (days - 1)) if days > 1 else 0.0
        point = {"date": day.isoformat(), "ideal": round(ideal, 1)}
        if day <= as_of and sprint["status"] != "planned":
            burned = sum(t["estimate_pts"] for t in tasks
                         if t["status"] == "done" and t["completed_on"] and t["completed_on"] <= day.isoformat())
            point["remaining"] = committed - burned
        series.append(point)
    return series


def _sprint_view(sprint: sqlite3.Row, tasks: list[dict]) -> dict:
    out = {key: sprint[key] for key in ("status", "name", "goal", "start_date", "end_date")}
    out["sprint_id"] = sprint["id"]
    if sprint["status"] == "closed":
        out["committed_pts"], out["completed_pts"] = sprint["committed_pts"], sprint["completed_pts"]
        # Older databases have no snapshot for sprints closed before this version.
        out["task_count"] = (sprint["scope_count"] if sprint["scope_count"] is not None
                             else sum(1 for t in tasks if t["sprint_id"] == sprint["id"]))
    else:
        mine = [t for t in tasks if t["sprint_id"] == sprint["id"]]
        out["committed_pts"] = sum(t["estimate_pts"] for t in mine)
        out["completed_pts"] = sum(t["estimate_pts"] for t in mine if t["status"] == "done")
        out["task_count"] = len(mine)
    return out


_SPRINT_QUERY = (
    "SELECT s.*, CAST(m.value AS INTEGER) AS scope_count FROM cc_sprints s "
    "LEFT JOIN cc_meta m ON m.key = 'scope:' || s.id "
    "LEFT JOIN cc_meta closed ON closed.key = 'closed:' || s.id "
)


_SPRINT_ORDER = "ORDER BY status = 'active' DESC, status = 'planned' DESC, CAST(closed.value AS INTEGER) DESC, seq DESC"


def list_sprints(conn: sqlite3.Connection, project_id: str) -> list[dict]:
    """Open sprints first, then most recently closed. Legacy closures fall back to sequence."""
    tasks = load_tasks(conn, project_id)
    out = []
    for sprint in conn.execute(_SPRINT_QUERY + "WHERE project_id = ? " + _SPRINT_ORDER, (project_id,)):
        view = _sprint_view(sprint, tasks)
        if sprint["status"] == "active":
            view["burndown"] = _burndown(sprint, [t for t in tasks if t["sprint_id"] == sprint["id"]])
        out.append(view)
    return out


def _velocity(sprints: list[dict]) -> dict:
    all_closed = [s for s in reversed(sprints) if s["status"] == "closed"]
    closed = all_closed[-8:]
    history = [{k: s[k] for k in ("sprint_id", "name", "committed_pts", "completed_pts")} for s in closed]
    average = sum(s["completed_pts"] for s in closed) / len(closed) if closed else 0
    return {"average_completed_pts": round(average, 1), "closed_sprints": len(all_closed), "history": history}


def _sprint_row(conn: sqlite3.Connection, project_id: str, sprint_id: object, fallback: bool) -> sqlite3.Row | None:
    wanted = clean(sprint_id).upper()
    if wanted:
        row = conn.execute(_SPRINT_QUERY + "WHERE id = ? AND project_id = ?",
                           (wanted, project_id)).fetchone()
        if row is None:
            raise AppError("sprints.not_found", f"No sprint {wanted} in project {project_id}")
        return row
    if not fallback:
        raise AppError("apps.invalid_arguments", "sprint_id is required for this action")
    return conn.execute(
        _SPRINT_QUERY + "WHERE project_id = ? " + _SPRINT_ORDER + " LIMIT 1",
        (project_id,),
    ).fetchone()


def _activate(conn: sqlite3.Connection, project_id: str, sprint_id: str) -> None:
    other = conn.execute("SELECT id FROM cc_sprints WHERE project_id = ? AND status = 'active'",
                         (project_id,)).fetchone()
    if other and other["id"] != sprint_id:
        raise AppError("sprints.already_active", f"Close {other['id']} before activating another sprint")
    conn.execute("UPDATE cc_sprints SET status = 'active' WHERE id = ?", (sprint_id,))


def _sprint_write(conn, project, args: dict, actor: str) -> tuple[str, list[str]]:
    action, project_id = args["action"], project["id"]
    if action == "create":
        name = require_text(args.get("name"), "name")
        start = parse_date(args.get("start_date"), "start_date") or today().isoformat()
        end = parse_date(args.get("end_date"), "end_date")
        if not end:
            if date.fromisoformat(start) > date.max - timedelta(days=13):
                raise AppError("apps.invalid_arguments", "Provide an explicit end_date for this start_date")
            end = (date.fromisoformat(start) + timedelta(days=13)).isoformat()
        length = (date.fromisoformat(end) - date.fromisoformat(start)).days
        if not 0 <= length < MAX_SPRINT_DAYS:
            raise AppError("apps.invalid_arguments",
                           f"end_date must be on or after start_date, within {MAX_SPRINT_DAYS} days")
        seq = project["sprint_seq"] + 1
        sprint_id = f"{project_id}-S{seq}"
        conn.execute("UPDATE cc_projects SET sprint_seq = ? WHERE id = ?", (seq, project_id))
        conn.execute(
            "INSERT INTO cc_sprints (id, project_id, seq, name, goal, status, start_date, end_date) "
            "VALUES (?, ?, ?, ?, ?, 'planned', ?, ?)",
            (sprint_id, project_id, seq, name, clean(args.get("goal")), start, end))
        _assign(conn, project_id, sprint_id, args.get("task_ids", []))
        if args.get("activate"):
            _activate(conn, project_id, sprint_id)
        return sprint_id, []

    sprint = _sprint_row(conn, project_id, args.get("sprint_id"), fallback=False)
    sprint_id = sprint["id"]
    if sprint["status"] == "closed":
        raise AppError("sprints.closed", f"{sprint_id} is closed and cannot be changed")
    if action == "activate":
        _activate(conn, project_id, sprint_id)
    elif action in ("assign", "unassign"):
        if not args.get("task_ids"):
            raise AppError("apps.invalid_arguments", "task_ids is required for this action")
        _assign(conn, project_id, sprint_id if action == "assign" else "", args["task_ids"],
                only_from=None if action == "assign" else sprint_id)
    else:  # close
        if sprint["status"] != "active":
            raise AppError("sprints.not_active", f"Only the active sprint can be closed; {sprint_id} is planned")
        mine = [t for t in load_tasks(conn, project_id) if t["sprint_id"] == sprint_id]
        carried = [t["id"] for t in mine if t["status"] != "done"]
        conn.execute(
            "UPDATE cc_sprints SET status = 'closed', committed_pts = ?, completed_pts = ?, burndown = ? "
            "WHERE id = ?",
            (sum(t["estimate_pts"] for t in mine),
             sum(t["estimate_pts"] for t in mine if t["status"] == "done"),
             json.dumps(_burndown(sprint, mine)), sprint_id))
        meta_set(conn, f"scope:{sprint_id}", len(mine))
        meta_set(conn, f"closed:{sprint_id}", project["revision"] + 1)
        conn.execute("UPDATE cc_tasks SET sprint_id = '', updated_at = ? WHERE sprint_id = ? AND status != 'done'",
                     (now_iso(), sprint_id))
        return sprint_id, carried
    return sprint_id, []


def _assign(conn, project_id: str, target: str, task_ids: list[str], only_from: str | None = None) -> None:
    for raw in task_ids:
        task = task_row(conn, raw)
        if task["project_id"] != project_id:
            raise AppError("tasks.not_found", f"{task['id']} is not in project {project_id}")
        if only_from is not None and task["sprint_id"] != only_from:
            continue
        conn.execute("UPDATE cc_tasks SET sprint_id = ?, updated_at = ? WHERE id = ?",
                     (target, now_iso(), task["id"]))


def sprint_manage(store, args: dict, actor: str) -> dict:
    action = args["action"]
    writes = action in SPRINT_WRITES
    with (store.write() if writes else store.read()) as conn:
        project = resolve_project(conn, args.get("project_id"))
        revision, carried, focus = project["revision"], [], clean(args.get("sprint_id"))
        if writes:
            check_revision(revision, args.get("expected_revision"), f"Project {project['id']}")
            focus, carried = _sprint_write(conn, project, args, actor)
            revision = touch_project(conn, project["id"])
            log_activity(conn, actor, f"sprint_{action}", focus)
        sprints = list_sprints(conn, project["id"])
        result = {
            "sprints": [{k: v for k, v in s.items() if k != "burndown"} for s in sprints],
            "velocity": _velocity(sprints), "revision": revision, "carried_over": carried,
        }
        row = _sprint_row(conn, project["id"], focus, fallback=True)
        if row is not None:
            tasks = load_tasks(conn, project["id"])
            result["sprint"] = _sprint_view(row, tasks)
            result["burndown"] = (json.loads(row["burndown"]) if row["status"] == "closed" else
                                  _burndown(row, [t for t in tasks if t["sprint_id"] == row["id"]]))
        return result


# ---------------------------------------------------------------- OKRs

def progress(start: float, current: float, target: float) -> float:
    """Percent of the way from start to target; works for decreasing targets too."""
    if target == start:
        return 100.0 if current == target else 0.0
    return round(max(0.0, min(1.0, (current - start) / (target - start))) * 100, 1)


def list_objectives(conn: sqlite3.Connection, project_id: str) -> list[dict]:
    out = []
    for obj in conn.execute("SELECT * FROM cc_objectives WHERE project_id = ? ORDER BY seq", (project_id,)):
        results = [{
            "key_result_id": kr["id"], "title": kr["title"], "start_value": kr["start_value"],
            "current_value": kr["current_value"], "target_value": kr["target_value"], "unit": kr["unit"],
            "progress_pct": progress(kr["start_value"], kr["current_value"], kr["target_value"]),
        } for kr in conn.execute("SELECT * FROM cc_key_results WHERE objective_id = ? ORDER BY seq", (obj["id"],))]
        average = sum(r["progress_pct"] for r in results) / len(results) if results else 0
        out.append({"objective_id": obj["id"], "title": obj["title"], "description": obj["description"],
                    "period": obj["period"], "progress_pct": round(average, 1), "key_results": results})
    return out


def _objective_row(conn, project_id: str, objective_id: object) -> sqlite3.Row:
    wanted = clean(objective_id).upper()
    row = conn.execute("SELECT * FROM cc_objectives WHERE id = ? AND project_id = ?",
                       (wanted, project_id)).fetchone()
    if row is None:
        raise AppError("okrs.not_found", f"No objective {wanted or '(empty)'} in project {project_id}")
    return row


def _add_key_result(conn, objective_id: str, spec: dict) -> str:
    title = require_text(spec.get("title"), "key result title")
    if "target_value" not in spec:
        raise AppError("apps.invalid_arguments", "target_value is required for a key result")
    seq = conn.execute("SELECT kr_seq FROM cc_objectives WHERE id = ?", (objective_id,)).fetchone()[0] + 1
    conn.execute("UPDATE cc_objectives SET kr_seq = ? WHERE id = ?", (seq, objective_id))
    start = spec.get("start_value", 0)
    kr_id = f"{objective_id}-K{seq}"
    conn.execute("INSERT INTO cc_key_results VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                 (kr_id, objective_id, seq, title, start, spec.get("current_value", start),
                  spec["target_value"], clean(spec.get("unit"))))
    return kr_id


def _okr_write(conn, project, args: dict) -> str:
    action, project_id = args["action"], project["id"]
    if action == "create_objective":
        title = require_text(args.get("title"), "title")
        seq = project["okr_seq"] + 1
        objective_id = f"{project_id}-O{seq}"
        conn.execute("UPDATE cc_projects SET okr_seq = ? WHERE id = ?", (seq, project_id))
        conn.execute(
            "INSERT INTO cc_objectives (id, project_id, seq, title, description, period) VALUES (?,?,?,?,?,?)",
            (objective_id, project_id, seq, title, clean(args.get("description")), clean(args.get("period"))))
        for spec in args.get("key_results", []):
            _add_key_result(conn, objective_id, spec)
        return objective_id
    if action in ("update_key_result", "delete_key_result"):
        kr_id = clean(args.get("key_result_id")).upper()
        kr = conn.execute(
            "SELECT k.* FROM cc_key_results k JOIN cc_objectives o ON o.id = k.objective_id "
            "WHERE k.id = ? AND o.project_id = ?", (kr_id, project_id)).fetchone()
        if kr is None:
            raise AppError("okrs.not_found", f"No key result {kr_id or '(empty)'} in project {project_id}")
        if action == "delete_key_result":
            conn.execute("DELETE FROM cc_key_results WHERE id = ?", (kr_id,))
        else:
            title = require_text(args["title"], "title") if "title" in args else kr["title"]
            values = [args.get(k, kr[k]) for k in ("start_value", "current_value", "target_value")]
            unit = clean(args["unit"]) if "unit" in args else kr["unit"]
            conn.execute("UPDATE cc_key_results SET title=?, start_value=?, current_value=?, target_value=?, "
                         "unit=? WHERE id=?", (title, *values, unit, kr_id))
        return kr_id

    obj = _objective_row(conn, project_id, args.get("objective_id"))
    if action == "delete_objective":
        conn.execute("DELETE FROM cc_objectives WHERE id = ?", (obj["id"],))
    elif action == "add_key_result":
        return _add_key_result(conn, obj["id"], args)
    else:  # update_objective
        title = require_text(args["title"], "title") if "title" in args else obj["title"]
        conn.execute("UPDATE cc_objectives SET title = ?, description = ?, period = ? WHERE id = ?",
                     (title,
                      clean(args["description"]) if "description" in args else obj["description"],
                      clean(args["period"]) if "period" in args else obj["period"], obj["id"]))
    return obj["id"]


def okr_manage(store, args: dict, actor: str) -> dict:
    action = args["action"]
    writes = action != "list"
    with (store.write() if writes else store.read()) as conn:
        project = resolve_project(conn, args.get("project_id"))
        revision, changed = project["revision"], ""
        if writes:
            check_revision(revision, args.get("expected_revision"), f"Project {project['id']}")
            changed = _okr_write(conn, project, args)
            revision = touch_project(conn, project["id"])
            log_activity(conn, actor, f"okr_{action}", changed)
        return {"objectives": list_objectives(conn, project["id"]), "changed_id": changed, "revision": revision}


# ---------------------------------------------------------------- focus timeboxes

def recent_timeboxes(conn: sqlite3.Connection, project_id: str, limit: int) -> list[dict]:
    return [{
        "timebox_id": row["id"], "task_id": row["task_id"], "minutes": row["minutes"], "note": row["note"],
        "actor": row["actor"], "day": row["day"], "logged_at": row["logged_at"],
    } for row in conn.execute(
        "SELECT * FROM cc_timeboxes WHERE project_id = ? ORDER BY id DESC LIMIT ?", (project_id, limit))]


def timebox_log(store, args: dict, actor: str) -> dict:
    """Log a focus session when ``minutes`` is given; always return allocation totals.

    Logging is append-only, so it bumps the workspace revision but not the project
    revision: a running timer must never invalidate someone's open task edit.
    """
    writes = "minutes" in args
    with (store.write() if writes else store.read()) as conn:
        task = task_row(conn, args["task_id"]) if args.get("task_id") else None
        project = resolve_project(conn, task["project_id"] if task else args.get("project_id"))
        if task and args.get("project_id") and clean(args["project_id"]).upper() != project["id"]:
            raise AppError("tasks.not_found", f"{task['id']} is not in project {clean(args['project_id']).upper()}")
        day = today()
        entry_id = 0
        if writes:
            check_revision(project["revision"], args.get("expected_revision"), f"Project {project['id']}")
            entry_id = conn.execute(
                "INSERT INTO cc_timeboxes (project_id, task_id, minutes, note, actor, day, logged_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?)",
                (project["id"], task["id"] if task else "", args["minutes"], clean(args.get("note")),
                 actor, day.isoformat(), now_iso())).lastrowid
            bump_workspace(conn)
            log_activity(conn, actor, "timebox_log", f"{args['minutes']}m {task['id'] if task else project['id']}")

        week = [(day - timedelta(days=n)).isoformat() for n in range(6, -1, -1)]
        rows = conn.execute(
            "SELECT task_id, minutes, actor, day FROM cc_timeboxes WHERE project_id = ? AND day >= ? AND day <= ?",
            (project["id"], week[0], week[-1])).fetchall()

        def totals(column: str, label: str) -> list[dict]:
            sums: dict[str, int] = {}
            for row in rows:
                sums[row[column]] = sums.get(row[column], 0) + row["minutes"]
            return [{label: k, "minutes": v} for k, v in sorted(sums.items(), key=lambda kv: -kv[1])]

        return {
            "logged_id": entry_id,
            "today_minutes": sum(r["minutes"] for r in rows if r["day"] == week[-1]),
            "week_minutes": sum(r["minutes"] for r in rows),
            "by_day": [{"day": d, "minutes": sum(r["minutes"] for r in rows if r["day"] == d)} for d in week],
            "by_task": totals("task_id", "task_id"),
            "by_actor": totals("actor", "actor"),
            "recent": recent_timeboxes(conn, project["id"], 10),
            "revision": project["revision"],
        }
