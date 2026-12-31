"""Standup digest, dependency audit, exports and preflight."""
from __future__ import annotations

import base64
import csv
import hashlib
import html
import io
import os
import posixpath
import re
import tempfile
import unicodedata
from datetime import timedelta
from pathlib import Path, PureWindowsPath

from engine import DUE_SOON_DAYS, STATUSES, load_tasks, resolve_project, sort_key
from planning import list_objectives, list_sprints
from storage import AppError, clean, today

FILENAME_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,95}\Z")
RESERVED = {"CON", "PRN", "AUX", "NUL", *(f"COM{i}" for i in range(10)), *(f"LPT{i}" for i in range(10))}
FORMATS = {
    "markdown": (".md", "text/markdown"),
    "csv": (".csv", "text/csv"),
    "html": (".html", "text/html"),
}
STATUS_LABELS = {
    "backlog": "Backlog", "todo": "To do", "in_progress": "In progress",
    "review": "In review", "done": "Done", "blocked": "Blocked",
}


def _brief(task: dict) -> dict:
    return {**{k: task[k] for k in ("id", "title", "status", "priority", "assignee", "due_date")},
            "waiting_on": task["blocked_by"]}


def _md_esc(value: object) -> str:
    return html.escape(str(value or ""), quote=False)


def _line(task: dict) -> str:
    bits = [f"- **{_md_esc(task['id'])}** {_md_esc(task['title'])}"]
    if task["assignee"]:
        bits.append(f"— {_md_esc(task['assignee'])}")
    if task["due_date"]:
        bits.append(f"(due {_md_esc(task['due_date'])})")
    if task["blocked_by"]:
        bits.append(f"[waiting on {', '.join(_md_esc(b) for b in task['blocked_by'])}]")
    return " ".join(bits)


def standup_data(conn, project, since_days: int) -> dict:
    tasks = sorted(load_tasks(conn, project["id"]), key=sort_key)
    day = today()
    since = (day - timedelta(days=since_days)).isoformat()
    soon = (day + timedelta(days=DUE_SOON_DAYS)).isoformat()
    sections = {
        "completed_recently": [t for t in tasks if t["status"] == "done" and since <= t["completed_on"] <= day.isoformat()],
        "in_progress": [t for t in tasks if t["status"] in ("in_progress", "review")],
        "blocked": [t for t in tasks if t["status"] == "blocked"
                    or t["blocked_by"]],
        "due_soon": [t for t in tasks if t["status"] != "done" and t["due_date"] and t["due_date"] <= soon],
    }
    lines = [f"# Standup — {_md_esc(project['name'])} ({day.isoformat()})"]
    headings = (("completed_recently", f"Completed (last {since_days} days)"), ("in_progress", "In progress"),
                ("blocked", "Blocked"), ("due_soon", "Due soon or overdue"))
    for key, heading in headings:
        lines += ["", f"## {heading}"]
        lines += [_line(t) for t in sections[key]] or ["- Nothing to report"]
    result = {key: [_brief(t) for t in value] for key, value in sections.items()}
    result["date"] = day.isoformat()
    result["markdown"] = "\n".join(lines)
    return result


def daily_standup(store, args: dict, actor: str) -> dict:
    with store.read() as conn:
        project = resolve_project(conn, args.get("project_id"))
        result = standup_data(conn, project, args.get("since_days", 3))
        return {**result, "project_id": project["id"],
                "revision": project["revision"]}


def find_cycles(graph: dict[str, list[str]]) -> list[list[str]]:
    """Strongly connected components of size > 1 (or self-loops), iterative Tarjan."""
    index: dict[str, int] = {}
    low: dict[str, int] = {}
    stack: list[str] = []
    on_stack: set[str] = set()
    cycles: list[list[str]] = []
    for root in graph:
        if root in index:
            continue
        work = [(root, iter(graph[root]))]
        index[root] = low[root] = len(index)
        stack.append(root)
        on_stack.add(root)
        while work:
            node, children = work[-1]
            child = next(children, None)
            if child is None:
                work.pop()
                if work:
                    parent = work[-1][0]
                    low[parent] = min(low[parent], low[node])
                if low[node] == index[node]:
                    component = []
                    while True:
                        member = stack.pop()
                        on_stack.discard(member)
                        component.append(member)
                        if member == node:
                            break
                    if len(component) > 1 or node in graph.get(node, []):
                        cycles.append(sorted(component))
            elif child not in index:
                index[child] = low[child] = len(index)
                stack.append(child)
                on_stack.add(child)
                work.append((child, iter(graph.get(child, []))))
            elif child in on_stack:
                low[node] = min(low[node], index[child])
    return cycles


