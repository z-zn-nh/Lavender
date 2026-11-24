"""Multi-step Tasks (TASK-07a): run a step table as child Worker Tasks.

Each step is a one-shot single-step child Task with its own working directory,
seeded from the parent's directory when the step starts. When a child delivers,
the core merges only the files it changed that match the step's write_globs back
into the parent directory; write_globs never overlap, so merges never conflict.
Workers cooperate only through these merged artifacts.
"""

from __future__ import annotations

import asyncio
from datetime import timedelta
import hashlib
import json
import os
import stat
from pathlib import Path
import shutil

from pydantic import ValidationError

from lavender.constants import HEARTBEAT_S, RESULT_SUMMARY_LIMIT
from lavender.artifacts import internal_path, public_artifacts
from lavender.db import Repository
from lavender.models import Brief, DeliveredReport, Result, Run, Task
from lavender.models.common import utcnow
from lavender.models.multistep import MultiStepBrief, Step, matches

from .runner import LEASE_GRACE_S
from .snapshots import IGNORE, rmtree_writable, safe_task_path, walk_plain_files
from .workspace_delivery import run_paths

POLL_S = 0.2
_STEP_IGNORE_ROOTS = frozenset({"drafts", "shared", ".lavender", "snapshots"})


def _hash(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1 << 16), b""):
            digest.update(block)
    return digest.hexdigest()


def _safe_path(root: Path, path: Path, *, allow_missing: bool = True) -> Path:
    return safe_task_path(root, path, allow_missing=allow_missing)


def _files(root: Path) -> dict[str, Path]:
    return walk_plain_files(root, ignore=_STEP_IGNORE_ROOTS)


def _copy_ignore(root: Path):
    def ignored(directory, names):
        prefix = Path(directory).relative_to(root)
        at_root = prefix == Path()
        return {
            name for name in names
            if internal_path(name) or (at_root and name.casefold() in _STEP_IGNORE_ROOTS)
        }
    return ignored


