"""The crew is a loop. Models only fill slots.

plan (cheap) -> do (strong) -> check (cheap)
  pass: human approves, or sends it back to plan
  fail: diagnose (strong) -> human
        a  approve anyway
        e  redo the failed task with the fix request, skip plan
        p  replan from the original ask plus the fix request
        q  abort
Same failure twice: only a or q. Caps: cycles, dollars, task count.
"""

import json
import re
import sys
from dataclasses import asdict, dataclass
from datetime import datetime
from pathlib import Path

from models import Budget, Ledger, afford, bind_session
from schemas import (
    DebugReport,
    Plan,
    Result,
    SchemaError,
    Task,
    decision,
    parse_checks,
    parse_debug,
    parse_plan,
)

# shortcut: caps are constants, read flags when a run needs its own budget
MAX_CYCLES = 3
MAX_USD = 1.0
MAX_TASKS = 8
MAX_FILE_CHARS = 20_000

PROMPTS = Path(__file__).parent / "prompts"


class Stop(Exception):
    def __init__(self, reason: str, detail: str = ""):
        super().__init__(reason)
        self.reason = reason
        self.detail = detail


@dataclass(frozen=True)
class Limits:
    max_cycles: int = MAX_CYCLES
    max_usd: float = MAX_USD
    max_tasks: int = MAX_TASKS


@dataclass(frozen=True)
class Outcome:
    status: str
    reason: str
    run_dir: Path
    spent: float


def run(
    ask: str,
    *,
    call,
    ask_human,
    runs: Path,
    run_id: str,
    workspace: Path,
    limits: Limits | None = None,
) -> Outcome:
    limits = limits or Limits()
    bind_session(run_id)
    ledger = Ledger(limits.max_usd)
    run_dir = runs / run_id
    run_dir.mkdir(parents=True, exist_ok=True)
    save(run_dir / "request.txt", ask.strip() + "\n")

    status, reason = "stopped", "did not start"
    try:
        status, reason = _loop(ask.strip(), call, ask_human, run_dir, workspace, limits, ledger)
    except (Stop, Budget) as exc:
        status, reason = "stopped", exc.reason
        save(run_dir / "stop.json", {"reason": exc.reason, "detail": getattr(exc, "detail", "")})
    finally:
        save(run_dir / "spend.json", {"spent": round(ledger.spent, 6), "entries": ledger.entries})
    return Outcome(status, reason, run_dir, ledger.spent)


def _loop(ask, call, ask_human, run_dir, workspace, limits, ledger) -> tuple[str, str]:
    if not ask:
        raise Stop("empty ask")

    notes = ""
    plan: Plan | None = None
    results: dict[str, Result] = {}
    # fix_request per failed task id. None means the next pass starts at plan.
    retry: dict[str, str] | None = None
    seen: dict[str, int] = {}
    cycle = 0

    while True:
        cycle += 1
        if cycle > limits.max_cycles:
            raise Stop("cycle cap")

        folder = run_dir / f"cycle-{cycle}"
        folder.mkdir(parents=True)

        if retry is None:
            plan = make_plan(ask, notes, call, ledger, limits)
            save(folder / "plan.json", asdict(plan))
            results = {}
        else:
            save(folder / "plan.json", {"retried": sorted(retry), "skipped_planner": True})

        if plan is None:
            raise Stop("retry without a plan")
        for task in plan.tasks:
            if retry is not None and task.id not in retry:
                continue
            prompt = task.prompt if retry is None else retry[task.id]
            previous = results[task.id].output if task.id in results else ""
            output = do_task(task, prompt, previous, workspace, call, ledger)
            results[task.id] = Result(task.id, output)
            save(folder / f"{task.id}.txt", output)
        retry = None

        bad: dict[str, list[str]] = {}
        for task in plan.tasks:
            failed = check_work(task, results[task.id].output, call, ledger)
            save(folder / f"{task.id}.verify.json", {"failed": failed})
            if failed:
                bad[task.id] = failed

        if not bad:
            choice = gate(folder, _pass_packet(ask, cycle, limits, ledger, plan, results), "apq", ask_human)
            if choice == "a":
                return "approved", "human approved"
            if choice == "q":
                return "aborted", "human aborted"
            notes = "Human rejected a passing run. Replan.\n" + _clip_results(results)
            continue

        fingerprint = "\n".join(sorted(line for lines in bad.values() for line in lines))
        seen[fingerprint] = seen.get(fingerprint, 0) + 1
        reports = []
        for task in plan.tasks:
            if task.id not in bad:
                continue
            report = diagnose(task, results[task.id].output, bad[task.id], call, ledger)
            reports.append(report)
            save(folder / f"{task.id}.debug.json", asdict(report))

        stuck = seen[fingerprint] >= 2
        allowed = "aq" if stuck else "aepq"
        choice = gate(
            folder,
            _fail_packet(ask, cycle, limits, ledger, plan, results, bad, reports, stuck),
            allowed,
            ask_human,
        )
        if choice == "a":
            return "approved", "human approved a failure"
        if choice == "q":
            return "aborted", "human aborted"
        if choice == "e":
            retry = {report.task_id: report.fix_request for report in reports}
            continue
        notes = "\n".join(report.fix_request for report in reports)


