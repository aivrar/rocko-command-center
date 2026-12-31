"""Comprehensive test suite for Rocko Command Center (v0.1.1)."""
from __future__ import annotations

import base64
import csv
import hashlib
import io
import json
import math
import os
import re
import shutil
import sqlite3
import subprocess
import sys
from datetime import date, timedelta
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SRC_DIR = ROOT / "src"
UI_DIR = ROOT / "ui"
MANIFEST_PATH = ROOT / "rocko-app.json"

if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

import main as app_main  # noqa: E402
import planning  # noqa: E402
import reports  # noqa: E402
import tools as app_tools  # noqa: E402
from storage import Store  # noqa: E402

ALLOWED_SCHEMA_KEYS = {
    "type",
    "properties",
    "required",
    "additionalProperties",
    "items",
    "enum",
    "minimum",
    "maximum",
    "maxLength",
    "maxItems",
    "description",
}
ALLOWED_SCHEMA_TYPES = {"object", "array", "string", "integer", "number", "boolean"}
ALLOWED_PERMISSIONS = {
    "data.read",
    "data.write",
    "workspace.read",
    "workspace.write",
    "network",
    "component.use",
    "gpu.use",
}
SECRET_PATTERNS = (
    ("github_token", re.compile(r"\b(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{20,}\b")),
    ("github_fine_grained_pat", re.compile(r"\bgithub_pat_[A-Za-z0-9_]{20,}\b")),
    ("openai_or_anthropic_key", re.compile(r"\bsk-(?:proj-|ant-)?[A-Za-z0-9_-]{20,}\b")),
    ("aws_access_key", re.compile(r"\bAKIA[0-9A-Z]{16}\b")),
    ("private_key_block", re.compile(r"-----BEGIN (?:RSA |EC |OPENSSH |DSA )?PRIVATE KEY-----")),
    ("slack_token", re.compile(r"\bxox[baprs]-[A-Za-z0-9-]{16,}\b")),
    ("huggingface_token", re.compile(r"\bhf_[A-Za-z0-9]{20,}\b")),
    ("google_api_key", re.compile(r"\bAIza[0-9A-Za-z_-]{35,45}\b")),
)
PRIVATE_TOP_DIRS = {
    ".venv", "data", ".rocko", "__pycache__", ".git", ".pytest_cache",
    ".mypy_cache", ".ruff_cache", "state", "models", "weights",
    "checkpoints", "node_modules", "cache",
}
EXCLUDED_ANY_DEPTH_DIRS = {
    "__pycache__", ".pytest_cache", ".mypy_cache", ".ruff_cache", "node_modules", ".git",
}


def load_manifest() -> dict:
    return json.loads(MANIFEST_PATH.read_text(encoding="utf-8"))


def tool_specs() -> dict[str, dict]:
    return {tool["name"]: tool for tool in load_manifest()["tools"]}


def assert_matches_schema(schema: dict, value: object, path: str = "root") -> None:
    """Validate values against the Rocko Apps closed JSON Schema subset."""
    stype = schema["type"]
    if stype == "object":
        assert isinstance(value, dict), f"{path} must be object, got {type(value).__name__}"
        props = schema.get("properties", {})
        if schema.get("additionalProperties") is False:
            extra = set(value) - set(props)
            assert not extra, f"{path} has undeclared keys: {sorted(extra)}"
        for req in schema.get("required", []):
            assert req in value, f"{path} missing required key: {req}"
        for k, v in value.items():
            if k in props:
                assert_matches_schema(props[k], v, f"{path}.{k}")
    elif stype == "array":
        assert isinstance(value, list), f"{path} must be array"
        if "maxItems" in schema:
            assert len(value) <= schema["maxItems"], f"{path} exceeds maxItems"
        if "items" in schema:
            for i, elem in enumerate(value):
                assert_matches_schema(schema["items"], elem, f"{path}[{i}]")
    elif stype == "string":
        assert isinstance(value, str), f"{path} must be string"
        if "maxLength" in schema:
            assert len(value) <= schema["maxLength"], f"{path} exceeds maxLength"
        if "enum" in schema:
            assert value in schema["enum"], f"{path}={value!r} not in {schema['enum']}"
    elif stype == "integer":
        assert isinstance(value, int) and not isinstance(value, bool), f"{path} must be integer"
        if "minimum" in schema:
            assert value >= schema["minimum"]
        if "maximum" in schema:
            assert value <= schema["maximum"]
    elif stype == "number":
        assert (
            isinstance(value, (int, float))
            and not isinstance(value, bool)
            and math.isfinite(value)
        ), f"{path} must be finite number"
        if "minimum" in schema:
            assert value >= schema["minimum"]
        if "maximum" in schema:
            assert value <= schema["maximum"]
    elif stype == "boolean":
        assert isinstance(value, bool), f"{path} must be boolean"


def call_tool(
    data_dir: Path,
    tool: str,
    arguments: dict | None = None,
    *,
    context: dict | None = None,
    validate_output: bool = True,
) -> dict:
    res = app_main.invoke(tool, arguments or {}, context=context, data_dir=data_dir)
    if validate_output:
        specs = tool_specs()
        if tool in specs:
            assert_matches_schema(specs[tool]["output_schema"], res, path=f"{tool}.out")
    return res


