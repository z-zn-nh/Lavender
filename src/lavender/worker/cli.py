"""Entry point: python -m lavender.worker <ticket.json>."""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Mapping
import json
import os
from pathlib import Path
import sys

from lavender.model import ChatResponse, FakeModelClient, ModelClient
from lavender.model.openai_compat import ModelConfigError, OpenAICompatClient
from lavender.models import FailedReport, Ticket, WorkerEvent

from .loop import CoreWorkerModel, Worker, emit_event


def load_model(value: str | None, *, env: Mapping[str, str] | None = None) -> ModelClient:
    if value is None or not value.startswith("fake:"):
        if value is not None and not value.strip():
            raise ModelConfigError("LAVENDER_WORKER_MODEL must be inherit, a model name, or fake:<path.json>")
        return OpenAICompatClient.from_env(
            env, model=None if value in {None, "inherit"} else value, required=True)
    path = Path(value[len("fake:"):])
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        raise ModelConfigError("fake model script could not be loaded; check its path and JSON format") from None
    if not isinstance(data, list):
        raise ModelConfigError("fake model script must be a JSON list of ChatResponse objects")
    try:
        script = [ChatResponse.model_validate(item) for item in data]
    except ValueError:
        raise ModelConfigError("invalid ChatResponse in fake model script") from None
    return FakeModelClient(script)


async def worker_main(argv: list[str], *,
                      output: Callable[[WorkerEvent], None] | None = None,
                      env: Mapping[str, str] | None = None) -> WorkerEvent:
    write = output if output is not None else emit_event
    run_id = None
    if len(argv) == 3 and argv[0] == "--core-model":
        run_id, argv = argv[1], argv[2:]
    if len(argv) != 1:
        report = FailedReport(reason="usage: python -m lavender.worker <ticket.json>")
        write(report)
        return report

    ticket_path = Path(argv[0])
    try:
        ticket = Ticket.model_validate_json(ticket_path.read_text(encoding="utf-8"))
    except Exception as exc:
        report = FailedReport(reason=f"cannot read ticket: {exc}")
        write(report)
        return report

    values = os.environ if env is None else env
    try:
        model = (CoreWorkerModel(run_id) if run_id is not None
                 else load_model(values.get("LAVENDER_WORKER_MODEL"), env=values))
    except ModelConfigError as exc:
        report = FailedReport(reason=f"model configuration error: {exc}", retryable=False)
        write(report)
        return report

    return await Worker(ticket, Path.cwd(), model, write).run()


def main() -> None:
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:
        pass
    report = asyncio.run(worker_main(sys.argv[1:]))
    if isinstance(report, FailedReport):
        raise SystemExit(1)
