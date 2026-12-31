"""Entrypoint: host bootstrap ``invoke``, CLI flags, and stdin JSON / JSONL envelopes."""
from __future__ import annotations

import argparse
import json
import math
import os
import sys
from functools import lru_cache
from pathlib import Path

SRC_DIR = Path(__file__).resolve().parent
APP_DIR = SRC_DIR.parent
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

import tools  # noqa: E402
from storage import AppError, Store, clean  # noqa: E402

MAX_HOST_RESULT_BYTES = 36_000
MAX_STDIN_BYTES = 4 * 1024 * 1024


@lru_cache(maxsize=1)
def manifest() -> dict:
    return json.loads((APP_DIR / "rocko-app.json").read_text(encoding="utf-8"))


def validate(schema: dict, value: object, path: str = "arguments") -> None:
    """Enforce the manifest input schema, mirroring the host's rules."""
    def fail(message: str) -> None:
        raise AppError("apps.invalid_arguments", f"{path} {message}")

    kind = schema["type"]
    if kind == "object":
        if not isinstance(value, dict):
            fail("must be an object")
        props = schema.get("properties", {})
        extra = sorted(str(k) for k in set(value) - set(props))
        if extra:
            fail(f"contains unexpected field: {extra[0][:64]}")
        for name in schema.get("required", []):
            if name not in value:
                fail(f"requires {name}")
        for name, item in value.items():
            validate(props[name], item, f"{path}.{name}")
        return
    if kind == "array":
        if not isinstance(value, list):
            fail("must be an array")
        if len(value) > schema.get("maxItems", 256):
            fail("has too many items")
        for index, item in enumerate(value):
            validate(schema["items"], item, f"{path}[{index}]")
        return
    if kind == "string":
        if not isinstance(value, str):
            fail("must be a string")
        if len(value) > schema.get("maxLength", 16_384):
            fail(f"is longer than {schema.get('maxLength', 16_384)} characters")
        try:
            value.encode("utf-8")
        except UnicodeEncodeError:
            fail("is not valid Unicode")
    elif kind == "boolean":
        if not isinstance(value, bool):
            fail("must be a boolean")
    else:
        allowed = int if kind == "integer" else (int, float)
        if isinstance(value, bool) or not isinstance(value, allowed) or (
                isinstance(value, float) and not math.isfinite(value)):
            fail(f"must be {'an integer' if kind == 'integer' else 'a number'}")
        if "minimum" in schema and value < schema["minimum"]:
            fail(f"must be >= {schema['minimum']}")
        if "maximum" in schema and value > schema["maximum"]:
            fail(f"must be <= {schema['maximum']}")
    if "enum" in schema and value not in schema["enum"]:
        fail(f"must be one of {', '.join(map(str, schema['enum']))}")


def _size(value: object) -> int:
    return len(json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))


def _shrinkable(node: object, found: list) -> None:
    """Collect (size, container, key) for every list and long string."""
    items = node.items() if isinstance(node, dict) else enumerate(node) if isinstance(node, list) else ()
    for key, child in items:
        if (isinstance(child, list) and child) or (isinstance(child, str) and len(child) > 160):
            found.append((_size(child), node, key))
        _shrinkable(child, found)


def _oversized_array(node: object, trim: bool = False) -> bool:
    if isinstance(node, list):
        if len(node) > 2048:
            if not trim:
                return True
            del node[2048:]
        return any(_oversized_array(item, trim) for item in node)
    if isinstance(node, dict):
        return any(_oversized_array(item, trim) for item in node.values())
    return False


