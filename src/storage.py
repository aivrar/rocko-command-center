"""Private SQLite persistence, revisions, activity log and input normalization.

The Agent Rocko host keeps its own ``app_state`` / ``app_activity`` tables in the
same ``app.sqlite3`` file, so every table owned by this app is prefixed ``cc_``.
"""
from __future__ import annotations

import re
import sqlite3
import time
from contextlib import contextmanager
from datetime import date, datetime, timezone
from pathlib import Path

ACTIVITY_LIMIT = 100
_CONTROL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")

_SCHEMA = (
    "CREATE TABLE IF NOT EXISTS cc_meta (key TEXT PRIMARY KEY, value TEXT NOT NULL)",
    """CREATE TABLE IF NOT EXISTS cc_projects (
        id TEXT PRIMARY KEY, name TEXT NOT NULL, description TEXT NOT NULL DEFAULT '',
        target_date TEXT NOT NULL DEFAULT '', revision INTEGER NOT NULL DEFAULT 1,
        task_seq INTEGER NOT NULL DEFAULT 0, sprint_seq INTEGER NOT NULL DEFAULT 0,
        okr_seq INTEGER NOT NULL DEFAULT 0, created_at TEXT NOT NULL)""",
    """CREATE TABLE IF NOT EXISTS cc_tasks (
        id TEXT PRIMARY KEY, project_id TEXT NOT NULL REFERENCES cc_projects(id) ON DELETE CASCADE,
        seq INTEGER NOT NULL, title TEXT NOT NULL, description TEXT NOT NULL DEFAULT '',
        status TEXT NOT NULL, priority TEXT NOT NULL, assignee TEXT NOT NULL DEFAULT '',
        tags TEXT NOT NULL DEFAULT '[]', estimate_pts INTEGER NOT NULL DEFAULT 0,
        due_date TEXT NOT NULL DEFAULT '', sprint_id TEXT NOT NULL DEFAULT '',
        created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
        completed_on TEXT NOT NULL DEFAULT '')""",
    "CREATE INDEX IF NOT EXISTS cc_tasks_project ON cc_tasks(project_id, status)",
    """CREATE TABLE IF NOT EXISTS cc_deps (
        task_id TEXT NOT NULL REFERENCES cc_tasks(id) ON DELETE CASCADE,
        depends_on TEXT NOT NULL REFERENCES cc_tasks(id) ON DELETE CASCADE,
        PRIMARY KEY (task_id, depends_on))""",
    """CREATE TABLE IF NOT EXISTS cc_sprints (
        id TEXT PRIMARY KEY, project_id TEXT NOT NULL REFERENCES cc_projects(id) ON DELETE CASCADE,
        seq INTEGER NOT NULL, name TEXT NOT NULL, goal TEXT NOT NULL DEFAULT '',
        status TEXT NOT NULL, start_date TEXT NOT NULL, end_date TEXT NOT NULL,
        committed_pts INTEGER NOT NULL DEFAULT 0, completed_pts INTEGER NOT NULL DEFAULT 0,
        burndown TEXT NOT NULL DEFAULT '[]')""",
    """CREATE TABLE IF NOT EXISTS cc_objectives (
        id TEXT PRIMARY KEY, project_id TEXT NOT NULL REFERENCES cc_projects(id) ON DELETE CASCADE,
        seq INTEGER NOT NULL, title TEXT NOT NULL, description TEXT NOT NULL DEFAULT '',
        period TEXT NOT NULL DEFAULT '', kr_seq INTEGER NOT NULL DEFAULT 0)""",
    """CREATE TABLE IF NOT EXISTS cc_key_results (
        id TEXT PRIMARY KEY, objective_id TEXT NOT NULL REFERENCES cc_objectives(id) ON DELETE CASCADE,
        seq INTEGER NOT NULL, title TEXT NOT NULL, start_value REAL NOT NULL DEFAULT 0,
        current_value REAL NOT NULL DEFAULT 0, target_value REAL NOT NULL, unit TEXT NOT NULL DEFAULT '')""",
    """CREATE TABLE IF NOT EXISTS cc_timeboxes (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        project_id TEXT NOT NULL REFERENCES cc_projects(id) ON DELETE CASCADE,
        task_id TEXT NOT NULL DEFAULT '', minutes INTEGER NOT NULL, note TEXT NOT NULL DEFAULT '',
        actor TEXT NOT NULL, day TEXT NOT NULL, logged_at TEXT NOT NULL)""",
    """CREATE TABLE IF NOT EXISTS cc_activity (
        id INTEGER PRIMARY KEY AUTOINCREMENT, at TEXT NOT NULL, actor TEXT NOT NULL,
        action TEXT NOT NULL, detail TEXT NOT NULL)""",
)


class AppError(Exception):
    """A typed, user-facing tool failure."""

    def __init__(self, code: str, message: str, current_revision: int | None = None) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.current_revision = current_revision


def now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def today() -> date:
    return date.today()


