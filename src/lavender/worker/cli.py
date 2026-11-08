"""Entry point: python -m lavender.worker <ticket.json>."""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Mapping
import json
import os
from pathlib import Path
import sys

from lavender.model import ChatResponse, FakeModelClient, ModelClient
from lavender.models import FailedReport, Ticket, WorkerEvent

from .loop import Worker, emit_event


def load_model(value: str | None) -> ModelClient:
    if not value or not value.startswith("fake:"):
        raise ValueError(f"真实客户端未接入: LAVENDER_WORKER_MODEL={value!r}")
    path = Path(value[len("fake:"):])
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except Exception as exc:
        raise ValueError(f"fake model script could not be loaded: {exc}") from exc
    if not isinstance(data, list):
        raise ValueError("fake model script must be a JSON list of ChatResponse objects")
    try:
        script = [ChatResponse.model_validate(item) for item in data]
    except Exception as exc:
        raise ValueError(f"invalid ChatResponse in fake model script: {exc}") from exc
    return FakeModelClient(script)


async def worker_main(argv: list[str], *,
                      output: Callable[[WorkerEvent], None] | None = None,
                      env: Mapping[str, str] | None = None) -> WorkerEvent:
    write = output if output is not None else emit_event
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
        model = load_model(values.get("LAVENDER_WORKER_MODEL"))
    except Exception as exc:
        report = FailedReport(reason=str(exc))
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