def audit_data(conn, project_id: str) -> dict:
    tasks = load_tasks(conn, project_id)
    cycles = find_cycles({t["id"]: t["depends_on"] for t in tasks})
    now = today().isoformat()
    open_tasks = [t for t in tasks if t["status"] != "done"]
    waiting = [{"task_id": t["id"], "title": t["title"], "status": t["status"], "waiting_on": t["blocked_by"]}
               for t in open_tasks if t["blocked_by"]]
    overdue = [_brief(t) for t in open_tasks
               if t["due_date"] and t["due_date"] < now and t["priority"] in ("urgent", "high")]
    load: dict[str, list[int]] = {}
    for task in open_tasks:
        if task["assignee"] and task["status"] != "backlog":
            entry = load.setdefault(task["assignee"], [0, 0])
            entry[0] += 1
            entry[1] += task["estimate_pts"]
    workload = [{"assignee": name, "open_tasks": n, "open_pts": pts}
                for name, (n, pts) in sorted(load.items(), key=lambda kv: -kv[1][1])]
    message = ""
    if len(workload) > 1:
        top = workload[0]
        mean = sum(w["open_pts"] for w in workload) / len(workload)
        if top["open_pts"] > 1.5 * mean and top["open_pts"] - mean >= 3:
            message = (f"{top['assignee']} holds {top['open_pts']} open points against a team average "
                       f"of {mean:.1f}")
    risks = len(cycles) + len(waiting) + len(overdue) + bool(message)
    return {
        "cycles": [{"task_ids": c} for c in cycles], "blocked_by_predecessors": waiting,
        "overdue_critical": overdue, "workload": workload, "imbalance_flagged": bool(message),
        "imbalance_message": message, "unassigned_open": sum(1 for t in open_tasks if not t["assignee"]),
        "risk_count": risks, "healthy": risks == 0,
    }


def dependency_audit(store, args: dict, actor: str) -> dict:
    with store.read() as conn:
        project = resolve_project(conn, args.get("project_id"))
        return {**audit_data(conn, project["id"]), "project_id": project["id"], "revision": project["revision"]}


# ---------------------------------------------------------------- export

def is_system_drive(path: str) -> bool:
    """True for anything on the Windows C: drive (including extended-length and WSL /mnt/c paths)."""
    raw = str(path).replace("\\", "/").casefold()
    normalized = posixpath.normpath("/" + raw.lstrip("/"))
    return (bool(re.match(r"^(?:(?://[?.]|/\?\?)/)?c:", raw))
            or normalized == "/mnt/c" or normalized.startswith("/mnt/c/")
            or bool(re.match(r"^//(?:wsl[$]|wsl\.localhost)/[^/]+/mnt/c(?:/|$)", raw)))


def safe_export_path(store, filename: str) -> Path:
    """Resolve ``<workspace or data dir>/exports/<filename>`` and refuse every escape."""
    stem = filename.split(".", 1)[0].upper()
    if not FILENAME_PATTERN.match(filename) or ".." in filename or filename.endswith(".") or stem in RESERVED:
        raise AppError("export.unsafe_path",
                       "filename must be a plain name (letters, digits, dot, dash, underscore) without folders")
    base = store.workspace_dir or store.data_dir
    if is_system_drive(base) or str(base).replace("\\", "/").startswith("//"):
        raise AppError("export.unsafe_path", "Choose a local workspace off C:")
    root = base.resolve()
    if is_system_drive(root) or base.is_symlink() or root.drive.startswith("\\\\"):
        raise AppError("export.unsafe_path", "Unsafe export root")
    exports = root / "exports"
    target = exports / filename
    if (exports.is_symlink() or target.is_symlink()
            or exports.resolve() != root / "exports"
            or target.resolve().parent != exports.resolve()):
        raise AppError("export.unsafe_path", "Refusing to write through a symbolic link")
    if is_system_drive(str(target)):
        raise AppError("export.unsafe_path", "Refusing to write to the C: drive; use destination=inline")
    return target


def _cell(value: object) -> str:
    """Neutralize spreadsheet formula injection."""
    text = str(value)
    first = next((c for c in text if not c.isspace() and unicodedata.category(c) not in ("Cf", "Cc")), "")
    if text.startswith(("\t", "\r", "\n")) or unicodedata.normalize("NFKC", first) in ("=", "+", "-", "@"):
        return "'" + text
    return text


def _csv(tasks: list[dict]) -> str:
    buffer = io.StringIO()
    writer = csv.writer(buffer, lineterminator="\r\n")
    columns = ("id", "title", "status", "priority", "assignee", "estimate_pts", "due_date", "sprint_id")
    writer.writerow((*columns, "tags", "depends_on"))
    for task in tasks:
        writer.writerow([_cell(task[c]) for c in columns]
                        + [_cell(";".join(task["tags"])), _cell(";".join(task["depends_on"]))])
    return buffer.getvalue()