def clean(value: object) -> str:
    return _CONTROL.sub("", str(value or "")).strip()


def require_text(value: object, field: str) -> str:
    text = clean(value)
    if not text:
        raise AppError("apps.invalid_arguments", f"{field} must not be empty")
    return text


def parse_date(value: object, field: str) -> str:
    """Return a canonical YYYY-MM-DD string; empty input stays empty."""
    text = clean(value)
    if not text:
        return ""
    try:
        if not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", text):
            raise ValueError
        return date.fromisoformat(text).isoformat()
    except ValueError:
        raise AppError("apps.invalid_arguments", f"{field} must be a YYYY-MM-DD date") from None


def check_revision(current: int, expected: int | None, scope: str) -> None:
    if expected is not None and expected != current:
        raise AppError(
            "apps.revision_conflict",
            f"{scope} changed since you read it (expected revision {expected}, current revision is "
            f"{current}). Re-read and retry.",
            current_revision=current,
        )


def meta_get(conn: sqlite3.Connection, key: str, default: str = "") -> str:
    row = conn.execute("SELECT value FROM cc_meta WHERE key = ?", (key,)).fetchone()
    return row["value"] if row else default


def meta_set(conn: sqlite3.Connection, key: str, value: object) -> None:
    conn.execute(
        "INSERT INTO cc_meta (key, value) VALUES (?, ?) "
        "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
        (key, str(value)),
    )


def workspace_revision(conn: sqlite3.Connection) -> int:
    return int(meta_get(conn, "workspace_revision", "1"))


def bump_host_state_revision(conn: sqlite3.Connection) -> None:
    cols = {row[1] for row in conn.execute("PRAGMA table_info(app_state)")}
    if "state_revision" not in cols:
        return
    where = " WHERE id = 1" if "id" in cols else ""
    if "updated_at_ns" in cols:
        conn.execute(
            f"UPDATE app_state SET state_revision = state_revision + 1, updated_at_ns = ?{where}",
            (time.time_ns(),),
        )
    else:
        conn.execute(f"UPDATE app_state SET state_revision = state_revision + 1{where}")


def bump_workspace(conn: sqlite3.Connection) -> int:
    revision = workspace_revision(conn) + 1
    meta_set(conn, "workspace_revision", revision)
    bump_host_state_revision(conn)
    return revision


def touch_project(conn: sqlite3.Connection, project_id: str) -> int:
    conn.execute("UPDATE cc_projects SET revision = revision + 1 WHERE id = ?", (project_id,))
    bump_workspace(conn)
    return conn.execute("SELECT revision FROM cc_projects WHERE id = ?", (project_id,)).fetchone()[0]


def log_activity(conn: sqlite3.Connection, actor: str, action: str, detail: str) -> None:
    conn.execute(
        "INSERT INTO cc_activity (at, actor, action, detail) VALUES (?, ?, ?, ?)",
        (now_iso(), actor, action, detail[:200]),
    )
    conn.execute(
        "DELETE FROM cc_activity WHERE id <= (SELECT MAX(id) FROM cc_activity) - ?",
        (ACTIVITY_LIMIT,),
    )


class Store:
    """One SQLite database file. Every connection is closed before returning."""

    def __init__(self, db_path: Path, workspace_dir: Path | None = None) -> None:
        self.db_path = Path(db_path)
        self.data_dir = self.db_path.parent
        self.workspace_dir = Path(workspace_dir) if workspace_dir else None

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path, timeout=30, isolation_level=None)
        try:
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA busy_timeout = 30000")
            conn.execute("PRAGMA journal_mode = WAL")
            conn.execute("PRAGMA foreign_keys = ON")
            conn.execute("PRAGMA temp_store = MEMORY")
        except BaseException:
            conn.close()
            raise
        return conn

    def init(self) -> None:
        """Create the schema and seed the starter project exactly once."""
        from seed import seed_starter

        self.data_dir.mkdir(parents=True, exist_ok=True)
        conn = self._connect()
        try:
            exists = conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'cc_meta'"
            ).fetchone()
            if exists and meta_get(conn, "seeded"):
                return
            conn.execute("BEGIN IMMEDIATE")
            try:
                for statement in _SCHEMA:
                    conn.execute(statement)
                if not meta_get(conn, "seeded"):
                    seed_starter(conn)
                    meta_set(conn, "seeded", "1")
                conn.execute("COMMIT")
            except BaseException:
                conn.execute("ROLLBACK")
                raise
        finally:
            conn.close()

    @contextmanager
    def read(self):
        conn = self._connect()
        try:
            conn.execute("BEGIN")
            yield conn
        finally:
            try:
                if conn.in_transaction:
                    conn.execute("ROLLBACK")
            finally:
                conn.close()

    @contextmanager
    def write(self):
        conn = self._connect()
        try:
            conn.execute("BEGIN IMMEDIATE")
            yield conn
            conn.execute("COMMIT")
        finally:
            try:
                if conn.in_transaction:
                    conn.execute("ROLLBACK")
            finally:
                conn.close()