def fit(result: dict, limit: int = MAX_HOST_RESULT_BYTES) -> dict:
    """Trim the largest list or text until the payload fits. Adds only ``truncated``."""
    if _size(result) <= limit and not _oversized_array(result):
        return result
    result = json.loads(json.dumps(result, ensure_ascii=False))
    _oversized_array(result, trim=True)
    result["truncated"] = True
    while True:
        if "returned" in result and "tasks" in result:
            result["returned"] = len(result["tasks"])
            end = result.get("offset", 0) + result["returned"]
            if end < result.get("total", 0):
                result["next_offset"] = end
        if _size(result) <= limit:
            return result
        found: list = []
        _shrinkable(result, found)
        if not found:
            return {"ok": False, "truncated": True,
                    "error": {"code": "apps.result_too_large", "message": "Result exceeds the host limit"}}
        _, container, key = max(found, key=lambda entry: entry[0])
        child = container[key]
        if isinstance(child, str):
            container[key] = child[: int(len(child) * 0.8)]
        else:
            del child[len(child) - max(1, len(child) // 8):]


def _db_path(context: dict, data_dir: object) -> Path:
    if context.get("db_path"):
        return Path(context["db_path"])
    if data_dir:
        return Path(str(data_dir)) / "app.sqlite3"
    if context.get("data_dir"):
        return Path(context["data_dir"]) / "app.sqlite3"
    return Path(os.environ.get("ROCKO_APP_DB_PATH") or APP_DIR / "data" / "app.sqlite3")


def invoke(tool: str, arguments: dict | None = None, context: dict | None = None, *,
           data_dir: object = None, default_actor: str | None = None) -> dict:
    context = context or {}
    arguments = {} if arguments is None else arguments
    try:
        spec = next((t for t in manifest()["tools"] if t["name"] == tool), None)
        if spec is None:
            raise AppError("apps.unknown_tool", f"Unknown tool: {str(tool)[:64]}")
        validate(spec["input_schema"], arguments)
        actor = clean(arguments.get("actor") or default_actor or context.get("actor")) or "agent"
        store = Store(_db_path(context, data_dir), context.get("workspace_dir"))
        store.init()
        result = {"ok": True, **tools.run(store, tool, arguments, actor[:40])}
    except AppError as exc:
        result = {"ok": False, "error": {"code": exc.code, "message": exc.message[:500].encode("utf-8", "replace").decode()}}
        if exc.current_revision is not None:
            result["current_revision"] = exc.current_revision
    except Exception as exc:  # never leak a traceback or local paths to the caller
        result = {"ok": False, "error": {"code": "apps.internal_error",
                                         "message": f"{type(exc).__name__} while running the tool"}}
    return fit(result)


def _emit(payload: dict) -> None:
    line = json.dumps(payload, ensure_ascii=False, separators=(",", ":")) + "\n"
    sys.stdout.buffer.write(line.encode("utf-8", "backslashreplace"))
    sys.stdout.buffer.flush()


def _failure(code: str, message: str) -> dict:
    return {"ok": False, "error": {"code": code, "message": message}}


def _handle_envelope(envelope: object, data_dir: str | None) -> None:
    if not isinstance(envelope, dict) or not isinstance(envelope.get("tool"), str):
        _emit(_failure("apps.invalid_request", "Envelope must be an object with a string 'tool'"))
        return
    context = dict(envelope["context"]) if isinstance(envelope.get("context"), dict) else {}
    for key in ("workspace_dir", "actor", "db_path"):
        if isinstance(envelope.get(key), str) and key not in context:
            context[key] = envelope[key]
    wrapped = envelope.get("protocol") == 1 and envelope.get("job_id")
    if wrapped:
        job = envelope["job_id"]
        if not isinstance(job, (str, int)) or len(json.dumps(str(job))) > 1024 or any(0xD800 <= ord(c) <= 0xDFFF for c in str(job)):
            _emit(_failure("apps.invalid_request", "Invalid job_id"))
            return
        response = {"protocol": 1, "job_id": str(job), "ok": True, "result": None}
    result = invoke(envelope["tool"], envelope.get("arguments"), context,
                    data_dir=envelope.get("data_dir") or data_dir)
    if wrapped:
        response["result"] = fit(result, MAX_HOST_RESULT_BYTES - _size(response))
        _emit(response)
    else:
        _emit(result)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Rocko Command Center tool runner")
    parser.add_argument("--list-tools", action="store_true")
    parser.add_argument("--data-dir")
    parser.add_argument("--tool")
    parser.add_argument("--arguments", default="{}")
    options = parser.parse_args(argv)

    if options.list_tools:
        _emit({"ok": True, "tools": [t["name"] for t in manifest()["tools"]]})
        return 0
    if options.tool:
        try:
            arguments = json.loads(options.arguments)
        except (ValueError, RecursionError):
            _emit(_failure("apps.invalid_arguments", "--arguments is not valid JSON"))
            return 1
        result = invoke(options.tool, arguments, data_dir=options.data_dir)
        _emit(result)
        return 0 if result["ok"] else 1

    raw = sys.stdin.buffer.read(MAX_STDIN_BYTES + 1)
    if len(raw) > MAX_STDIN_BYTES:
        _emit(_failure("apps.too_large", "Request exceeds 4 MiB"))
        return 1
    text = raw.decode("utf-8-sig", errors="replace").strip()
    if not text:
        _emit(_failure("apps.invalid_request", "No request on stdin"))
        return 1
    try:
        envelopes = [json.loads(text)]
    except (ValueError, RecursionError):
        envelopes = []
        for line in filter(str.strip, text.split("\n")):
            try:
                envelopes.append(json.loads(line))
            except (ValueError, RecursionError):
                envelopes.append(None)
    for envelope in envelopes:
        _handle_envelope(envelope, options.data_dir)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
