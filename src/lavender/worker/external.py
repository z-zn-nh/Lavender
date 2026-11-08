"""External CLI Worker adapter (TASK-07b): python -m lavender.worker.external <cli> <ticket.json>.

Wraps a coding CLI (Codex, Claude Code, pi, ...) in the Worker JSON-line protocol.
The prompt goes to the CLI on stdin; its stdout is relayed as throttled progress so
the core's heartbeat sees it alive. A final line `LAVENDER_REPORT {...}` from the CLI
is honoured; otherwise exit code 0 means delivered with the output tail as summary.

What the core cannot see inside an external CLI: its tool calls, token usage and side
effects. Wall-clock budget, heartbeat, verify and rollback still apply.
"""

from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path
import shutil
import signal
import sys
import time

from pydantic import ValidationError

from lavender.constants import HEARTBEAT_S
from lavender.models import (
    DeliveredReport, FailedReport, ProgressEvent, StuckReport, Ticket,
)

from .loop import emit_event
from lavender.tasks.runner import ScriptRunner
from lavender.tasks.processes import spawn_process

REPORT_PREFIX = "LAVENDER_REPORT "
# Defaults are guesses about each CLI's non-interactive mode (unverified); override with
# LAVENDER_EXTERNAL_CLIS='{"name": ["argv", ...]}'. The prompt is written to stdin.
DEFAULT_CLIS: dict[str, list[str]] = {
    "codex": ["codex", "exec", "--skip-git-repo-check", "-"],
    "claude": ["claude", "-p"],
    "pi": ["pi", "-p"],
}
SUMMARY_TAIL = 1500


def registry(env=None) -> dict[str, list[str]]:
    values = os.environ if env is None else env
    clis = dict(DEFAULT_CLIS)
    raw = values.get("LAVENDER_EXTERNAL_CLIS")
    if raw:
        data = json.loads(raw)
        if not isinstance(data, dict) or not all(
                isinstance(v, list) and v and all(isinstance(x, str) and x for x in v) for v in data.values()):
            raise ValueError("LAVENDER_EXTERNAL_CLIS must map names to non-empty argv lists")
        clis.update(data)
    return clis


def resolve(argv: list[str]) -> list[str]:
    path = shutil.which(argv[0])
    if path is None:
        raise FileNotFoundError(f"CLI not found on PATH: {argv[0]}")
    if os.name == "nt" and path.lower().endswith((".cmd", ".bat")):
        # cmd expands variables even inside quotes. Accept only literal batch arguments;
        # arbitrary argv must use the underlying executable (e.g. node + CLI .js).
        if any(any(ch in arg for ch in '&|<>^%!"\r\n') for arg in [path, *argv[1:]]):
            raise ValueError("Unsafe batch argument; configure the actual executable instead")
    return [path, *argv[1:]]


def build_prompt(ticket: Ticket) -> str:
    ctx = ticket.context
    lines = [
        "You are a Worker for Lavender. Work only inside the current directory; do not touch anything outside it.",
        "You cannot ask the user anything mid-run.",
        "", "## Goal", ticket.goal,
    ]
    if ticket.verify:
        lines += ["", "## Acceptance", "After you finish, the core runs these commands; they must pass. "
                  "Do not edit the tests they run:"] + [f"- {' '.join(cmd)}" for cmd in ticket.verify]
    for key, title in (("handoff_note", "Handoff note from the last run"), ("answer", "The user's answer"),
                       ("last_result_summary", "Last result")):
        if ctx.get(key):
            lines += ["", f"## {title}", str(ctx[key])]
    if ctx.get("feedback"):
        lines += ["", "## User feedback"] + [f"- {item}" for item in ctx["feedback"]]
    if ctx.get("epitaph"):
        lines += ["", "## Earlier failed runs (do not repeat; side effects already happened)",
                  json.dumps(ctx["epitaph"], ensure_ascii=False)]
    if ctx.get("step"):
        lines += ["", "## Step", json.dumps(ctx["step"], ensure_ascii=False)]
    lines += ["", "## Finishing",
              f"End with exactly one line: {REPORT_PREFIX}" + '{"status": "delivered", "summary": "...", "artifacts": ["path"]}',
              f'If you are blocked and need the user, end with {REPORT_PREFIX}' + '{"status": "stuck", "question": "..."}',
              f'If the goal cannot be done, end with {REPORT_PREFIX}' + '{"status": "failed", "reason": "..."}']
    return "\n".join(lines)


