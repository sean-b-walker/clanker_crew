"""Shapes that move between stages. Models never see each other's transcripts."""

import json
from dataclasses import dataclass

# shortcut: one worker role, add one when a second prompt file exists
ROLES = {"implement"}
TIERS = {"cheap", "strong"}
CHOICES = {
    "a": "approve",
    "e": "retry executor",
    "p": "replan",
    "q": "abort",
}


class SchemaError(ValueError):
    pass


@dataclass(frozen=True)
class Task:
    id: str
    role: str
    tier: str
    prompt: str
    acceptance: list[str]
    files: list[str]


@dataclass(frozen=True)
class Plan:
    tasks: list[Task]


@dataclass(frozen=True)
class Result:
    task_id: str
    output: str


@dataclass(frozen=True)
class Check:
    name: str
    ok: bool
    quote: str


@dataclass(frozen=True)
class Verdict:
    passed: bool
    failed: list[str]


@dataclass(frozen=True)
class DebugReport:
    task_id: str
    cause: str
    fix_request: str
    security: list[str]


@dataclass(frozen=True)
class Decision:
    choice: str


def verdict(failed: list[str]) -> Verdict:
    return Verdict(passed=not failed, failed=list(failed))


def decision(choice: str) -> Decision:
    if choice not in CHOICES:
        raise SchemaError(f"choice must be one of {sorted(CHOICES)}")
    return Decision(choice=choice)


def parse_plan(raw: str) -> Plan:
    data = _load_object(raw)
    if not isinstance(data.get("tasks"), list):
        raise SchemaError("plan must be an object with a tasks list")
    if not data["tasks"]:
        raise SchemaError("plan has no tasks")
    tasks = [_task(item) for item in data["tasks"]]
    ids = [task.id for task in tasks]
    if len(ids) != len(set(ids)):
        raise SchemaError("task ids must be unique")
    return Plan(tasks=tasks)


def parse_checks(raw: str) -> list[Check]:
    data = _load_object(raw)
    items = data.get("checks")
    if not isinstance(items, list) or not items:
        raise SchemaError("checks must be a non-empty list")
    parsed = []
    for item in items:
        if not isinstance(item, dict):
            raise SchemaError("check must be an object")
        ok = item.get("ok")
        if not isinstance(ok, bool):
            raise SchemaError("check.ok must be a boolean")
        quote = item.get("quote", "")
        if not isinstance(quote, str):
            raise SchemaError("check.quote must be a string")
        parsed.append(Check(name=_text(item, "name", "check"), ok=ok, quote=quote.strip()))
    return parsed


def parse_debug(raw: str, task_id: str) -> DebugReport:
    data = _load_object(raw)
    security = data.get("security", [])
    if not isinstance(security, list) or not all(isinstance(item, str) for item in security):
        raise SchemaError("security must be a list of strings")
    return DebugReport(
        task_id=task_id,
        cause=_text(data, "cause", "debug"),
        fix_request=_text(data, "fix_request", "debug"),
        security=[item.strip() for item in security if item.strip()],
    )


def _task(item: object) -> Task:
    if not isinstance(item, dict):
        raise SchemaError("task must be an object")
    task = Task(
        id=_text(item, "id"),
        role=_text(item, "role"),
        tier=_text(item, "tier"),
        prompt=_text(item, "prompt"),
        acceptance=_texts(item, "acceptance"),
        files=_texts(item, "files", allow_empty=True),
    )
    if task.role not in ROLES:
        raise SchemaError(f"unknown role {task.role!r}")
    if task.tier not in TIERS:
        raise SchemaError(f"unknown tier {task.tier!r}")
    return task


def _load_object(raw: str) -> dict:
    text = _strip_fence(raw)
    try:
        data = json.loads(text)
    except json.JSONDecodeError as exc:
        raise SchemaError(f"not json: {exc}") from exc
    if not isinstance(data, dict):
        raise SchemaError("must be a json object")
    return data


def _text(item: dict, key: str, what: str = "task") -> str:
    value = item.get(key)
    if not isinstance(value, str) or not value.strip():
        raise SchemaError(f"{what}.{key} must be a non-empty string")
    return value.strip()


def _texts(item: dict, key: str, allow_empty: bool = False) -> list[str]:
    value = item.get(key)
    if not isinstance(value, list) or not all(isinstance(x, str) and x.strip() for x in value):
        raise SchemaError(f"task.{key} must be a list of strings")
    if not value and not allow_empty:
        raise SchemaError(f"task.{key} must not be empty")
    return [x.strip() for x in value]


def _strip_fence(raw: str) -> str:
    # Cheap models wrap JSON in markdown fences. The runner should not care.
    text = raw.strip()
    if not text.startswith("```"):
        return text
    lines = text.splitlines()[1:]
    if lines and lines[-1].strip() == "```":
        lines = lines[:-1]
    return "\n".join(lines).strip()