def make_plan(ask: str, notes: str, call, ledger: Ledger, limits: Limits) -> Plan:
    prompt = fill(
        "planner",
        ask=ask,
        notes=notes or "(none)",
        max_tasks=str(limits.max_tasks),
    )
    rejected = ""
    last_raw = ""
    for _ in range(2):
        body = prompt if not rejected else prompt + "\n\nRejected: " + rejected + "\nReturn JSON only."
        last_raw = _paid(call, "planner", body, ledger, None)
        try:
            plan = parse_plan(last_raw)
        except SchemaError as exc:
            rejected = str(exc)
            continue
        if len(plan.tasks) > limits.max_tasks:
            rejected = f"{len(plan.tasks)} tasks is over the cap of {limits.max_tasks}"
            continue
        return plan
    raise Stop(rejected or "bad plan", last_raw)


def do_task(task: Task, prompt: str, previous: str, workspace: Path, call, ledger: Ledger) -> str:
    # shortcut: ask text is pasted raw, guard injection when a task can carry untrusted text
    # shortcut: work is stored as text, apply a patch only when a task must change files
    files = read_files(workspace, task.files)
    body = fill("executor", prompt=prompt, files=files)
    if previous:
        body += "\n\nPrevious work, which failed:\n" + previous
    return _paid(call, "executor", body, ledger, task.tier)


def check_work(task: Task, output: str, call, ledger: Ledger) -> list[str]:
    """Failed check names. Empty means pass.

    shortcut: a check passes only if its quote appears in the work.
    Run a command when a check is a command.
    """
    if not output.strip():
        return list(task.acceptance)
    body = fill("verifier", output=output, checks="\n".join(f"- {line}" for line in task.acceptance))
    try:
        checks = take_json(call, "verifier", body, ledger, None, parse_checks)
    except SchemaError as exc:
        return list(task.acceptance) + [f"verifier returned junk: {exc}"]

    by_name = {}
    for check in checks:
        by_name.setdefault(check.name, check)
    failed = []
    for line in task.acceptance:
        check = by_name.get(line)
        # A fail is a fail. A pass counts only with a quote that is actually in the work.
        if check is None or not check.ok or not check.quote or check.quote not in output:
            failed.append(line)
    return failed


def diagnose(task: Task, output: str, failed: list[str], call, ledger: Ledger) -> DebugReport:
    body = fill(
        "debugger",
        prompt=task.prompt,
        output=output or "(empty)",
        failed="\n".join(f"- {line}" for line in failed),
    )
    try:
        report = take_json(call, "debugger", body, ledger, None, lambda raw: parse_debug(raw, task.id))
    except SchemaError as exc:
        return DebugReport(task.id, f"debugger returned junk: {exc}", task.prompt, [])
    return report


def take_json(call, stage: str, prompt: str, ledger: Ledger, suggested, parse):
    rejected = ""
    for _ in range(2):
        body = prompt if not rejected else prompt + "\n\nRejected: " + rejected + "\nReturn JSON only."
        raw = _paid(call, stage, body, ledger, suggested)
        try:
            return parse(raw)
        except SchemaError as exc:
            rejected = str(exc)
    raise SchemaError(rejected)


def _paid(call, stage: str, prompt: str, ledger: Ledger, suggested: str | None) -> str:
    tier = afford(stage, suggested, prompt, ledger)
    return call(tier, prompt, ledger=ledger)


def gate(folder: Path, packet: str, allowed: str, ask_human) -> str:
    raw = ask_human(packet, allowed)
    try:
        choice = decision(raw).choice
    except SchemaError as exc:
        raise Stop(str(exc)) from exc
    if choice not in set(allowed):
        raise Stop(f"choice {choice!r} is not in {allowed}")
    save(folder / "decision.json", {"choice": choice, "allowed": allowed})
    return choice