def parse_report(line: str):
    data = json.loads(line[len(REPORT_PREFIX):])
    status = data.get("status")
    if status == "delivered":
        return DeliveredReport(summary=str(data.get("summary") or "done"),
                               artifacts=[str(a) for a in data.get("artifacts") or []])
    if status == "stuck":
        return StuckReport(question=str(data.get("question") or "The Worker is blocked."))
    return FailedReport(reason=str(data.get("reason") or "the CLI reported failure"))


async def run_cli(argv: list[str], prompt: str, write, *, progress_s: float) -> object:
    options = dict(stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
                   stderr=asyncio.subprocess.STDOUT, cwd=Path.cwd())
    if os.name == "nt" and argv[0].lower().endswith((".cmd", ".bat")):
        # Use Python's shell command-line handling, avoiding list2cmdline's C argv
        # quoting rules. resolve() has rejected expansion and shell syntax.
        argv = resolve(argv)
        command = ' '.join('"' + arg + '"' for arg in argv)
        process = await spawn_process(command, shell=True, **options)
    else:
        process = await spawn_process(
            *argv, **options, **({} if os.name == "nt" else {"start_new_session": True}))
    tail: list[str] = []
    report = None
    last = 0.0

    async def beat():
        while True:
            await asyncio.sleep(progress_s)
            write(ProgressEvent(message="external CLI still running"))

    beater = asyncio.create_task(beat())
    try:
        process.stdin.write(prompt.encode("utf-8"))
        await process.stdin.drain()
        process.stdin.close()
        while True:
            raw = await process.stdout.readline()
            if not raw:
                break
            line = raw.decode("utf-8", "replace").rstrip("\r\n")
            report = None  # Only the final output line may be a report.
            if line.startswith(REPORT_PREFIX):
                try:
                    report = parse_report(line)
                except (json.JSONDecodeError, ValidationError, AttributeError):
                    report = FailedReport(reason=f"unreadable report line: {line[:300]}")
                continue
            if line.strip():
                tail.append(line)
                del tail[:-200]
                now = time.monotonic()
                if now - last >= 1.0:
                    write(ProgressEvent(message=line[:300]))
                    last = now
        code = await process.wait()
    except BaseException:
        # Reap the CLI tree before failure reaches the core and triggers rollback.
        await ScriptRunner._kill_tree(None, process, graceful=False)
        # Drain inherited pipes after the entire CLI tree has stopped.
        await process.wait()
        if process.stdout is not None:
            await process.stdout.read()
        raise
    finally:
        beater.cancel()
        await asyncio.gather(beater, return_exceptions=True)
    await ScriptRunner._kill_tree(None, process, graceful=False)
    output = "\n".join(tail)[-SUMMARY_TAIL:]
    if report is not None:
        return report
    if code == 0:
        return DeliveredReport(summary=output or "the CLI finished without output")
    return FailedReport(reason=f"CLI exited with {code}: {output[-800:]}")


async def external_main(args: list[str], *, write=emit_event, env=None):
    if len(args) != 2:
        report = FailedReport(reason="usage: python -m lavender.worker.external <cli> <ticket.json>")
        write(report)
        return report
    name, ticket_path = args
    try:
        ticket = Ticket.model_validate_json(Path(ticket_path).read_text(encoding="utf-8"))
        clis = registry(env)
        if name not in clis:
            raise ValueError(f"unknown external CLI {name!r}; known: {sorted(clis)}")
        argv = resolve(clis[name])
    except Exception as exc:
        report = FailedReport(reason=str(exc))
        write(report)
        return report
    write(ProgressEvent(message=f"starting {name}"))
    loop = asyncio.get_running_loop()
    if os.name != "nt":
        # Core termination cancels run_cli, which hard-kills its separate session
        # before the adapter exits and the core rolls back the working directory.
        loop.add_signal_handler(signal.SIGTERM, asyncio.current_task().cancel)
    try:
        report = await run_cli(argv, build_prompt(ticket), write, progress_s=max(1.0, HEARTBEAT_S / 3))
    except Exception as exc:
        report = FailedReport(reason=f"CLI could not run: {exc}")
    finally:
        if os.name != "nt":
            loop.remove_signal_handler(signal.SIGTERM)
    write(report)
    return report


def main() -> None:
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:
        pass
    report = asyncio.run(external_main(sys.argv[1:]))
    if isinstance(report, FailedReport):
        raise SystemExit(1)


if __name__ == "__main__":
    main()