def _walk_schema(schema: dict, path: str, depth: int = 0) -> None:
    assert depth <= 6, f"{path} exceeds max schema depth 6"
    assert isinstance(schema, dict), f"{path} must be dict"
    bad_keys = set(schema) - ALLOWED_SCHEMA_KEYS
    assert not bad_keys, f"{path} has disallowed schema keys: {sorted(bad_keys)}"
    stype = schema.get("type")
    assert stype in ALLOWED_SCHEMA_TYPES, f"{path}.type invalid: {stype!r}"
    if depth == 0:
        encoded = json.dumps(schema, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
        assert len(encoded) <= 8192, f"{path} exceeds 8192 bytes ({len(encoded)})"
        assert stype == "object", f"{path} root must be object"
    if stype == "object":
        assert schema.get("additionalProperties") is False, f"{path} must set additionalProperties=false"
        props = schema.get("properties", {})
        assert isinstance(props, dict) and len(props) <= 32
        for prop_name, prop_schema in props.items():
            _walk_schema(prop_schema, f"{path}.properties.{prop_name}", depth + 1)
        for req in schema.get("required", []):
            assert req in props, f"{path}.required entry {req!r} not in properties"
    elif stype == "array" and "items" in schema:
        _walk_schema(schema["items"], f"{path}.items", depth + 1)


# ------------------------------------------------------------------ 1. Manifest & contract


def test_manifest_contract_and_handler_parity():
    raw = MANIFEST_PATH.read_bytes()
    assert len(raw) < 65_536
    manifest = json.loads(raw.decode("utf-8"))

    assert manifest["schema_version"] == 1
    assert manifest["app_id"] == "rocko-command-center"
    assert re.fullmatch(r"^[a-z0-9][a-z0-9-]{1,63}$", manifest["app_id"])
    assert manifest["version"] == "0.1.1"
    assert manifest["tier"] == 2
    assert manifest["uses_rocko_components"] == []
    assert manifest["isolate_from_shared"] is True
    assert manifest["python"] == {
        "version": "3.14.7",
        "entrypoint": "src/main.py",
        "requirements": [],
        "allow_source_builds": False,
    }
    assert manifest["ui"] == {"entrypoint": "ui/index.html"}
    assert set(manifest["permissions"]).issubset(ALLOWED_PERMISSIONS)
    assert manifest["source"] == {"kind": "local"}

    tools = manifest["tools"]
    assert len(tools) == 14
    names = [t["name"] for t in tools]
    assert len(set(names)) == 14
    assert set(names) == set(app_tools.HANDLERS)

    app_perms = set(manifest["permissions"])
    for tool in tools:
        assert re.fullmatch(r"^[a-z][a-z0-9_]{0,47}$", tool["name"])
        assert tool["handler"] == "python"
        assert tool["permissions"] and set(tool["permissions"]).issubset(app_perms)
        _walk_schema(tool["input_schema"], f"{tool['name']}.input_schema")
        _walk_schema(tool["output_schema"], f"{tool['name']}.output_schema")
        out_props = tool["output_schema"]["properties"]
        assert out_props["ok"]["type"] == "boolean"
        assert "error" in out_props
        assert "code" in out_props["error"]["properties"]
        assert "message" in out_props["error"]["properties"]

    # Also validate directly against Agent Rocko host contract loader when available locally.
    host_src = Path(r"E:\AgentRocko\src")
    if (host_src / "agent_rocko" / "rocko_apps_contracts.py").is_file():
        if str(host_src) not in sys.path:
            sys.path.insert(0, str(host_src))
        from agent_rocko.rocko_apps_contracts import load_manifest_file

        loaded = load_manifest_file(MANIFEST_PATH, expected_app_id="rocko-command-center")
        assert loaded.app_id == "rocko-command-center"
        assert len(loaded.tools) == 14


def test_unknown_tool_and_additional_properties_rejected(tmp_path: Path):
    unknown = call_tool(tmp_path, "does_not_exist", {}, validate_output=False)
    assert unknown["ok"] is False
    assert unknown["error"]["code"] == "apps.unknown_tool"

    extra = call_tool(tmp_path, "preflight", {"unexpected": True})
    assert extra["ok"] is False
    assert extra["error"]["code"] == "apps.invalid_arguments"

    bad_type = call_tool(tmp_path, "task_create", {"title": "Bad", "estimate_pts": True})
    assert bad_type["ok"] is False
    assert bad_type["error"]["code"] == "apps.invalid_arguments"


# ------------------------------------------------------------------ 2. Projects, Preflight & Persistence


def test_preflight_starter_seed_and_persistence(tmp_path: Path):
    pf = call_tool(tmp_path, "preflight")
    assert pf["ok"] is True
    assert pf["storage_ok"] is True
    assert pf["journal_mode"].lower() == "wal"
    assert pf["cycle_count"] == 0
    assert pf["audit_ready"] is True
    assert pf["totals"]["projects"] == 1
    assert pf["totals"]["tasks"] == 8
    assert pf["totals"]["open_tasks"] == 7
    assert pf["totals"]["sprints"] == 1
    assert pf["totals"]["objectives"] == 2
    assert pf["totals"]["timeboxes"] == 2

    # Idempotent re-init on existing DB does not duplicate starter seed.
    store = Store(tmp_path / "app.sqlite3")
    store.init()
    plist = call_tool(tmp_path, "project_list")
    assert plist["ok"] is True
    assert plist["total"] == 1
    assert plist["projects"][0]["project_id"] == "RCK"
    assert plist["projects"][0]["active_sprint_id"] == "RCK-S1"


def test_project_create_and_get_happy_and_error_paths(tmp_path: Path):
    plist = call_tool(tmp_path, "project_list")
    wrev = plist["workspace_revision"]

    created = call_tool(
        tmp_path,
        "project_create",
        {
            "name": "Platform Reliability",
            "key": "rel",
            "description": "Zero-downtime deploys",
            "target_date": "2026-12-15",
            "actor": "orchestrator",
            "expected_revision": wrev,
        },
    )
    assert created["ok"] is True
    assert created["project"]["project_id"] == "REL"
    assert created["revision"] == 1
    assert created["workspace_revision"] == wrev + 1

    # New project becomes active default for project_get.
    got = call_tool(tmp_path, "project_get")
    assert got["ok"] is True
    assert got["project"]["project_id"] == "REL"
    assert got["total_tasks"] == 0

    # Duplicate key rejected.
    dup = call_tool(tmp_path, "project_create", {"name": "Dup", "key": "REL"})
    assert dup["ok"] is False
    assert dup["error"]["code"] == "projects.duplicate_key"

    # Invalid key, empty name, bad date, unknown project_get.
    assert call_tool(tmp_path, "project_create", {"name": "X", "key": "1BAD"})["error"]["code"] == "apps.invalid_arguments"
    assert call_tool(tmp_path, "project_create", {"name": "   ", "key": "OK2"})["error"]["code"] == "apps.invalid_arguments"
    assert call_tool(tmp_path, "project_create", {"name": "Bad Date", "key": "BD1", "target_date": "2026/01/01"})["error"]["code"] == "apps.invalid_arguments"
    assert call_tool(tmp_path, "project_get", {"project_id": "NOPE"})["error"]["code"] == "projects.not_found"

    # Stale workspace revision conflict.
    conflict = call_tool(
        tmp_path,
        "project_create",
        {"name": "Stale", "key": "STL", "expected_revision": wrev},
    )
    assert conflict["ok"] is False
    assert conflict["error"]["code"] == "apps.revision_conflict"
    assert conflict["current_revision"] == created["workspace_revision"]


# ------------------------------------------------------------------ 3. Tasks, Filtering, Dependencies & Cycles


def test_task_crud_filtering_pagination_and_cascade_delete(tmp_path: Path):
    pg = call_tool(tmp_path, "project_get", {"project_id": "RCK"})
    rev = pg["revision"]

    long_desc = "Detailed rollout plan. " * 20
    created = call_tool(
        tmp_path,
        "task_create",
        {
            "project_id": "RCK",
            "title": "Add canary rollback probe",
            "description": long_desc,
            "status": "todo",
            "priority": "urgent",
            "assignee": "Alex",
            "tags": ["Ops", "ops", "Canary"],
            "estimate_pts": 5,
            "due_date": (date.today() + timedelta(days=1)).isoformat(),
            "depends_on": ["RCK-2"],
            "actor": "worker-1",
            "expected_revision": rev,
        },
    )
    assert created["ok"] is True
    task = created["task"]
    assert task["id"] == "RCK-9"
    assert task["tags"] == ["ops", "canary"]
    assert task["depends_on"] == ["RCK-2"]
    assert task["blocked_by"] == ["RCK-2"]
    assert task["description"] == long_desc.strip()
    rev = created["revision"]

    # task_list without task_id returns excerpt; with task_id returns full description.
    listed = call_tool(tmp_path, "task_list", {"project_id": "RCK", "tag": "canary", "assignee": "alex"})
    assert listed["ok"] is True
    assert listed["total"] == 1
    assert "excerpt" in listed["tasks"][0] and "description" not in listed["tasks"][0]

    detailed = call_tool(tmp_path, "task_list", {"task_id": "RCK-9"})
    assert detailed["ok"] is True
    assert detailed["tasks"][0]["description"] == long_desc.strip()

    # Filter unassigned tasks (assignee == ""), due_soon, text search, pagination.
    unassigned = call_tool(tmp_path, "task_list", {"project_id": "RCK", "assignee": ""})
    assert unassigned["ok"] is True
    assert any(t["id"] == "RCK-8" for t in unassigned["tasks"])

    due_soon = call_tool(tmp_path, "task_list", {"project_id": "RCK", "due": "due_soon"})
    assert any(t["id"] == "RCK-9" for t in due_soon["tasks"])

    no_date = call_tool(tmp_path, "task_list", {"project_id": "RCK", "due": "no_date"})
    assert any(t["id"] == "RCK-8" for t in no_date["tasks"])

    page1 = call_tool(tmp_path, "task_list", {"project_id": "RCK", "limit": 3, "offset": 0})
    assert page1["returned"] == 3 and page1["next_offset"] == 3
    page2 = call_tool(tmp_path, "task_list", {"project_id": "RCK", "limit": 3, "offset": 3})
    assert page2["returned"] == 3 and page2["tasks"][0]["id"] != page1["tasks"][0]["id"]

    # Update status to done -> completed_on set; reopen -> completed_on cleared; add/remove deps.
    done_res = call_tool(
        tmp_path,
        "task_update",
        {"task_id": "RCK-9", "status": "done", "add_depends_on": ["RCK-5"], "remove_depends_on": ["RCK-2"], "expected_revision": rev},
    )
    assert done_res["ok"] is True
    assert done_res["task"]["completed_on"] == date.today().isoformat()
    assert done_res["task"]["depends_on"] == ["RCK-5"]
    assert done_res["task"]["blocked_by"] == []  # done tasks are not blocked
    rev = done_res["revision"]

    reopen = call_tool(tmp_path, "task_update", {"task_id": "RCK-9", "status": "in_progress", "expected_revision": rev})
    assert reopen["ok"] is True
    assert reopen["task"]["completed_on"] == ""
    rev = reopen["revision"]

    # Empty update fails cleanly.
    noop = call_tool(tmp_path, "task_update", {"task_id": "RCK-9"})
    assert noop["ok"] is False
    assert noop["error"]["code"] == "apps.invalid_arguments"

    # Log a timebox on RCK-9, then delete RCK-9 -> timebox task_id cleared & task removed.
    tb = call_tool(tmp_path, "timebox_log", {"task_id": "RCK-9", "minutes": 20, "note": "probe test"})
    assert tb["ok"] is True
    deleted = call_tool(tmp_path, "task_update", {"task_id": "RCK-9", "delete": True, "expected_revision": rev})
    assert deleted["ok"] is True
    assert deleted["deleted"] is True

    missing = call_tool(tmp_path, "task_list", {"task_id": "RCK-9"})
    assert missing["ok"] is False
    assert missing["error"]["code"] == "tasks.not_found"

    tb_after = call_tool(tmp_path, "timebox_log", {"project_id": "RCK"})
    assert any(item["timebox_id"] == tb["logged_id"] and item["task_id"] == "" for item in tb_after["recent"])


def test_optimistic_concurrency_conflict_on_task_update_and_create(tmp_path: Path):
    rev1 = call_tool(tmp_path, "project_get", {"project_id": "RCK"})["revision"]
    upd = call_tool(
        tmp_path,
        "task_update",
        {"task_id": "RCK-5", "priority": "low", "actor": "agent-a", "expected_revision": rev1},
    )
    assert upd["ok"] is True
    rev2 = upd["revision"]
    assert rev2 == rev1 + 1

    # Stale update and stale create both fail with apps.revision_conflict and current_revision.
    stale_upd = call_tool(
        tmp_path,
        "task_update",
        {"task_id": "RCK-5", "title": "Stale edit", "actor": "human", "expected_revision": rev1},
    )
    assert stale_upd["ok"] is False
    assert stale_upd["error"]["code"] == "apps.revision_conflict"
    assert stale_upd["current_revision"] == rev2

    stale_create = call_tool(
        tmp_path,
        "task_create",
        {"project_id": "RCK", "title": "Stale task", "expected_revision": rev1},
    )
    assert stale_create["ok"] is False
    assert stale_create["error"]["code"] == "apps.revision_conflict"
    assert stale_create["current_revision"] == rev2


def test_circular_dependency_prevention_and_audit_detection(tmp_path: Path):
    # Create clean project with A -> B -> C chain.
    call_tool(tmp_path, "project_create", {"name": "Graph Ops", "key": "GRP"})
    a = call_tool(tmp_path, "task_create", {"project_id": "GRP", "title": "Task A", "priority": "urgent", "assignee": "Sam", "estimate_pts": 8, "status": "in_progress", "due_date": (date.today() - timedelta(days=2)).isoformat()})["task"]["id"]
    b = call_tool(tmp_path, "task_create", {"project_id": "GRP", "title": "Task B", "priority": "high", "assignee": "Pat", "estimate_pts": 1, "status": "todo", "depends_on": [a]})["task"]["id"]
    c = call_tool(tmp_path, "task_create", {"project_id": "GRP", "title": "Task C", "priority": "medium", "depends_on": [b]})["task"]["id"]

    # Self-dependency rejected.
    self_dep = call_tool(tmp_path, "task_update", {"task_id": a, "depends_on": [a]})
    assert self_dep["ok"] is False
    assert self_dep["error"]["code"] == "tasks.dependency_cycle"

    # 2-node cycle (A -> B when B -> A) rejected.
    two_cycle = call_tool(tmp_path, "task_update", {"task_id": a, "depends_on": [b]})
    assert two_cycle["ok"] is False
    assert two_cycle["error"]["code"] == "tasks.dependency_cycle"

    # 3-node cycle (A -> C when C -> B -> A) rejected and transaction rolled back cleanly.
    three_cycle = call_tool(tmp_path, "task_update", {"task_id": a, "depends_on": [c]})
    assert three_cycle["ok"] is False
    assert three_cycle["error"]["code"] == "tasks.dependency_cycle"

    # Cross-project dependency rejected.
    cross = call_tool(tmp_path, "task_update", {"task_id": a, "depends_on": ["RCK-1"]})
    assert cross["ok"] is False
    assert cross["error"]["code"] == "tasks.invalid_dependency"

    # Audit reports overdue critical, predecessor holds, workload imbalance, unassigned open.
    audit = call_tool(tmp_path, "dependency_audit", {"project_id": "GRP"})
    assert audit["ok"] is True
    assert audit["cycles"] == []
    assert any(item["id"] == a for item in audit["overdue_critical"])
    assert {item["task_id"] for item in audit["blocked_by_predecessors"]} == {b, c}
    assert audit["imbalance_flagged"] is True
    assert "Sam" in audit["imbalance_message"]
    assert audit["unassigned_open"] == 1
    assert audit["healthy"] is False

    # Verify Tarjan SCC cycle detection directly when a corrupt cycle exists in SQLite.
    con = sqlite3.connect(tmp_path / "app.sqlite3")
    try:
        con.execute("INSERT INTO cc_deps (task_id, depends_on) VALUES (?, ?)", (a, c))
        con.commit()
    finally:
        con.close()

    cycle_audit = call_tool(tmp_path, "dependency_audit", {"project_id": "GRP"})
    assert cycle_audit["ok"] is True
    assert cycle_audit["cycles"] == [{"task_ids": sorted([a, b, c])}]
    pf = call_tool(tmp_path, "preflight")
    assert pf["cycle_count"] == 1


# ------------------------------------------------------------------ 4. Sprints, OKRs, Timeboxes & Standup


def test_sprint_lifecycle_burndown_velocity_and_errors(tmp_path: Path):
    listed = call_tool(tmp_path, "sprint_manage", {"action": "list", "project_id": "RCK"})
    assert listed["ok"] is True
    assert listed["sprint"]["sprint_id"] == "RCK-S1"
    assert len(listed["burndown"]) == 14
    rev = listed["revision"]

    # Create a planned sprint; cannot activate while RCK-S1 is active.
    start = date.today().isoformat()
    end = (date.today() + timedelta(days=13)).isoformat()
    s2 = call_tool(
        tmp_path,
        "sprint_manage",
        {
            "action": "create",
            "project_id": "RCK",
            "name": "Sprint 2 · Post-launch",
            "goal": "Triage feedback",
            "start_date": start,
            "end_date": end,
            "task_ids": ["RCK-8"],
            "expected_revision": rev,
        },
    )
    assert s2["ok"] is True
    assert s2["sprint"]["sprint_id"] == "RCK-S2"
    assert s2["sprint"]["status"] == "planned"
    rev = s2["revision"]

    bad_act = call_tool(tmp_path, "sprint_manage", {"action": "activate", "project_id": "RCK", "sprint_id": "RCK-S2"})
    assert bad_act["ok"] is False
    assert bad_act["error"]["code"] == "sprints.already_active"

    # Cannot close a planned sprint.
    bad_close = call_tool(tmp_path, "sprint_manage", {"action": "close", "project_id": "RCK", "sprint_id": "RCK-S2"})
    assert bad_close["ok"] is False
    assert bad_close["error"]["code"] == "sprints.not_active"

    # Invalid sprint duration (> 60 days or end < start) rejected.
    bad_dates = call_tool(
        tmp_path,
        "sprint_manage",
        {"action": "create", "project_id": "RCK", "name": "Too Long", "start_date": "2026-01-01", "end_date": "2026-06-01"},
    )
    assert bad_dates["ok"] is False
    assert bad_dates["error"]["code"] == "apps.invalid_arguments"

    # Unassign & re-assign a task on S2.
    un = call_tool(tmp_path, "sprint_manage", {"action": "unassign", "project_id": "RCK", "sprint_id": "RCK-S2", "task_ids": ["RCK-8"], "expected_revision": rev})
    assert un["ok"] is True and un["sprint"]["task_count"] == 0
    rev = un["revision"]
    re_a = call_tool(tmp_path, "sprint_manage", {"action": "assign", "project_id": "RCK", "sprint_id": "RCK-S2", "task_ids": ["RCK-8"], "expected_revision": rev})
    assert re_a["ok"] is True and re_a["sprint"]["task_count"] == 1
    rev = re_a["revision"]

    # Close active sprint RCK-S1 -> unfinished tasks carried over & velocity recorded.
    closed = call_tool(tmp_path, "sprint_manage", {"action": "close", "project_id": "RCK", "sprint_id": "RCK-S1", "expected_revision": rev})
    assert closed["ok"] is True
    assert closed["sprint"]["status"] == "closed"
    assert closed["sprint"]["completed_pts"] == 3
    assert len(closed["carried_over"]) == 6
    assert closed["velocity"]["closed_sprints"] == 1
    assert closed["velocity"]["average_completed_pts"] == 3.0
    rev = closed["revision"]

    # Closed sprint cannot be edited.
    mod_closed = call_tool(tmp_path, "sprint_manage", {"action": "assign", "project_id": "RCK", "sprint_id": "RCK-S1", "task_ids": ["RCK-8"]})
    assert mod_closed["ok"] is False
    assert mod_closed["error"]["code"] == "sprints.closed"

    # Activate S2 now succeeds & report returns active sprint burndown.
    act = call_tool(tmp_path, "sprint_manage", {"action": "activate", "project_id": "RCK", "sprint_id": "RCK-S2", "expected_revision": rev})
    assert act["ok"] is True and act["sprint"]["status"] == "active"

    rep = call_tool(tmp_path, "sprint_manage", {"action": "report", "project_id": "RCK"})
    assert rep["ok"] is True
    assert rep["sprint"]["sprint_id"] == "RCK-S2"
    assert len(rep["burndown"]) == 14


def test_okr_progress_increasing_decreasing_and_crud(tmp_path: Path):
    listed = call_tool(tmp_path, "okr_manage", {"action": "list", "project_id": "RCK"})
    assert listed["ok"] is True
    assert len(listed["objectives"]) == 2
    # Starter O1: K1 = 7/10 (70.0%), K2 = 9->4->0 (55.6%), avg = 62.8%
    assert listed["objectives"][0]["progress_pct"] == 62.8
    rev = listed["revision"]

    created = call_tool(
        tmp_path,
        "okr_manage",
        {
            "action": "create_objective",
            "project_id": "RCK",
            "title": "Cut build latency",
            "period": "Q2",
            "key_results": [
                {"title": "Median build time", "start_value": 120, "current_value": 90, "target_value": 60, "unit": "sec"},
                {"title": "Flaky test count", "start_value": 10, "current_value": 10, "target_value": 10, "unit": "tests"},
            ],
            "expected_revision": rev,
        },
    )
    assert created["ok"] is True
    obj_id = created["changed_id"]
    obj = next(o for o in created["objectives"] if o["objective_id"] == obj_id)
    assert obj["key_results"][0]["progress_pct"] == 50.0  # decreasing target
    assert obj["key_results"][1]["progress_pct"] == 100.0  # start == current == target
    assert obj["progress_pct"] == 75.0
    rev = created["revision"]

    # Update objective & add a KR, then overshoot current_value -> clamps at 100.0%.
    upd_obj = call_tool(tmp_path, "okr_manage", {"action": "update_objective", "project_id": "RCK", "objective_id": obj_id, "period": "Q3", "expected_revision": rev})
    assert upd_obj["ok"] is True
    rev = upd_obj["revision"]

    added_kr = call_tool(
        tmp_path,
        "okr_manage",
        {"action": "add_key_result", "project_id": "RCK", "objective_id": obj_id, "title": "Cache hit rate", "start_value": 20, "current_value": 20, "target_value": 80, "unit": "%", "expected_revision": rev},
    )
    assert added_kr["ok"] is True
    kr_id = added_kr["changed_id"]
    rev = added_kr["revision"]

    upd_kr = call_tool(tmp_path, "okr_manage", {"action": "update_key_result", "project_id": "RCK", "key_result_id": kr_id, "current_value": 95, "expected_revision": rev})
    assert upd_kr["ok"] is True
    obj_after = next(o for o in upd_kr["objectives"] if o["objective_id"] == obj_id)
    kr_after = next(k for k in obj_after["key_results"] if k["key_result_id"] == kr_id)
    assert kr_after["progress_pct"] == 100.0
    rev = upd_kr["revision"]

    # Delete KR, delete objective, error on missing IDs.
    del_kr = call_tool(tmp_path, "okr_manage", {"action": "delete_key_result", "project_id": "RCK", "key_result_id": kr_id, "expected_revision": rev})
    assert del_kr["ok"] is True
    rev = del_kr["revision"]

    del_obj = call_tool(tmp_path, "okr_manage", {"action": "delete_objective", "project_id": "RCK", "objective_id": obj_id, "expected_revision": rev})
    assert del_obj["ok"] is True
    assert all(o["objective_id"] != obj_id for o in del_obj["objectives"])

    missing = call_tool(tmp_path, "okr_manage", {"action": "update_key_result", "project_id": "RCK", "key_result_id": kr_id, "current_value": 5})
    assert missing["ok"] is False
    assert missing["error"]["code"] == "okrs.not_found"


def test_timebox_logging_and_standup_digest(tmp_path: Path):
    before_proj = call_tool(tmp_path, "project_get", {"project_id": "RCK"})
    proj_rev = before_proj["revision"]
    wrev = before_proj["workspace_revision"]

    read_tb = call_tool(tmp_path, "timebox_log", {"project_id": "RCK"})
    assert read_tb["ok"] is True
    assert read_tb["logged_id"] == 0
    assert read_tb["today_minutes"] == 25
    assert read_tb["week_minutes"] == 75
    assert len(read_tb["by_day"]) == 7

    logged = call_tool(
        tmp_path,
        "timebox_log",
        {"project_id": "RCK", "task_id": "RCK-4", "minutes": 45, "note": "Fixed pipe close", "actor": "ops-worker", "expected_revision": proj_rev},
    )
    assert logged["ok"] is True
    assert logged["logged_id"] > 0
    assert logged["today_minutes"] == 70
    assert logged["week_minutes"] == 120
    # Append-only timebox MUST NOT bump project revision, but DOES bump workspace revision.
    after_proj = call_tool(tmp_path, "project_get", {"project_id": "RCK"})
    assert after_proj["revision"] == proj_rev
    assert after_proj["workspace_revision"] == wrev + 1

    # Stale expected_revision on timebox_log still rejected.
    bad_tb = call_tool(tmp_path, "timebox_log", {"project_id": "RCK", "minutes": 10, "expected_revision": proj_rev + 99})
    assert bad_tb["ok"] is False
    assert bad_tb["error"]["code"] == "apps.revision_conflict"

    # Daily standup digest buckets & Markdown.
    standup = call_tool(tmp_path, "daily_standup", {"project_id": "RCK", "since_days": 5})
    assert standup["ok"] is True
    assert any(t["id"] == "RCK-1" for t in standup["completed_recently"])
    assert {t["id"] for t in standup["in_progress"]} >= {"RCK-2", "RCK-3", "RCK-4"}
    assert any(t["id"] == "RCK-7" for t in standup["blocked"])
    assert any(t["id"] == "RCK-3" for t in standup["blocked"])  # held by RCK-2
    assert "# Standup" in standup["markdown"]
    assert "RCK-7" in standup["markdown"]


# ------------------------------------------------------------------ 5. Export Safety & Session State


def test_export_report_formats_injection_safety_and_off_c_guard(tmp_path: Path):
    # Add a task containing spreadsheet formula & HTML XSS characters.
    call_tool(
        tmp_path,
        "task_create",
        {
            "project_id": "RCK",
            "title": "=CMD('calc') <script>alert(1)</script>",
            "assignee": "@evil",
            "tags": ["+formula"],
        },
    )

    md = call_tool(tmp_path, "export_report", {"project_id": "RCK", "format": "markdown", "destination": "inline"})
    assert md["ok"] is True
    assert md["media_type"] == "text/markdown"
    assert "sprint brief" in md["content"]

    csv_res = call_tool(tmp_path, "export_report", {"project_id": "RCK", "format": "csv", "destination": "inline"})
    assert csv_res["ok"] is True
    assert "'=CMD('calc')" in csv_res["content"]
    assert "'@evil" in csv_res["content"]
    assert "'+formula" in csv_res["content"]

    html_res = call_tool(tmp_path, "export_report", {"project_id": "RCK", "format": "html", "destination": "inline"})
    assert html_res["ok"] is True
    assert "<script>alert(1)</script>" not in html_res["content"]
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in html_res["content"]
    assert "Content-Security-Policy" in html_res["content"]

    # File export off C: succeeds, respects overwrite=false, succeeds on overwrite=true.
    if not reports.is_system_drive(str(tmp_path)):
        file_res = call_tool(
            tmp_path,
            "export_report",
            {"project_id": "RCK", "format": "markdown", "destination": "file", "filename": "launch-brief.md"},
        )
        assert file_res["ok"] is True
        exported = tmp_path / "exports" / "launch-brief.md"
        assert exported.is_file()
        assert file_res["path"].endswith("/exports/launch-brief.md")

        exists_err = call_tool(
            tmp_path,
            "export_report",
            {"project_id": "RCK", "format": "markdown", "destination": "file", "filename": "launch-brief.md"},
        )
        assert exists_err["ok"] is False
        assert exists_err["error"]["code"] == "export.file_exists"

        overwritten = call_tool(
            tmp_path,
            "export_report",
            {"project_id": "RCK", "format": "markdown", "destination": "file", "filename": "launch-brief.md", "overwrite": True},
        )
        assert overwritten["ok"] is True

    # Reject traversal, folders, wrong extension, Windows reserved device names, and C: / /mnt/c paths.
    for bad_name in ("../escape.md", "sub/file.md", "bad\\file.md", "CON.md", "nul.md", "wrong.txt", "trail."):
        bad = call_tool(
            tmp_path,
            "export_report",
            {"project_id": "RCK", "format": "markdown", "destination": "file", "filename": bad_name},
        )
        assert bad["ok"] is False
        assert bad["error"]["code"] == "export.unsafe_path"

    assert reports.is_system_drive(r"C:\Users\demo\exports\out.md") is True
    assert reports.is_system_drive(r"\\?\C:\Temp\out.md") is True
    assert reports.is_system_drive("/mnt/c/Users/demo/out.md") is True
    assert reports.is_system_drive("/mnt/c") is True
    assert reports.is_system_drive(r"E:\AgentRocko_tmp\exports\out.md") is False
    assert reports.is_system_drive("/tmp/rocko/exports/out.md") is False

    c_blocked = call_tool(
        tmp_path,
        "export_report",
        {"project_id": "RCK", "format": "markdown", "destination": "file", "filename": "blocked.md"},
        context={"workspace_dir": r"C:\Windows\Temp"},
    )
    assert c_blocked["ok"] is False
    assert c_blocked["error"]["code"] == "export.unsafe_path"


def test_session_state_updates_conflicts_and_clear_activity(tmp_path: Path):
    s0 = call_tool(tmp_path, "session_state", {"action": "get"})
    assert s0["ok"] is True
    assert s0["active_project_id"] == "RCK"
    assert s0["active_view"] == "board"
    rev = s0["revision"]

    s1 = call_tool(
        tmp_path,
        "session_state",
        {
            "action": "update",
            "active_view": "ops",
            "active_id": "RCK-2",
            "note": "Reviewing smoke test",
            "actor": "reviewer",
            "expected_revision": rev,
        },
    )
    assert s1["ok"] is True
    assert s1["active_view"] == "ops"
    assert s1["active_id"] == "RCK-2"
    assert s1["actor"] == "reviewer"
    assert s1["revision"] == rev + 1
    assert any(a["detail"] == "Reviewing smoke test" for a in s1["activity"])

    conflict = call_tool(
        tmp_path,
        "session_state",
        {"action": "update", "active_view": "sprint", "expected_revision": rev},
    )
    assert conflict["ok"] is False
    assert conflict["error"]["code"] == "apps.revision_conflict"
    assert conflict["current_revision"] == s1["revision"]

    cleared = call_tool(
        tmp_path,
        "session_state",
        {"action": "clear_activity", "expected_revision": s1["revision"]},
    )
    assert cleared["ok"] is True
    assert cleared["activity"] == []


# ------------------------------------------------------------------ 6. CLI, Stdin Envelopes & 36 KiB Stdout Budget


def test_cli_flags_stdin_envelopes_and_stdout_budget(tmp_path: Path):
    env = {**os.environ, "PYTHONDONTWRITEBYTECODE": "1"}

    # --list-tools
    listed = subprocess.run(
        [sys.executable, str(SRC_DIR / "main.py"), "--list-tools"],
        capture_output=True,
        text=True,
        check=True,
        env=env,
    )
    parsed_list = json.loads(listed.stdout)
    assert parsed_list["ok"] is True
    assert len(parsed_list["tools"]) == 14

    # --tool + --arguments
    cli_ok = subprocess.run(
        [sys.executable, str(SRC_DIR / "main.py"), "--data-dir", str(tmp_path), "--tool", "preflight", "--arguments", "{}"],
        capture_output=True,
        text=True,
        check=True,
        env=env,
    )
    assert json.loads(cli_ok.stdout)["storage_ok"] is True

    cli_bad = subprocess.run(
        [sys.executable, str(SRC_DIR / "main.py"), "--data-dir", str(tmp_path), "--tool", "preflight", "--arguments", "{bad"],
        capture_output=True,
        text=True,
        env=env,
    )
    assert cli_bad.returncode == 1
    assert json.loads(cli_bad.stdout)["error"]["code"] == "apps.invalid_arguments"

    # Stdin host protocol v1 envelope + JSONL batch
    host_env = json.dumps({"protocol": 1, "job_id": "job-abc", "tool": "project_list", "arguments": {}, "data_dir": str(tmp_path)})
    proc_v1 = subprocess.run(
        [sys.executable, str(SRC_DIR / "main.py")],
        input=host_env + "\n",
        capture_output=True,
        text=True,
        check=True,
        env=env,
    )
    v1_out = json.loads(proc_v1.stdout)
    assert v1_out["protocol"] == 1
    assert v1_out["job_id"] == "job-abc"
    assert v1_out["ok"] is True
    assert v1_out["result"]["ok"] is True

    jsonl = "\n".join([
        json.dumps({"tool": "preflight", "arguments": {}, "data_dir": str(tmp_path)}),
        json.dumps({"tool": "session_state", "arguments": {"action": "get"}, "data_dir": str(tmp_path)}),
    ]) + "\n"
    proc_jsonl = subprocess.run(
        [sys.executable, str(SRC_DIR / "main.py")],
        input=jsonl,
        capture_output=True,
        text=True,
        check=True,
        env=env,
    )
    lines = [json.loads(line) for line in proc_jsonl.stdout.strip().splitlines()]
    assert len(lines) == 2 and all(item["ok"] for item in lines)

    # 36 KiB stdout budget enforcement with honest paging & closed output schema.
    # Seed 220 tasks with realistic long titles/assignees in one transaction to exceed 36 KiB cleanly.
    store = Store(tmp_path / "app.sqlite3")
    store.init()
    with store.write() as conn:
        seq = conn.execute("SELECT task_seq FROM cc_projects WHERE id = 'RCK'").fetchone()[0]
        long_title = "High-volume operational telemetry check " + ("metric-" * 14)
        long_desc = "Detailed operational rollout runbook body. " * 25
        rows = []
        for i in range(1, 221):
            seq += 1
            rows.append((
                f"RCK-{seq}",
                "RCK",
                seq,
                f"{long_title} #{i:03d}"[:158],
                long_desc,
                "todo",
                "medium",
                "Operations-Specialist-Team-Lead",
                json.dumps(["scale", f"batch-{i % 5}"]),
                3,
                "",
                "",
                "2026-01-01T00:00:00Z",
                "2026-01-01T00:00:00Z",
                "",
            ))
        conn.executemany(
            "INSERT INTO cc_tasks (id, project_id, seq, title, description, status, priority, assignee, "
            "tags, estimate_pts, due_date, sprint_id, created_at, updated_at, completed_on) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            rows,
        )
        conn.execute("UPDATE cc_projects SET task_seq = ?, revision = revision + 1 WHERE id = 'RCK'", (seq,))

    big_list = subprocess.run(
        [
            sys.executable,
            str(SRC_DIR / "main.py"),
            "--data-dir",
            str(tmp_path),
            "--tool",
            "task_list",
            "--arguments",
            json.dumps({"project_id": "RCK", "limit": 200}),
        ],
        capture_output=True,
        env=env,
        check=True,
    )
    assert len(big_list.stdout) <= app_main.MAX_HOST_RESULT_BYTES + 2
    payload = json.loads(big_list.stdout.decode("utf-8"))
    assert payload["ok"] is True
    assert payload["truncated"] is True
    assert payload["returned"] == len(payload["tasks"])
    assert payload["next_offset"] == payload["returned"]
    assert_matches_schema(tool_specs()["task_list"]["output_schema"], payload, path="task_list.truncated")

    big_project = call_tool(tmp_path, "project_get", {"project_id": "RCK"})
    assert big_project["ok"] is True
    assert big_project["truncated"] is True
    assert len(json.dumps(big_project, ensure_ascii=False, separators=(",", ":")).encode("utf-8")) <= app_main.MAX_HOST_RESULT_BYTES

    big_export = call_tool(tmp_path, "export_report", {"project_id": "RCK", "format": "html", "destination": "inline"})
    encoded_export = json.dumps(big_export, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    assert len(encoded_export) <= app_main.MAX_HOST_RESULT_BYTES
    assert big_export["truncated"] is True


# ------------------------------------------------------------------ 7. Secret Scan & UI CSP / Bridge Checks


def test_distributable_files_have_no_secrets():
    findings: list[tuple[str, str]] = []
    for root, dirs, files in os.walk(ROOT, followlinks=False):
        rel_root = Path(root).relative_to(ROOT)
        dirs[:] = [
            d for d in sorted(dirs)
            if d not in EXCLUDED_ANY_DEPTH_DIRS
            and not d.startswith("tmp_test_")
            and not (rel_root == Path(".") and d in PRIVATE_TOP_DIRS)
        ]
        for fname in sorted(files):
            if fname.lower().endswith((".pyc", ".pyo")):
                continue
            fpath = Path(root) / fname
            if fpath.is_symlink() or not fpath.is_file():
                continue
            raw = fpath.read_bytes()
            if b"\x00" in raw[:4096]:
                continue
            text = raw.decode("utf-8", errors="ignore")
            rel = fpath.relative_to(ROOT).as_posix()
            for kind, pat in SECRET_PATTERNS:
                if pat.search(text):
                    findings.append((rel, kind))
    assert findings == [], f"Secret-shaped tokens found: {findings}"


def test_ui_strict_csp_no_xss_and_full_14_tool_bridge_wiring():
    html = (UI_DIR / "index.html").read_text(encoding="utf-8")
    expected_csp = (
        "default-src 'none'; script-src 'self'; style-src 'self'; "
        "img-src 'self' data: blob:; font-src 'self'; "
        "base-uri 'none'; form-action 'none'; object-src 'none'"
    )
    assert expected_csp in html
    assert '<script type="module" src="app.js"></script>' in html
    assert not re.search(r"<script(?![^>]*\bsrc=)[^>]*>", html, re.IGNORECASE)
    assert not re.search(r"<style\b", html, re.IGNORECASE)
    assert not re.search(r'\sstyle\s*=', html, re.IGNORECASE)
    assert not re.search(r'\son[a-z]+\s*=', html, re.IGNORECASE)

    js_files = sorted(UI_DIR.glob("*.js"))
    assert len(js_files) >= 4
    combined_ui_js = ""
    for js_file in js_files:
        source = js_file.read_text(encoding="utf-8")
        combined_ui_js += "\n" + source
        for forbidden in (
            "innerHTML",
            "outerHTML",
            "insertAdjacentHTML",
            "document.write",
            "eval(",
            "new Function",
            "fetch(",
            "https://",
        ):
            assert forbidden not in source, f"Forbidden pattern {forbidden!r} in {js_file.name}"
        # Only SVG XML namespace URI is permitted with http://.
        for match in re.finditer(r"http://[^\s'\"]+", source):
            assert match.group(0) == "http://www.w3.org/2000/svg", f"Unexpected URL {match.group(0)!r} in {js_file.name}"

    bridge_js = (UI_DIR / "bridge.js").read_text(encoding="utf-8")
    for token in (
        "APP_ID = 'rocko-command-center'",
        "BRIDGE_PROTOCOL = 'rocko-app-bridge'",
        "BRIDGE_VERSION = 1",
        "app.ready",
        "app.invoke",
        "host.init",
        "host.invoke.result",
        "host.invoke.error",
        "host.state.changed",
    ):
        assert token in bridge_js, f"Missing bridge protocol token: {token}"

    # Verify all 14 manifest tools are wired in the UI code (excluding demo.js).
    live_ui_js = "\n".join(
        p.read_text(encoding="utf-8") for p in js_files if p.name != "demo.js"
    )
    for tool_name in tool_specs():
        assert f"'{tool_name}'" in live_ui_js or f'"{tool_name}"' in live_ui_js, (
            f"Manifest tool {tool_name!r} is not wired in live UI modules"
        )

    # Syntax-check every JS module with Node when installed.
    node = shutil.which("node")
    if node:
        for js_file in js_files:
            proc = subprocess.run([node, "--check", str(js_file)], capture_output=True, text=True)
            assert proc.returncode == 0, f"node --check failed for {js_file.name}: {proc.stderr}"


def test_host_database_precedence_and_table_isolation(tmp_path, monkeypatch):
    db = tmp_path / "host.db"
    monkeypatch.setenv("ROCKO_APP_DB_PATH", str(tmp_path / "env.db"))
    conn = sqlite3.connect(db)
    try:
        conn.execute("CREATE TABLE app_state (marker TEXT)")
        conn.execute("INSERT INTO app_state VALUES ('keep')")
        conn.commit()
    finally:
        conn.close()
    result = call_tool(tmp_path, "preflight", context={"db_path": str(db), "data_dir": str(tmp_path)})
    assert result["storage_ok"]
    with Store(db).read() as conn:
        assert conn.execute("SELECT * FROM app_state").fetchone()[0] == "keep"
        assert conn.execute("SELECT COUNT(*) FROM cc_tasks").fetchone()[0] == 8
    assert not (tmp_path / "app.sqlite3").exists()
    assert not (tmp_path / "env.db").exists()


def test_connections_close_even_on_rollback(tmp_path, monkeypatch):
    handles = []
    connect = sqlite3.connect

    def tracked(*args, **kwargs):
        handles.append(connect(*args, **kwargs))
        return handles[-1]

    monkeypatch.setattr(sqlite3, "connect", tracked)
    assert call_tool(tmp_path, "preflight")["ok"]
    assert not call_tool(tmp_path, "task_update", {"task_id": "RCK-2", "depends_on": ["RCK-3"]})["ok"]
    assert len(handles) == 4
    for conn in handles:
        with pytest.raises(sqlite3.ProgrammingError):
            conn.execute("SELECT 1")


def test_session_project_switch_invalidates_stale_selection(tmp_path):
    first = call_tool(tmp_path, "session_state", {"action": "update", "active_id": "RCK-1"})
    call_tool(tmp_path, "project_create", {"key": "CC", "name": "New", "actor": "planner"})
    now = call_tool(tmp_path, "session_state")
    assert (now["active_project_id"], now["active_id"], now["actor"]) == ("CC", "", "planner")
    assert now["revision"] == first["revision"] + 1
    stale = call_tool(tmp_path, "session_state", {"action": "clear_activity", "expected_revision": first["revision"]})
    assert stale["current_revision"] == now["revision"]
    assert not call_tool(tmp_path, "task_list", {"task_id": "RCK-1", "project_id": "CC"})["ok"]


@pytest.mark.parametrize("tool,args", [
    ("sprint_manage", {"action": "close", "sprint_id": "RCK-S1"}),
    ("okr_manage", {"action": "delete_objective", "objective_id": "RCK-O1"}),
    ("task_update", {"task_id": "RCK-2", "delete": True}),
    ("timebox_log", {"minutes": 5}),
    ("project_create", {"key": "XX", "name": "New"}),
])
def test_stale_write_is_atomic(tmp_path, tool, args):
    call_tool(tmp_path, "task_create", {"title": "winner"})
    before = call_tool(tmp_path, "session_state")
    result = call_tool(tmp_path, tool, {**args, "expected_revision": 1})
    assert result["error"]["code"] == "apps.revision_conflict"
    assert result["current_revision"] == 2
    assert call_tool(tmp_path, "session_state") == before


def test_tarjan_separates_self_pair_and_larger_components():
    graph = {"a": ["a"], "b": ["c", "a"], "c": ["b"], "d": ["e", "b"],
             "e": ["f"], "f": ["d", "e"], "tail": ["d", "missing"]}
    assert sorted(reports.find_cycles(graph)) == [["a"], ["b", "c"], ["d", "e", "f"]]


def test_tarjan_deep_chain_no_recursion():
    graph = {str(i): [str(i + 1)] for i in range(5000)}
    assert reports.find_cycles(graph) == []
    graph["5000"] = ["4998"]
    assert reports.find_cycles(graph) == [["4998", "4999", "5000"]]


def test_preflight_cross_project_corruption(tmp_path):
    call_tool(tmp_path, "project_create", {"key": "ZZ", "name": "Other"})
    call_tool(tmp_path, "task_create", {"title": "Other task"})
    with Store(tmp_path / "app.sqlite3").write() as conn:
        conn.executemany("INSERT INTO cc_deps VALUES (?,?)",
                         [("ZZ-1", "RCK-8"), ("RCK-8", "ZZ-1"), ("RCK-2", "RCK-2")])
    assert call_tool(tmp_path, "preflight")["cycle_count"] == 2


def test_chain_holds_clear_one_predecessor_at_a_time(tmp_path):
    call_tool(tmp_path, "task_update", {"task_id": "RCK-6", "status": "backlog"})
    blocked = call_tool(tmp_path, "daily_standup")["blocked"]
    assert {t["id"]: t["waiting_on"] for t in blocked}["RCK-6"] == ["RCK-3"]
    call_tool(tmp_path, "task_update", {"task_id": "RCK-2", "status": "done"})
    holds = call_tool(tmp_path, "dependency_audit")["blocked_by_predecessors"]
    assert {t["task_id"]: t["waiting_on"] for t in holds} == {"RCK-6": ["RCK-3"], "RCK-7": ["RCK-5"]}


def test_close_freezes_scope_and_reopen_releases_task(tmp_path):
    closed = call_tool(tmp_path, "sprint_manage", {"action": "close", "sprint_id": "RCK-S1"})
    assert closed["sprint"]["task_count"] == 7
    assert len(closed["carried_over"]) == 6
    reopened = call_tool(tmp_path, "task_update", {"task_id": "RCK-1", "status": "todo", "estimate_pts": 97})
    assert reopened["task"]["sprint_id"] == ""
    report = call_tool(tmp_path, "sprint_manage", {"action": "report", "sprint_id": "RCK-S1"})
    for field in ("sprint", "burndown", "velocity"):
        assert report[field] == closed[field]


def test_velocity_all_time_count_and_rolling_window():
    rows = [{"sprint_id": str(i), "status": "closed", "name": str(i),
             "committed_pts": 10, "completed_pts": i} for i in range(9, -1, -1)]
    velocity = planning._velocity(rows)
    assert velocity["closed_sprints"] == 10
    assert len(velocity["history"]) == 8
    assert velocity["average_completed_pts"] == 5.5


def test_single_day_and_planned_burndown(tmp_path):
    day = date.today().isoformat()
    planned = call_tool(tmp_path, "sprint_manage", {"action": "create", "name": "One",
                         "start_date": day, "end_date": day, "task_ids": ["RCK-8"]})
    assert planned["burndown"] == [{"date": day, "ideal": 0.0}]
    call_tool(tmp_path, "sprint_manage", {"action": "close", "sprint_id": "RCK-S1"})
    active = call_tool(tmp_path, "sprint_manage", {"action": "activate", "sprint_id": "RCK-S2"})
    assert active["burndown"][0]["remaining"] == 3


@pytest.mark.parametrize("start", ["9999-12-31", "2026-W01-1", "2026-02-29"])
def test_sprint_date_errors_typed(tmp_path, start):
    result = call_tool(tmp_path, "sprint_manage", {"action": "create", "name": "Bad", "start_date": start})
    assert result["error"]["code"] == "apps.invalid_arguments"


@pytest.mark.parametrize("start,current,target,pct", [
    (0, 0, 0, 100), (0, -1, 0, 0), (-10, -5, 0, 50), (0, -4, -8, 50),
    (-1, -20, -10, 100), (10, 12, 0, 0), (-10, -11, 10, 0), (-1e12, 0, 1e12, 50),
])
def test_okr_bounds(start, current, target, pct):
    assert planning.progress(start, current, target) == pct


def test_standup_single_local_day_and_future_exclusion(tmp_path, monkeypatch):
    call_tool(tmp_path, "preflight")
    with Store(tmp_path / "app.sqlite3").write() as conn:
        conn.executemany("UPDATE cc_tasks SET status='done', completed_on=? WHERE id=?",
                         [("2028-02-29", "RCK-1"), ("2028-03-01", "RCK-2"), ("2028-02-28", "RCK-3")])
        conn.execute("UPDATE cc_tasks SET due_date='2028-03-03' WHERE id='RCK-4'")
    clock = iter([date(2028, 2, 29)])
    monkeypatch.setattr(reports, "today", lambda: next(clock))
    digest = call_tool(tmp_path, "daily_standup", {"since_days": 0})
    assert digest["date"] == "2028-02-29" and digest["date"] in digest["markdown"]
    assert [t["id"] for t in digest["completed_recently"]] == ["RCK-1"]
    assert "RCK-4" in {t["id"] for t in digest["due_soon"]}


def test_csv_control_characters_and_quoted_rows(tmp_path):
    title = '\ufeff  =1\r+2,"quoted"\nnext'
    call_tool(tmp_path, "task_create", {"title": title, "assignee": "\u200b@sum", "tags": ["＋2"]})
    content = call_tool(tmp_path, "export_report", {"format": "csv"})["content"]
    rows = list(csv.DictReader(io.StringIO(content, newline="")))
    assert len(rows) == 9
    row = next(r for r in rows if r["id"] == "RCK-9")
    assert row["title"] == "'" + title
    assert row["assignee"].startswith("'") and row["tags"].startswith("'")


def test_html_csp_matches_exact_static_css(tmp_path):
    bad = '</title><img src=x onerror="alert(1)">'
    call_tool(tmp_path, "project_create", {"name": bad, "key": "XX"})
    call_tool(tmp_path, "okr_manage", {"action": "create_objective", "title": bad})
    content = call_tool(tmp_path, "export_report", {"format": "html"})["content"]
    css = re.search("<style>(.*?)</style>", content)[1]
    digest = base64.b64encode(hashlib.sha256(css.encode()).digest()).decode()
    assert f"style-src 'sha256-{digest}'" in content
    assert bad not in content and "unsafe-inline" not in content and "&lt;img" in content


@pytest.mark.parametrize("path", [r"\\.\c:\tmp", "C:relative", "/mnt//C/path", "/mnt/d/../c/file",
                                   r"\\wsl.localhost\Ubuntu\mnt\c\file"])
def test_system_drive_aliases(path):
    assert reports.is_system_drive(path)


def test_no_clobber_when_destination_appears_mid_export(tmp_path, monkeypatch):
    if reports.is_system_drive(tmp_path):
        pytest.skip("file exports disabled on system drive")
    target = tmp_path / "exports" / "race.md"
    create = reports.tempfile.NamedTemporaryFile

    def competing_writer(**kwargs):
        target.write_text("winner", encoding="utf8")
        return create(**kwargs)

    monkeypatch.setattr(reports.tempfile, "NamedTemporaryFile", competing_writer)
    result = call_tool(tmp_path, "export_report", {"destination": "file", "filename": "race.md"})
    assert result["error"]["code"] == "export.file_exists"
    assert target.read_text(encoding="utf8") == "winner"
    assert not list(target.parent.glob("*.part"))


def test_fit_also_caps_short_arrays_without_mutation():
    value = {"ok": True, "cycles": [{"task_ids": ["X"] * 2100}]}
    fitted = app_main.fit(value)
    assert fitted["truncated"] and len(fitted["cycles"][0]["task_ids"]) == 2048
    assert len(value["cycles"][0]["task_ids"]) == 2100


def test_jsonl_surrogate_bad_integer_and_valid_followup(tmp_path):
    raw = b'{"tool":"\\ud800"}\n{"tool":"preflight","arguments":' + b'1' * 5000 + b'}\n{"tool":"preflight"}'
    proc = subprocess.run([sys.executable, str(SRC_DIR / "main.py"), "--data-dir", str(tmp_path)],
                          input=raw, capture_output=True, check=True)
    assert [json.loads(line)["ok"] for line in proc.stdout.splitlines()] == [False, False, True]


def test_protocol_budget_includes_wrapper_and_unicode(tmp_path):
    db = tmp_path / "host.sqlite3"
    store = Store(db)
    store.init()
    with store.write() as conn:
        conn.executemany("INSERT INTO cc_tasks(id,project_id,seq,title,status,priority,created_at,updated_at) "
                         "VALUES (?, 'RCK', ?, ?, 'todo','medium','','')",
                         [(f"RCK-{i}", i, "🧭" * 160) for i in range(9, 120)])
    request = {"protocol": 1, "job_id": "j" * 512, "tool": "task_list", "context": {"db_path": str(db)},
               "data_dir": str(tmp_path), "arguments": {"limit": 200, "offset": 4}}
    proc = subprocess.run([sys.executable, str(SRC_DIR / "main.py")], input=json.dumps(request).encode(),
                          capture_output=True, check=True)
    assert len(proc.stdout) <= app_main.MAX_HOST_RESULT_BYTES
    page = json.loads(proc.stdout)["result"]
    assert page["truncated"] and page["next_offset"] == 4 + len(page["tasks"])
    assert not (tmp_path / "app.sqlite3").exists()


def test_velocity_uses_closure_order(tmp_path):
    def sprint(action, **args):
        return call_tool(tmp_path, "sprint_manage", {"action": action, **args})

    sprint("create", name="Older plan")
    sprint("create", name="Newer plan")
    sprint("close", sprint_id="RCK-S1")
    for sid in ("RCK-S3", "RCK-S2"):
        sprint("activate", sprint_id=sid)
        sprint("close", sprint_id=sid)
    report = sprint("report")
    assert report["sprint"]["sprint_id"] == "RCK-S2"
    assert [s["sprint_id"] for s in report["velocity"]["history"]] == ["RCK-S1", "RCK-S3", "RCK-S2"]


def test_delete_selected_task_clears_session(tmp_path):
    before = call_tool(tmp_path, "session_state", {"action": "update", "active_id": "RCK-7"})
    call_tool(tmp_path, "task_update", {"task_id": "RCK-7", "delete": True})
    after = call_tool(tmp_path, "session_state")
    assert after["active_id"] == "" and after["revision"] == before["revision"] + 1


def test_keyboard_selection_and_filter_guard():
    node = shutil.which("node")
    if not node:
        pytest.skip("Node is unavailable")
    source = (UI_DIR / "app.js").read_text(encoding="utf8")
    handlers = source[source.index("function moveSelection"):source.index("/** The host reports")]
    script = source[source.index("const VIEWS"):source.index("const app =")] + handlers + """
        import assert from 'node:assert/strict';
        import { STATUSES } from './ui/dom.js';
        const $ = () => ({open: false});
        const cards = ['AA-1', 'AA-2'].map(task => ({
          dataset: {task}, focus() {}, scrollIntoView() {},
        }));
        let visible = true;
        const document = {querySelectorAll: () => cards, querySelector: () => visible};
        const moves = [];
        const app = {view: 'board', selectedId: '', data: {tasks: [{id: 'AA-1', status: 'todo'}]},
          select(id) {this.selectedId = id}, moveTask(...args) {moves.push(args)}};
        const press = (key, extra={}) => onKey({key, preventDefault() {}, target: {matches: () => false}, ...extra});
        press('k'); assert.equal(app.selectedId, 'AA-2');
        press('j'); assert.equal(app.selectedId, 'AA-1');
        press(']', {isComposing: true}); press(']', {repeat: true});
        press(']', {target: {matches: () => true}});
        visible = false; press(']'); assert.equal(moves.length, 0);
        visible = true; press(']'); assert.deepEqual(moves, [['AA-1', 'in_progress']]);
        press('Escape'); assert.equal(app.selectedId, '');
    """
    subprocess.run([node, "--input-type=module", "-e", script], cwd=ROOT, check=True)


def test_markdown_reports_escape_html_metacharacters(tmp_path: Path):
    proj = call_tool(tmp_path, "project_create", {"name": "Ops & <Core> Team", "key": "ESC"})
    assert proj["ok"]
    created = call_tool(
        tmp_path,
        "task_create",
        {
            "project_id": "ESC",
            "title": "Fix <script> & >2s lag",
            "status": "in_progress",
            "assignee": "Dev <A&B>",
        },
    )
    assert created["ok"]
    sprint = call_tool(
        tmp_path,
        "sprint_manage",
        {
            "action": "create",
            "project_id": "ESC",
            "name": "Sprint <1> & Go",
            "goal": "Keep latency < 50ms & error == 0",
            "task_ids": [created["task"]["id"]],
            "activate": True,
        },
    )
    assert sprint["ok"]
    okr = call_tool(
        tmp_path,
        "okr_manage",
        {
            "action": "create_objective",
            "project_id": "ESC",
            "title": "Zero <XSS> & Drift",
            "key_results": [
                {"title": "Latency < 100ms & steady", "start_value": 200, "current_value": 90, "target_value": 50, "unit": "<ms&p99>"}
            ],
        },
    )
    assert okr["ok"]

    standup = call_tool(tmp_path, "daily_standup", {"project_id": "ESC"})
    assert standup["ok"]
    assert "<script>" not in standup["markdown"]
    assert "Ops &amp; &lt;Core&gt; Team" in standup["markdown"]
    assert "Fix &lt;script&gt; &amp; &gt;2s lag" in standup["markdown"]
    assert "Dev &lt;A&amp;B&gt;" in standup["markdown"]

    exported = call_tool(tmp_path, "export_report", {"project_id": "ESC", "format": "markdown", "destination": "inline"})
    assert exported["ok"]
    md = exported["content"]
    assert "<script>" not in md and "<XSS>" not in md and "<ms&p99>" not in md
    assert "Ops &amp; &lt;Core&gt; Team" in md
    assert "Sprint &lt;1&gt; &amp; Go" in md
    assert "Keep latency &lt; 50ms &amp; error == 0" in md
    assert "Zero &lt;XSS&gt; &amp; Drift" in md
    assert "&lt;ms&amp;p99&gt;" in md


def test_host_app_state_revision_bumped_on_content_writes_only(tmp_path: Path):
    db = tmp_path / "app.sqlite3"
    con = sqlite3.connect(db)
    try:
        con.execute(
            "CREATE TABLE app_state (id INTEGER PRIMARY KEY, state_json TEXT NOT NULL, "
            "state_revision INTEGER NOT NULL DEFAULT 1, updated_at_ns INTEGER NOT NULL DEFAULT 0)"
        )
        con.execute("INSERT INTO app_state (id, state_json, state_revision, updated_at_ns) VALUES (1, '{}', 1, 0)")
        con.commit()
    finally:
        con.close()

    def host_rev() -> int:
        c = sqlite3.connect(db)
        try:
            return c.execute("SELECT state_revision FROM app_state WHERE id = 1").fetchone()[0]
        finally:
            c.close()

    # session_state update MUST NOT bump app_state.state_revision.
    assert call_tool(tmp_path, "session_state", {"action": "update", "active_view": "ops"})["ok"]
    assert host_rev() == 1

    # Content writes MUST bump app_state.state_revision.
    assert call_tool(tmp_path, "task_create", {"project_id": "RCK", "title": "Bump host rev"})["ok"]
    assert host_rev() == 2
    assert call_tool(tmp_path, "timebox_log", {"project_id": "RCK", "minutes": 15})["ok"]
    assert host_rev() == 3


def test_ui_publish_coalescing_and_no_eager_open_task_publish():
    app_js = (UI_DIR / "app.js").read_text(encoding="utf-8")
    # publish() must coalesce behind in-flight refreshing/load.
    pub_fn = re.search(r"function publish\(\)\s*\{(.*?)\n\}", app_js, re.S)
    assert pub_fn
    assert "while (refreshing)" in pub_fn.group(1) and "publishQueued" in pub_fn.group(1)
    # openTask() must NOT eagerly call publish() on modal open.
    open_fn = re.search(r"app\.openTask\s*=\s*async\s*\(taskId\)\s*=>\s*\{(.*?)\n\};", app_js, re.S)
    assert open_fn and "publish(" not in open_fn.group(1)