def read_files(root: Path, names: list[str]) -> str:
    root = root.resolve()
    if not names:
        return "(none)"
    chunks = []
    for name in names:
        if _secret(name):
            chunks.append(f"## {name}\nrefused: secret file")
            continue
        path = (root / name).resolve()
        if path != root and root not in path.parents:
            chunks.append(f"## {name}\nrefused: outside the workspace")
            continue
        if not path.is_file():
            chunks.append(f"## {name}\nmissing")
            continue
        try:
            text = path.read_text()
        except UnicodeDecodeError:
            chunks.append(f"## {name}\nbinary, not included")
            continue
        if len(text) > MAX_FILE_CHARS:
            text = text[:MAX_FILE_CHARS] + "\n...truncated"
        chunks.append(f"## {name}\n{text}")
    return "\n".join(chunks)


def _secret(name: str) -> bool:
    path = Path(name)
    if any(part in {".ssh", ".aws"} for part in path.parts):
        return True
    base = path.name
    return base == ".env" or base.startswith(".env.") or base.endswith(".env")


def fill(name: str, **values: str) -> str:
    text = (PROMPTS / f"{name}.txt").read_text()

    def repl(match: re.Match) -> str:
        return values.get(match.group(1), match.group(0))

    return re.sub(r"\$([A-Za-z_]+)", repl, text)


def _pass_packet(ask, cycle, limits, ledger, plan, results) -> str:
    return "\n".join(
        [
            _header(ask, cycle, limits, ledger, plan),
            "",
            "checks passed",
            _clip_results(results),
            "",
            "a approve   p replan   q abort",
        ]
    )


def _fail_packet(ask, cycle, limits, ledger, plan, results, bad, reports, stuck) -> str:
    lines = [
        _header(ask, cycle, limits, ledger, plan),
        "",
        "failed:",
    ]
    for task_id, failed in bad.items():
        for line in failed:
            lines.append(f"  {task_id}: {line}")
    lines.append("")
    lines.append(_clip_results(results))
    for report in reports:
        lines.append("")
        lines.append(f"debug {report.task_id}: {report.cause}")
        lines.append(f"fix: {report.fix_request}")
        if report.security:
            lines.append("security: " + "; ".join(report.security))
        else:
            lines.append("security: (none)")
    lines.append("")
    if stuck:
        # shortcut: security lines are shown, not enforced. Drop a key when you have a rule.
        lines.append("same failure as an earlier pass. e and p are closed.")
        lines.append("a approve anyway   q abort")
    else:
        lines.append("a approve anyway   e retry executor   p replan   q abort")
    return "\n".join(lines)


def _header(ask, cycle, limits, ledger, plan) -> str:
    files = sorted({name for task in plan.tasks for name in task.files}) or ["(none)"]
    return "\n".join(
        [
            f"ask: {ask}",
            f"cycle: {cycle}/{limits.max_cycles}",
            f"spent: ${ledger.spent:.4f} / ${limits.max_usd:.2f}",
            "files the plan named: " + ", ".join(files),
        ]
    )


def _clip_results(results: dict[str, Result]) -> str:
    lines = []
    for task_id, result in results.items():
        clip = result.output.strip().replace("\n", " ")
        if len(clip) > 400:
            clip = clip[:400] + "..."
        lines.append(f"{task_id}: {clip or '(empty)'}")
    return "\n".join(lines)


def save(path: Path, data) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    if not isinstance(data, str):
        data = json.dumps(data, indent=2) + "\n"
    path.write_text(data)


def ask_on_stdin(packet: str, allowed: str) -> str:
    print(packet)
    keys = "/".join(allowed)
    while True:
        choice = input(f"[{keys}] ").strip().lower()
        if choice in set(allowed):
            return choice
        print(f"use {keys}")


def main(argv: list[str] | None = None) -> None:
    from models import call as model_call

    argv = list(sys.argv[1:] if argv is None else argv)
    ask = " ".join(argv).strip()
    if not ask:
        ask = input("ask: ").strip()
    if not ask:
        raise SystemExit("need an ask")
    outcome = run(
        ask,
        call=model_call,
        ask_human=ask_on_stdin,
        runs=Path("runs"),
        run_id=datetime.now().strftime("%Y%m%d-%H%M%S"),
        workspace=Path.cwd(),
        limits=Limits(),
    )
    print(f"{outcome.status}: {outcome.reason}")
    print(outcome.run_dir)


if __name__ == "__main__":
    main()