class MultiStepRunner:
    def __init__(self, repo: Repository, workspace: str | Path, worker_runner, *, poll_s: float = POLL_S,
                 now=utcnow) -> None:
        self.repo = repo
        self.workspace = Path(workspace).resolve()
        self.worker_runner = worker_runner
        self.poll_s = poll_s
        self._now = now

    def task_dir(self, task_id: str) -> Path:
        return self.workspace / "tasks" / task_id

    def _manifest_path(self, child_id: str) -> Path:
        return self.workspace / ".lavender" / "steps" / child_id / "manifest.json"

    # Entry ------------------------------------------------------------------

    async def run(self, run: Run) -> Run:
        task = self.repo.get(Task, run.task_id)
        current = self.repo.current_brief(task.id)
        if current is not None and current.id != run.brief_id:
            run = self.repo.update_run(run.id, brief_id=current.id)
        brief = self.repo.get(Brief, run.brief_id)
        lease_s = HEARTBEAT_S * 2 + LEASE_GRACE_S
        self.repo.start_run(run.id, self._now() + timedelta(seconds=lease_s))
        self.repo.update_task(task.id, status="running")
        try:
            table = MultiStepBrief.model_validate(brief.context)
        except ValidationError as exc:
            return self._fail(run, task, f"invalid step table: {exc.errors()[0]['msg']}", retryable=False)
        self.task_dir(task.id).mkdir(parents=True, exist_ok=True)
        merged = {event.payload.get("step_id") for event in self.repo.events(conversation_id=task.conversation_id)
                  if event.kind == "step.merged" and event.trust == "core" and event.payload.get("parent_task_id") == task.id}
        self._resume_failed_children(task)
        last_renew = asyncio.get_running_loop().time()
        while True:
            children = {child.step_id: child for child in self.repo.list(Task, parent_task_id=task.id)}
            for step_id in table.order():
                step = table.step(step_id)
                child = children.get(step_id)
                if child is None or self.repo.current_brief(child.id) is None or not self.repo.list(Run, task_id=child.id):
                    if set(step.depends_on) <= merged:
                        children[step_id] = self._start_step(task, brief, table, step)
                    continue
                if child.status == "cancelled":
                    return self._fail(run, task, f"step {step_id} was cancelled", retryable=True)
                if child.status == "completed" and step_id not in merged:
                    self._merge(task, child, step)
                    merged.add(step_id)
            if merged >= {step.id for step in table.steps}:
                return self._deliver(run, task, table)
            now = asyncio.get_running_loop().time()
            if now - last_renew > lease_s / 2:
                self.worker_runner._renew(run.id, lease_s)
                last_renew = now
            await asyncio.sleep(self.poll_s)

    # Steps --------------------------------------------------------------------

    def _resume_failed_children(self, parent: Task) -> None:
        """On a new parent Run, give paused children (failed after retries) a fresh Run."""
        for child in self.repo.list(Task, parent_task_id=parent.id):
            runs = self.repo.list(Run, task_id=child.id)
            if (child.status in {"waiting_user", "cancelled"} and runs
                    and (runs[-1].status in {"failed", "cancelled"}
                         or (child.status == "cancelled" and runs[-1].status == "stuck"))):
                brief = self.repo.current_brief(child.id)
                if brief is None:
                    continue
                self.repo.add(Run(task_id=child.id, brief_id=brief.id, status="pending"))
                self.repo.update_task(child.id, status="open")

    def _inputs(self, parent: Task, table: MultiStepBrief, step: Step) -> dict:
        inputs = {}
        for dep in step.depends_on:
            child = next(iter(self.repo.list(Task, parent_task_id=parent.id, step_id=dep)), None)
            results = self.repo.list(Result, task_id=child.id) if child else []
            if results:
                inputs[dep] = {"summary": results[-1].summary,
                               "artifacts": public_artifacts(results[-1].artifacts)}
        return inputs

    def _start_step(self, parent: Task, brief: Brief, table: MultiStepBrief, step: Step) -> Task:
        inputs = self._inputs(parent, table, step)
        goal = (f"{step.goal}\n\nThis is step '{step.id}' ({step.role}) of a larger Task: {parent.goal}\n"
                f"Only files matching {step.write_globs} are kept; other changes are discarded.")
        if inputs:
            goal += "\nEarlier steps delivered:\n" + "\n".join(
                f"- {dep}: {item['summary'][:1500]} (artifacts: {', '.join(item['artifacts']) or 'none'})"
                for dep, item in inputs.items())
        child = next(iter(self.repo.list(Task, parent_task_id=parent.id, step_id=step.id)), None)
        child = child or Task(conversation_id=parent.conversation_id, goal=step.goal, kind="single_step",
                              one_shot=True, parent_task_id=parent.id, step_id=step.id)
        parent_dir = self.task_dir(parent.id)
        child_dir = self.task_dir(child.id)
        _safe_path(child_dir, child_dir)
        _files(parent_dir)
        if child_dir.exists():
            rmtree_writable(child_dir)
        shutil.copytree(parent_dir, child_dir, ignore=_copy_ignore(parent_dir), symlinks=True)
        manifest = {rel: _hash(path) for rel, path in _files(child_dir).items()}
        path = self._manifest_path(child.id)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(manifest), encoding="utf-8")
        context = {"step": {"id": step.id, "role": step.role, "parent_task_id": parent.id,
                            "write_globs": step.write_globs, "inputs": inputs}}
        if table.extra.get("worker_kind") == "pi_rpc":
            context["worker"] = {"kind": "pi_rpc"}
        delivery = [path for path in run_paths(self.repo, parent, brief) if matches(path, step.write_globs)]
        if delivery:
            context["workspace_delivery_artifacts"] = delivery
        child_brief = Brief(
            task_id=child.id, version=1, goal=goal, verify=step.verify,
            permissions=brief.permissions, budget=step.budget or brief.budget, context=context,
        )
        # Publish the child and its executable state atomically, after disk preparation.
        existing_brief = self.repo.current_brief(child.id)
        child_brief = existing_brief or child_brief
        with self.repo.connection:
            if not self.repo.list(Task, id=child.id):
                self.repo._insert(child)
                self.repo._event(parent.conversation_id, "tasks.created", child.model_dump(mode="json"))
            if existing_brief is None:
                self.repo._insert(child_brief)
                self.repo._event(parent.conversation_id, "briefs.created", child_brief.model_dump(mode="json"))
            child_run = Run(task_id=child.id, brief_id=child_brief.id, status="pending")
            self.repo._insert(child_run)
            self.repo._event(parent.conversation_id, "runs.created", child_run.model_dump(mode="json"))
        self.repo._notify()
        self.repo.append_event(parent.conversation_id, "step.started",
                               {"parent_task_id": parent.id, "step_id": step.id, "task_id": child.id})
        return child

    def _merge(self, parent: Task, child: Task, step: Step) -> None:
        child_dir, parent_dir = self.task_dir(child.id), self.task_dir(parent.id)
        runs = [item for item in self.repo.list(Run, task_id=child.id) if item.status == "delivered"]
        source_dir = child_dir
        if runs and hasattr(self.worker_runner, "draft_dir"):
            candidate = self.worker_runner.draft_dir(child, runs[-1])
            if candidate.is_dir():
                source_dir = candidate
        manifest = {rel: value for rel, value in json.loads(
            self._manifest_path(child.id).read_text(encoding="utf-8")).items() if not internal_path(rel)}
        current = _files(source_dir)
        _files(parent_dir)
        merged, ignored, deleted = [], [], []
        for rel, path in sorted(current.items()):
            if manifest.get(rel) == _hash(path):
                continue
            if matches(rel, step.write_globs):
                _safe_path(source_dir, path, allow_missing=False)
                target = _safe_path(parent_dir, parent_dir / rel, allow_missing=True)
                target.parent.mkdir(parents=True, exist_ok=True)
                _safe_path(parent_dir, target, allow_missing=True)
                shutil.copy2(path, target, follow_symlinks=False)
                merged.append(rel)
            else:
                ignored.append(rel)
        for rel in sorted(set(manifest) - set(current)):
            if matches(rel, step.write_globs):
                _safe_path(source_dir, source_dir / rel, allow_missing=True)
                _safe_path(parent_dir, parent_dir / rel, allow_missing=True).unlink(missing_ok=True)
                deleted.append(rel)
            else:
                ignored.append(rel)
        self.repo.append_event(parent.conversation_id, "step.merged", {
            "parent_task_id": parent.id, "step_id": step.id, "task_id": child.id,
            "merged": merged, "deleted": deleted, "out_of_scope": ignored,
        }, "core")

    # Outcomes ------------------------------------------------------------------

    def _deliver(self, run: Run, task: Task, table: MultiStepBrief) -> Run:
        parts, artifacts, merged = [], [], set()
        for step_id in table.order():
            child = next(iter(self.repo.list(Task, parent_task_id=task.id, step_id=step_id)))
            results = self.repo.list(Result, task_id=child.id)
            if results:
                parts.append(f"[{step_id}] {results[-1].summary}")
                artifacts.extend(item for item in public_artifacts(results[-1].artifacts) if item not in artifacts)
        budget = max(200, RESULT_SUMMARY_LIMIT // max(1, len(parts)))
        summary = "\n".join(part[:budget] for part in parts)[:RESULT_SUMMARY_LIMIT]
        for event in self.repo.events(conversation_id=task.conversation_id):
            if event.kind == "step.merged" and event.trust == "core" and event.payload.get("parent_task_id") == task.id:
                merged.difference_update(event.payload.get("deleted", ()))
                merged.update(event.payload.get("merged", ()))
        return self.worker_runner._deliver(run, task, DeliveredReport(summary=summary, artifacts=artifacts),
                                           merged_artifacts=merged)

    def _fail(self, run: Run, task: Task, reason: str, *, retryable: bool) -> Run:
        try:
            failed = self.repo.finish_run(run.id, "failed")
        except ValueError:
            failed = self.repo.get(Run, run.id)
        self.repo.append_event(task.conversation_id, "run.failed", {
            "task_id": task.id, "run_id": run.id, "reason": reason,
            "retryable": retryable, "will_retry": False,
        }, "untrusted")
        self.repo.update_task(task.id, status="waiting_user")
        if retryable:
            self.worker_runner._paused_card(task, failed, reason)
        else:
            self.worker_runner._failed_card(task, failed, reason)
        return failed