def _markdown(project, tasks: list[dict], sprints: list[dict], objectives: list[dict]) -> str:
    lines = [f"# {_md_esc(project['name'])} — sprint brief", "", f"Generated {today().isoformat()}."]
    active = next((s for s in sprints if s["status"] == "active"), None)
    if active:
        lines += ["", f"## {_md_esc(active['name'])}", "", _md_esc(active["goal"]), "",
                  f"{active['start_date']} to {active['end_date']} · "
                  f"{active['completed_pts']}/{active['committed_pts']} points complete"]
    scope = [t for t in tasks if t["sprint_id"] == active["sprint_id"]] if active else tasks
    for status in STATUSES:
        group = [t for t in scope if t["status"] == status]
        if group:
            lines += ["", f"## {STATUS_LABELS[status]} ({len(group)})"] + [_line(t) for t in group]
    if objectives:
        lines += ["", "## Objectives"]
        for obj in objectives:
            lines.append(f"- **{_md_esc(obj['title'])}** — {obj['progress_pct']}%")
            lines += [f"  - {_md_esc(kr['title'])}: {kr['current_value']:g} / {kr['target_value']:g} {_md_esc(kr['unit'])}".rstrip()
                      for kr in obj["key_results"]]
    return "\n".join(lines) + "\n"


def _html(project, tasks: list[dict], sprints: list[dict], objectives: list[dict]) -> str:
    esc = html.escape
    columns = []
    for status in STATUSES:
        items = "".join(
            f"<li><b>{esc(t['id'])}</b> {esc(t['title'])}<small>{esc(t['priority'])}"
            f"{' · ' + esc(t['assignee']) if t['assignee'] else ''}</small></li>"
            for t in tasks if t["status"] == status)
        columns.append(f"<section><h2>{STATUS_LABELS[status]}</h2><ul>{items}</ul></section>")
    goals = "".join(f"<li>{esc(o['title'])}<small>{o['progress_pct']}%</small></li>" for o in objectives)
    active = next((s for s in sprints if s["status"] == "active"), None)
    sprint = (f"<p>{esc(active['name'])}: {active['completed_pts']}/{active['committed_pts']} points, "
              f"ends {esc(active['end_date'])}</p>") if active else ""
    css = (
        "body{font:14px/1.5 system-ui,sans-serif;background:#0d0f12;color:#e6e8ec;margin:24px}"
        "main{display:grid;grid-template-columns:repeat(auto-fit,minmax(220px,1fr));gap:12px}"
        "section{background:#14171d;border-radius:10px;padding:12px}h2{font-size:12px;color:#a78bfa}"
        "ul{list-style:none;padding:0}li{margin:8px 0}small{display:block;color:#8b919c}"
    )
    digest = base64.b64encode(hashlib.sha256(css.encode()).digest()).decode()
    return (
        "<!doctype html><html lang=\"en\"><head><meta charset=\"utf-8\">"
        "<meta name=\"viewport\" content=\"width=device-width,initial-scale=1\">"
        f"<meta http-equiv=\"Content-Security-Policy\" content=\"default-src 'none'; base-uri 'none'; form-action 'none'; style-src 'sha256-{digest}'\">"
        f"<title>{esc(project['name'])} status</title><style>{css}"
        f"</style></head><body><h1>{esc(project['name'])}</h1>{sprint}<main>{''.join(columns)}"
        f"<section><h2>Objectives</h2><ul>{goals}</ul></section></main>"
        f"<p><small>Generated {today().isoformat()}</small></p></body></html>"
    )


def export_report(store, args: dict, actor: str) -> dict:
    kind = args.get("format", "markdown")
    destination = args.get("destination", "inline")
    suffix, media_type = FORMATS[kind]
    with store.read() as conn:
        project = resolve_project(conn, args.get("project_id"))
        tasks = sorted(load_tasks(conn, project["id"]), key=sort_key)
        if kind == "csv":
            content = _csv(tasks)
        else:
            render = _markdown if kind == "markdown" else _html
            content = render(project, tasks, list_sprints(conn, project["id"]),
                             list_objectives(conn, project["id"]))
        revision = project["revision"]
    result = {"format": kind, "media_type": media_type, "destination": destination,
              "bytes": len(content.encode("utf-8")), "revision": revision, "project_id": project["id"]}
    if destination == "inline":
        result["content"] = content
        return result
    filename = clean(args.get("filename")) or f"{project['id'].lower()}-{today().isoformat()}{suffix}"
    if not filename.lower().endswith(suffix):
        raise AppError("export.unsafe_path", f"filename must end with {suffix} for {kind} exports")
    target = safe_export_path(store, filename)
    target.parent.mkdir(parents=True, exist_ok=True)
    if target.exists() and not args.get("overwrite"):
        raise AppError("export.file_exists", f"exports/{filename} already exists; pass overwrite=true")
    # Publish a unique sibling atomically. Never unlink another writer's temporary file.
    handle = tempfile.NamedTemporaryFile(dir=target.parent, suffix=".part", delete=False)
    partial = Path(handle.name)
    try:
        with handle:
            handle.write(content.encode("utf-8"))
        if args.get("overwrite"):
            os.replace(partial, target)
        elif os.name == "nt":
            os.rename(partial, target)  # Windows refuses an existing destination.
        else:
            os.link(partial, target)
    except FileExistsError:
        raise AppError("export.file_exists", f"exports/{filename} already exists; pass overwrite=true") from None
    finally:
        partial.unlink(missing_ok=True)
    result["path"] = f"{target.parent.parent.name}/exports/{filename}"
    result["title"] = f"{project['name']} {kind} report"
    return result
