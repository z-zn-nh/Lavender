"""Background scheduler: fire due script Tasks and execute queued runs."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from datetime import datetime
import logging
from pathlib import Path
from time import monotonic
from typing import Literal

from pydantic import ValidationError

from lavender import constants
from lavender.db import Repository
from lavender.events.judge import Judge
from lavender.events.sources.email import MailboxSource
from lavender.events.sources.github import GitHubNotificationsSource
from lavender.events.sources.local_dir import LocalDirectoryWatch
from lavender.events.sources.rss import Fetch, poll as poll_rss_feed
from lavender.model.usage_guard import Decision, TaskUsageGuard
from lavender.models import Approval, Brief, Event, Feedback, Result, Run, Schedule, Task
from lavender.redaction import redact
from lavender.models.common import Model, Trust, utcnow
from lavender.models.script import ScheduleSpec, ScriptBrief

from .multistep import MultiStepRunner
from .runner import KILL_TIMEOUT_S, ScriptRunner
from .archive import archive_due
from .schedule import next_fire
from .cooldown_actions import is_paid, publish_cards
from .delegate import (
    active_delegated_children, is_delegated_child, on_child_finished, outline_approval,
    recover_delegate_results, resume_outline,
)
from .dossier import dossier_state
from .lifecycle import bucket_conversation_events, group_by_task_id, stage, sync_dossier_stages
from .pi_lifecycle import EXTERNAL_SOURCE_FACT, pi_brief, unread_facts
from .thread_backends import CLAUDE, GEMINI, THREAD_BACKENDS
from .worker_registry import worker_for_task
from .worker_runner import PI_STOP_GRACE_S, WorkerRunner, external_queues_tune

LOG = logging.getLogger(__name__)
MAX_SOURCE_POLLS = 4
REGISTERED_MODEL_SLOTS = 2
REGISTERED_SCRIPT_SLOTS = 1
REGISTERED_SCRIPT_INTERVAL_S = 1.0


class _SubscriptionConfig(Model):
    """The schedule half of a Worker subscription stored in `Brief.context`.

    Script tasks carry a full ScriptBrief; a Worker task created through
    ``POST /tasks`` only needs its schedule rule, so the Scheduler reads that back
    from ``context["subscription"]`` and treats the Task like any other.
    """

    schedule: ScheduleSpec | None = None
    misfire_policy: Literal["run_once", "skip"] = "run_once"


def _subscription_config(context: object) -> _SubscriptionConfig | None:
    value = context.get("subscription") if isinstance(context, dict) else None
    if value is None:
        return None
    try:
        return _SubscriptionConfig.model_validate(value)
    except ValidationError:
        return None


def _inbox_wake_ready(
    current: datetime, facts: list[dict], events: list[Event], feedback: list[Feedback], *,
    need_answer: bool, stopped_run_id: str | None, children_active: bool, external_tune: bool,
) -> bool:
    """Evaluate wake eligibility without changing the delivered facts or their cursor."""
    if not facts:
        return False
    by_id = {event.id: event for event in events}
    feedback_events = {event.payload["id"]: event for event in events
                       if event.kind == "feedback.created" and isinstance(event.payload.get("id"), str)}
    feedback_by_id = {item.id: item for item in feedback}
    wake_requests = {event.payload.get("feedback_id") for event in events
                     if stopped_run_id is not None and event.payload.get("run_id") == stopped_run_id
                     and event.kind == "feedback.wake_requested" and event.trust == "core"
                     and isinstance(event.payload.get("feedback_id"), str)}
    arrivals: list[datetime] = []
    for fact in facts:
        fact_id, kind, trust = fact["id"], fact["kind"], fact["trust"]
        record = feedback_by_id.get(fact_id) if kind == "feedback" else None
        event = feedback_events.get(fact_id) if kind == "feedback" else by_id.get(fact_id)

        if trust == "core" and kind == "external.tune":
            if external_tune:
                return True  # Queued fallback for user live steer, not ordinary feedback.
            continue
        if trust == "core" and kind in {"pi.approval_applied", "pi.steer"}:
            if need_answer:
                return True
            continue  # An old approval or steer cannot wake a delivered dossier.
        if trust == "user_typed" and (
            kind == "task.answer"
            or (record is not None and record.mode == "immediate")
            or (kind == "router.quote" and event is not None and event.payload.get("wake_immediately") is True)
        ):
            return True

        fact_eligible = (
            (not need_answer and trust == "untrusted" and kind == EXTERNAL_SOURCE_FACT)
            or trust == "user_typed"
            or (trust == "core" and kind == "delegate.result" and not children_active)
            or (need_answer and kind == "feedback" and fact_id in wake_requests)
        )
        if not fact_eligible:
            continue
        if event is not None:
            arrivals.append(event.created_at)
        elif record is not None:
            # Legacy feedback without a creation event is still persisted in the table.
            arrivals.append(record.created_at)

    return bool(arrivals) and (
        (current - max(arrivals)).total_seconds() >= constants.DOSSIER_WAKE_QUIET_S
        or (current - min(arrivals)).total_seconds() >= constants.DOSSIER_WAKE_MAX_WAIT_S
    )


class Scheduler:
    def __init__(self, repo: Repository, workspace: str | Path = ".",
                 *, runner: ScriptRunner | None = None,
                 worker_runner: WorkerRunner | None = None, now=utcnow,
                 sleep=asyncio.sleep, interval: float = 1.0,
                 handles=None, max_active_workers: int | None = None,
                 rss_fetch: Fetch | None = None) -> None:
        self.repo = repo
        self.workspace = Path(workspace)
        self.runner = runner or ScriptRunner(repo, workspace)
        self.worker_runner = worker_runner or WorkerRunner(repo, workspace, now=now)
        self.handles = handles
        if handles is not None and self.worker_runner.handles is None:
            self.worker_runner.handles = handles
        self.multistep = MultiStepRunner(repo, workspace, self.worker_runner)
        self._now = now
        self._sleep = sleep
        self.interval = interval
        self.max_active_workers = (
            constants.validate_max_active_workers(max_active_workers)
            if max_active_workers is not None
            else constants.max_active_workers()
        )
        self._running: dict[str, asyncio.Task] = {}
        self._worker_slots: dict[str, str] = {}
        self._script_ready_at = 0.0
        self._source_polls: dict[tuple[str, str], asyncio.Task] = {}
        self.rss_fetch = rss_fetch
        self.github_source: GitHubNotificationsSource | None = None
        self.mail_source: MailboxSource | None = None
        self.local_dir_watches: list[LocalDirectoryWatch] = []
        self.event_judge: Judge | None = None
        self.main_event_judge: Judge | None = None
        self._loop: asyncio.Task | None = None
        self._started = False
        self._stopping_tasks: dict[str, int] = {}
        self._closing = False
        self.last_error: Exception | None = None

    @property
    def usage_guard(self) -> TaskUsageGuard | None:
        return self.worker_runner.usage_guard

    @usage_guard.setter
    def usage_guard(self, guard: TaskUsageGuard | None) -> None:
        self.worker_runner.usage_guard = guard

    async def recover_usage_stops(self) -> None:
        if self.usage_guard is None:
            return
        self._closing = True  # Complete the durable decisions before starting any pending Run.
        try:
            for task_id in self.usage_guard.repo.task_usage_stops():
                await self.cancel_task(task_id, trust="user_typed")
        finally:
            self._closing = False

    async def decide_usage_pause(self, task: Task, episode: str, decision: Decision, *, trust: Trust) -> bool:
        if self.usage_guard is None or not self.usage_guard.decide(task, episode, decision, trust=trust):
            return False
        if decision == "stop":
            await self.cancel_task(task.id, trust=trust)
        else:
            self._spawn_pending()
        return True

    def start(self) -> None:
        if self._loop is not None:
            raise RuntimeError("Scheduler already started")
        self._closing = False
        self._started = True
        # Recover databases closed by older versions that cancelled Runs but left
        # their Tasks running. Explicit user cancellation also cancels the Task.
        for task in self.repo.list(Task, status="running"):
            runs = self.repo.list(Run, task_id=task.id)
            if self.repo.thread_for_task(task.id) is not None:
                if (runs and runs[-1].status == "cancelled" and not any(run.status == "running" for run in runs)
                        and not self.worker_runner.pi_owner_unconfirmed(task)):
                    self.repo.update_task(task.id, status="open")
                continue  # Interrupted threads require a new, explicit prompt.
            if (task.kind in {"multi_step", "single_step", "background"} and runs
                    and not is_delegated_child(self.repo, task)
                    and worker_for_task(self.repo, task.id) is None
                    and runs[-1].status == "cancelled"
                    and (not task.parent_task_id or self.repo.get(Task, task.parent_task_id).status != "cancelled")):
                self._queue(task)
                self.repo.update_task(task.id, status="open")
        self._expire_leases(self._now())
        self.worker_runner.subscriptions.recover(self._running)
        publish_cards(self)
        self._catch_up()
        self._loop = asyncio.create_task(self._serve(), name="scheduler")

    async def _serve(self) -> None:
        while True:
            try:
                self.tick()
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                self.last_error = exc
            await self._sleep(self.interval)

    def tick(self, now: datetime | None = None) -> None:
        self._started = True
        # Lazy: lavender.automations imports lavender.tasks.schedule, which would
        # circle back through this package's __init__ if imported at module top.
        from lavender.automations import fire_due

        current = now or self._now()
        self._expire_leases(current)
        self.worker_runner.subscriptions.recover(self._running)
        publish_cards(self)
        thread_tasks = self.repo.thread_task_ids()
        tasks = [task for task in self.repo.list(Task) if task.id not in thread_tasks]
        if tasks:
            for parent_id in {child.parent_task_id for child in tasks if is_delegated_child(self.repo, child)}:
                recover_delegate_results(self.repo, self.workspace, parent_id)
            task_events_by_id, payload_events_by_id, events_by_conv = bucket_conversation_events(self.repo, tasks)
            sub_events = self.repo.subscription_events()
            runs_by_task = group_by_task_id(self.repo.list(Run))
            results_by_task = group_by_task_id(self.repo.list(Result))
            approvals_by_task = group_by_task_id(self.repo.list(Approval, status="pending"))
            feedback_by_task = group_by_task_id(self.repo.list(Feedback, consumed_by_run_id=None))

            archived_ids = archive_due(
                self.repo,
                current,
                tasks=tasks,
                task_events_by_id=task_events_by_id,
                runs_by_task=runs_by_task,
                results_by_task=results_by_task,
                approvals_by_task=approvals_by_task,
                unconsumed_feedback_by_task=feedback_by_task,
            )
            if archived_ids:
                archived_set = set(archived_ids)
                tasks = [
                    t.model_copy(update={"archived_at": current}) if t.id in archived_set else t
                    for t in tasks
                ]
            unarchived_ids: set[str] = set()
            stage_events = sync_dossier_stages(
                self.repo,
                current,
                tasks=tasks,
                task_events_by_id=task_events_by_id,
                payload_events_by_id=payload_events_by_id,
                subscription_events=sub_events,
                runs_by_task=runs_by_task,
                results_by_task=results_by_task,
                approvals_by_task=approvals_by_task,
                unconsumed_feedback_by_task=feedback_by_task,
                unarchived_ids=unarchived_ids,
                workspace=self.workspace,
                handles=self.handles,
            )
            if unarchived_ids:
                tasks = [
                    t.model_copy(update={"archived_at": None}) if t.id in unarchived_ids else t
                    for t in tasks
                ]
            for ev in stage_events:
                tid = ev.payload.get("task_id")
                if isinstance(tid, str):
                    task_events_by_id.setdefault(tid, []).append(ev)
                    payload_events_by_id.setdefault(tid, []).append(ev)
                events_by_conv.setdefault(ev.conversation_id, []).append(ev)

            self._wake_unread_leads(
                current,
                tasks=tasks,
                events_by_conv=events_by_conv,
                task_events_by_id=task_events_by_id,
                payload_events_by_id=payload_events_by_id,
                subscription_events=sub_events,
                runs_by_task=runs_by_task,
                results_by_task=results_by_task,
                approvals_by_task=approvals_by_task,
                unconsumed_feedback_by_task=feedback_by_task,
            )
        self._spawn_pending()
        for schedule in self.repo.schedules():
            if not schedule.enabled or schedule.next_fire_at is None:
                continue
            if schedule.next_fire_at > current:
                continue
            task = self.repo.get(Task, schedule.task_id)
            config = self._config(task.id)
            if task.status in {"cancelled", "completed", "failed"} or config is None or config.schedule is None:
                self._save(schedule, next_at=None)
                continue
            if is_paid(self.repo.current_brief(task.id)):
                self._save(schedule, next_at=None)
                continue
            worker = worker_for_task(self.repo, task.id)
            if worker is not None and worker.status == "paused":
                continue
            blocked = self.worker_runner.pi_owner_unconfirmed(task)
            cooldown = not self.worker_runner.subscription_allows(self.repo.current_brief(task.id), scheduler=True)
            if blocked or cooldown or self._busy(task.id):
                self.repo.append_event(task.conversation_id, "schedule.skipped", {
                    "task_id": task.id, "reason": ("pi_owner_unconfirmed" if blocked else
                                                  "subscription_cooldown" if cooldown else "still_running"),
                })
            else:
                scheduled_run = self._queue(task, scheduled_for=schedule.next_fire_at)
                self._spawn(scheduled_run)
            self._advance(schedule, config, current)
        github = self.github_source
        if github is not None and github.due(self.repo, current):
            self._queue_source_poll(("github", "notifications"), lambda: github.poll(
                self.repo, judge=self.event_judge, main_judge=self.main_event_judge, now=current,
                should_continue=lambda: not self._closing))
        mail = self.mail_source
        if mail is not None and mail.due(self.repo, current):
            self._queue_source_poll((mail.name, "gmail"), lambda: mail.poll(
                self.repo, judge=self.event_judge, main_judge=self.main_event_judge, now=now, clock=self._now,
                should_continue=lambda: not self._closing))
        fire_due(self.repo, current, queue_rss=self._queue_rss)
        for watch in tuple(self.local_dir_watches):
            if len(self._source_polls) >= MAX_SOURCE_POLLS:
                break
            if watch.due(current) and self._queue_source_poll((watch.name, watch.scheduling_key), lambda watch=watch: watch.poll(
                    self.repo, judge=self.event_judge, main_judge=self.main_event_judge, now=current,
                    should_continue=lambda: not self._closing and (watch.watch_id is None
                        or self.repo.local_dir_watch_active(watch.watch_id, watch.generation)))):
                self.local_dir_watches.remove(watch)
                self.local_dir_watches.append(watch)  # Rotate successful admissions behind other watches.

    def _queue_rss(self, url: str, now: datetime) -> bool:
        return self._queue_source_poll(("rss", url), lambda: poll_rss_feed(
            self.repo, url, fetch=self.rss_fetch, now=now, scheduled=True,
            should_continue=lambda: not self._closing))

    def _queue_source_poll(self, key: tuple[str, str], poll: Callable[[], Awaitable]) -> bool:
        if self._closing or key in self._source_polls or len(self._source_polls) >= MAX_SOURCE_POLLS:
            return False
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return False
        self._source_polls[key] = loop.create_task(self._poll_source(key, poll), name=f"{key[0]}-watch")
        return True

    async def _poll_source(self, key: tuple[str, str], poll: Callable[[], Awaitable]) -> None:
        try:
            await poll()
        except Exception:
            # The connector status records failure without response text or secrets.
            pass
        finally:
            self._source_polls.pop(key, None)

    def _wake_unread_leads(
        self,
        now: datetime | None = None,
        *,
        tasks: list[Task] | None = None,
        events_by_conv: dict[str, list] | None = None,
        task_events_by_id: dict[str, list] | None = None,
        payload_events_by_id: dict[str, list] | None = None,
        subscription_events: list | None = None,
        runs_by_task: dict[str, list[Run]] | None = None,
        results_by_task: dict[str, list[Result]] | None = None,
        approvals_by_task: dict[str, list[Approval]] | None = None,
        unconsumed_feedback_by_task: dict[str, list[Feedback]] | None = None,
        target_task_ids: set[str] | None = None,
    ) -> None:
        """Queue one resume Run for each paused or delivered Lead dossier with eligible unread facts."""
        current = now or self._now()
        thread_tasks = self.repo.thread_task_ids()
        task_list = [task for task in (self.repo.list(Task) if tasks is None else tasks)
                     if task.id not in thread_tasks]
        if not task_list:
            return
        if events_by_conv is None or task_events_by_id is None or payload_events_by_id is None:
            task_events_by_id, payload_events_by_id, events_by_conv = bucket_conversation_events(self.repo, task_list)
        sub_events = self.repo.subscription_events() if subscription_events is None else subscription_events
        if runs_by_task is None:
            runs_by_task = group_by_task_id(self.repo.list(Run))
        if results_by_task is None:
            results_by_task = group_by_task_id(self.repo.list(Result))
        if approvals_by_task is None:
            approvals_by_task = group_by_task_id(
                a for a in self.repo.list(Approval, status="pending") if a.task_id is not None
            )
        if unconsumed_feedback_by_task is None:
            unconsumed_feedback_by_task = group_by_task_id(self.repo.list(Feedback, consumed_by_run_id=None))

        for task in task_list:
            if target_task_ids is not None and task.id not in target_task_ids:
                continue
            if task.archived_at is not None or task.kind in {"script", "background"}:
                continue
            t_events = [e for e in task_events_by_id.get(task.id, []) if e.conversation_id == task.conversation_id]
            f_events = [e for e in payload_events_by_id.get(task.id, []) if e.conversation_id == task.conversation_id]
            t_runs = runs_by_task.get(task.id, [])
            if task.status == "waiting_user" and t_runs and t_runs[-1].status == "stuck":
                if any(e.trust == "core" and e.kind == "worker.usage_interrupted"
                       and e.payload.get("run_id") == t_runs[-1].id for e in f_events):
                    continue  # No automatic replay of an opaque, stopped adapter.
                if ((approval := outline_approval(self.repo, task)) is not None
                        and approval.arguments.get("run_id") == t_runs[-1].id):
                    # Recover a decision committed immediately before shutdown; other inbox
                    # facts must not wake an outline that still lacks trusted approval.
                    if not self._busy(task.id) and not self.worker_runner.pi_owner_unconfirmed(task, events=f_events):
                        resume_outline(self.repo, task, approval, events=events_by_conv.get(task.conversation_id, []))
                    continue
            t_results = results_by_task.get(task.id, [])
            t_approvals = approvals_by_task.get(task.id, [])
            t_feedback = unconsumed_feedback_by_task.get(task.id, [])
            if stage(
                self.repo,
                task,
                current,
                task_events=t_events,
                fact_events=f_events,
                subscription_events=sub_events,
                runs=t_runs,
                results=t_results,
                pending_approvals=t_approvals,
                unconsumed_feedback=t_feedback,
            ) == "cold":
                continue
            brief = self.repo.current_brief(task.id)
            external_tune = external_queues_tune(brief)
            if (task.parent_task_id is not None and not external_tune) or (not pi_brief(brief) and not external_tune):
                continue
            conv_events = events_by_conv.get(task.conversation_id, [])
            if self._busy(task.id) or self.worker_runner.pi_owner_unconfirmed(task, events=f_events):
                continue
            if not self.worker_runner.subscription_allows(brief, scheduler=True):
                continue
            cell = dossier_state(
                self.repo,
                task,
                events=f_events,
                subscription_events=sub_events,
                runs=t_runs,
                results=t_results,
                pending_approvals=t_approvals,
            )
            if cell.state in {"blocked", "need_approval", "failed", "working"}:
                continue
            is_need_answer = (
                task.status == "waiting_user"
                and (not t_runs or t_runs[-1].status == "stuck")
            )
            is_delivered_rework = (
                bool(t_runs)
                and t_runs[-1].status == "delivered"
                and task.status in {"completed", "open"}
            )
            if not (is_need_answer or is_delivered_rework):
                continue
            _, _, facts, _ = unread_facts(
                self.repo,
                task,
                events=conv_events,
                task_events=f_events,
                unconsumed_feedback=t_feedback,
            )
            children_active = any(
                fact["trust"] == "core" and fact["kind"] == "delegate.result" for fact in facts
            ) and bool(active_delegated_children(
                self.repo,
                task.id,
                all_tasks=task_list,
                runs_by_task=runs_by_task,
                conv_events=conv_events,
            ))
            if _inbox_wake_ready(
                current, facts, f_events, t_feedback,
                need_answer=is_need_answer,
                stopped_run_id=t_runs[-1].id if is_need_answer and t_runs else None,
                children_active=children_active,
                external_tune=external_tune,
            ):
                self.repo.queue_dossier_resume(task, brief)

    def _expire_leases(self, current: datetime) -> None:
        """Fail running Runs whose lease expired; never touch the Task on shutdown."""
        for run in self.repo.list(Run, status="running"):
            if run.task_id in self._running or self._usage_paused(run.task_id):
                continue
            if run.lease_until is not None and run.lease_until > current:
                continue
            task = self.repo.get(Task, run.task_id)
            # A lease expiry does not prove a registered executor stopped.
            if worker_for_task(self.repo, task.id) is not None:
                continue
            if task.kind in {"single_step", "background"}:
                if self.worker_runner.requires_confirmed_owner(run):
                    self.worker_runner.expire(run, task, "lease expired", owner_gone=False)
                else:
                    self.worker_runner.expire(run, task, "lease expired")
                continue
            if task.kind == "multi_step":
                self.multistep._fail(run, task, "lease expired", retryable=True)
                continue
            try:
                self.repo.finish_run(run.id, "failed")
            except ValueError:
                continue
            self.repo.append_event(task.conversation_id, "run.failed", {
                "task_id": task.id, "run_id": run.id, "reason": "lease expired",
            }, "untrusted")
            if task.status not in {"cancelled", "completed"}:
                self.repo.update_task(task.id, status="failed" if task.one_shot else "open")

    async def drain(self) -> None:
        while self._running:
            await asyncio.gather(*list(self._running.values()), return_exceptions=True)

    async def close(self) -> None:
        self._closing = True
        if self._loop is not None:
            self._loop.cancel()
            await asyncio.gather(self._loop, return_exceptions=True)
            self._loop = None
        source_tasks = list(self._source_polls.values())
        for task in source_tasks:
            task.cancel()
        await asyncio.gather(*source_tasks, return_exceptions=True)
        self._source_polls.clear()
        owned_tasks = set(self._running)
        tasks = list(self._running.values())
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        self._running.clear()
        self._worker_slots.clear()
        # A cold Pi lease is not proof that its Job has stopped.
        unknown_owners = {run.task_id for run in self.repo.list(Run, status="running")
                          if run.task_id not in owned_tasks and self.worker_runner.requires_confirmed_owner(run)}
        # Shutdown is resumable, unlike explicit user cancellation.
        parked = {e.payload["wait_run_id"] for e in self.repo.subscription_events()
                  if e.kind == "subscription.wait" and e.payload.get("wait_run_id")}
        parked.update(e.payload.get("run_id") for e in self.repo.events()
                      if e.kind == "pi.approval_applied" and e.trust == "core"
                      and e.payload.get("outcome") == "outline_approved")
        for run in self.repo.list(Run):
            if worker_for_task(self.repo, run.task_id) is not None or self.repo.thread_for_task(run.task_id):
                continue  # Registered sessions keep their Run identity on restart.
            if run.task_id in unknown_owners or (run.status == "pending" and (
                    run.id in parked or self._usage_paused(run.task_id))):
                continue
            if run.status in {"pending", "running"}:
                try:
                    self.repo.finish_run(run.id, "cancelled")
                    task = self.repo.get(Task, run.task_id)
                    if task.status not in {"cancelled", "completed"} and task.kind in {"multi_step", "single_step", "background"}:
                        self.repo.update_task(task.id, status="open")
                        self.repo.add(Run(task_id=task.id, brief_id=run.brief_id, status="pending"))
                except Exception:
                    pass
        await self.worker_runner.drain_model_transports()
        self._started = False

    def active_pi_run_id(self, task_id: str) -> str | None:
        if task_id not in self._running:
            return None
        return self.worker_runner.active_pi_run_id(task_id)

    def _require_thread_owner(self, task: Task) -> None:
        if (self.worker_runner.pi_owner_unconfirmed(task) or (task.id not in self._running and
                self.repo.list(Run, task_id=task.id, status="running"))):
            raise ValueError("Pi process ownership is unconfirmed")

    def prompt_thread(self, task_id: str, text: str, *, speaker: str = "user", mode: str = "auto") -> tuple[str, str]:
        if not isinstance(text, str) or not text.strip():
            raise ValueError("text must not be blank")
        task = self.repo.get(Task, task_id)
        thread = self.repo.thread_for_task(task_id)
        if thread is None or thread["adapter"] not in THREAD_BACKENDS or task.status == "cancelled":
            raise ValueError("Thread cannot accept prompts")
        self._require_thread_owner(task)
        if task_id in self._stopping_tasks:
            raise ValueError("Thread is stopping")
        if self.repo.list(Run, task_id=task_id, status="pending"):
            raise ValueError("This thread already has a pending Run")
        running = self.repo.list(Run, task_id=task_id, status="running")
        if running:
            pi = thread["adapter"] == "pi_rpc"
            active = self.active_pi_run_id(task_id) if pi else self.worker_runner.active_thread_run_id(task_id)
            if ((mode == "steer" or (mode == "auto" and pi)) and active == running[-1].id
                    and self.worker_runner.steer(task_id, text, speaker=speaker)):
                return "queued_steer", active
            if mode == "steer" or (mode == "auto" and thread["adapter"] == "pi_rpc"):
                raise ValueError("This Run cannot accept a live steer; use queue")
            return "queued_run", self.repo.queue_thread_prompt(
                task_id, text, after_run_id=running[-1].id, speaker=speaker,
            ).id
        if mode == "steer":
            raise ValueError("No active Run to steer")
        return "queued_run", self.repo.queue_thread_prompt(task_id, text, speaker=speaker).id

    def steer_run(self, task_id: str, text: str) -> bool:
        """Queue a tune for opaque adapters; otherwise use Pi's live control."""
        if not isinstance(text, str) or not text.strip():
            raise ValueError("steer text must not be empty")
        try:
            task = self.repo.get(Task, task_id)
        except KeyError:
            return False
        if self.repo.thread_for_task(task_id):
            return (task.status != "cancelled" and task_id not in self._stopping_tasks
                    and not self.worker_runner.pi_owner_unconfirmed(task)
                    and self.active_pi_run_id(task_id) is not None and self.worker_runner.steer(task_id, text))
        if task.status == "waiting_user" and (approval := outline_approval(self.repo, task)) is not None:
            runs = self.repo.list(Run, task_id=task.id)
            if runs and approval.arguments.get("run_id") == runs[-1].id:
                return False
        brief = self.repo.current_brief(task_id)
        if external_queues_tune(brief) and task.status != "cancelled":
            self.repo.append_event(task.conversation_id, "external.tune", {
                "task_id": task.id, "text": redact(text.strip()),
            }, "core")
            return True
        if task_id in self._running:
            return self.worker_runner.steer(task_id, text)
        return bool(pi_brief(brief) and self.repo.wake_stuck_run(
            task, brief, fact_kind="pi.steer", fact={"text": redact(text)}))

    def _can_resume_thread_approval(self, task: Task) -> bool:
        return (not self._closing and task.id not in self._stopping_tasks
                and self.active_pi_run_id(task.id) is None
                and not self.worker_runner.pi_owner_unconfirmed(task))

    def _require_live_approval_owner(self, approval: Approval) -> None:
        if approval.arguments.get("live_adapter") and (
                self._closing or approval.task_id in self._stopping_tasks
                or approval.task_id not in self._running
                or self.worker_runner.active_thread_run_id(approval.task_id) != approval.arguments.get("run_id")):
            raise ValueError("The live thread approval is no longer active")

    def decide_thread_approval(self, approval: Approval, status: str) -> Approval:
        """Commit the user receipt, and queue delivery only while the thread is safe to resume."""
        self._require_live_approval_owner(approval)
        task = self.repo.get(Task, approval.task_id)
        return self.repo.decide_approval(approval.id, status, trust="user_typed",
                                         thread_resume=self._can_resume_thread_approval(task))

    def decide_thread_approval_on_behalf(self, approval: Approval, status: str) -> Approval:
        self._require_live_approval_owner(approval)
        task = self.repo.get(Task, approval.task_id)
        return self.repo.consume_approval_authorization(
            approval.id, status, thread_resume=self._can_resume_thread_approval(task),
        )

    def wake_pi_approval(self, approval: Approval) -> bool:
        # Registered threads deliver only through the atomic decision paths above.
        if (approval.task_id is None or approval.status != "approved"
                or self.repo.thread_for_task(approval.task_id) is not None):
            return False
        stored = self.repo.get(Approval, approval.id)
        if stored != approval:
            return False
        task = self.repo.get(Task, approval.task_id)
        brief = self.repo.current_brief(task.id)
        if not pi_brief(brief) or task.conversation_id != approval.conversation_id:
            return False
        runs = self.repo.list(Run, task_id=task.id)
        if not runs or approval.created_at < runs[-1].created_at:
            return False
        outline = outline_approval(self.repo, task)
        if outline is not None and outline.arguments.get("run_id") == runs[-1].id:
            return False
        if any(e.kind == "pi.approval_applied" and e.payload.get("approval_id") == approval.id
               for e in self.repo.events(conversation_id=task.conversation_id)):
            return False
        return self.repo.wake_stuck_run(task, brief, fact_kind="pi.approval_applied", fact={
            "approval_id": approval.id, "outcome": "applied",
        }) is not None

    async def _stop_running(self, task_id: str) -> bool:
        running = self._running.get(task_id)
        if running is None:
            return False
        try:
            pi_stop = self.worker_runner.request_stop(task_id)
        except Exception:
            LOG.exception("Unable to request stop for task %s; cancelling its runner", task_id)
            pi_stop = False
        done = asyncio.gather(running, return_exceptions=True)
        if pi_stop:
            try:
                await asyncio.wait_for(asyncio.shield(done), PI_STOP_GRACE_S + 2 * KILL_TIMEOUT_S + 5)
            except TimeoutError:
                LOG.warning("Pi RPC stop for task %s timed out; cancelling the runner", task_id)
            else:
                return True
        running.cancel()
        try:
            await asyncio.shield(done)
        except asyncio.CancelledError:
            running.cancel()
            await asyncio.shield(done)
            raise
        finally:
            if running.done() and self._running.get(task_id) is running:
                self._running.pop(task_id)
        return pi_stop

    async def cancel_task(self, task_id: str, *, trust: Trust = "core") -> Task:
        if self.repo.thread_for_task(task_id):
            self._require_thread_owner(self.repo.get(Task, task_id))
            if task_id in self._stopping_tasks:
                raise ValueError("Thread is stopping")
        self._stopping_tasks[task_id] = self._stopping_tasks.get(task_id, 0) + 1
        try:
            return await self._cancel_task_body(task_id, trust=trust)
        finally:
            remaining = self._stopping_tasks.get(task_id, 1) - 1
            if remaining:
                self._stopping_tasks[task_id] = remaining
            else:
                self._stopping_tasks.pop(task_id, None)
                if self._started:
                    self._spawn_pending()

    async def _cancel_task_body(self, task_id: str, *, trust: Trust) -> Task:
        task = self.repo.get(Task, task_id)
        self.repo.update_task(task_id, status="cancelled")
        if self.usage_guard is not None:
            self.usage_guard.limiter.cancel_task_waits(task_id)
        await self._stop_running(task_id)
        if self.repo.thread_for_task(task_id):
            self._require_thread_owner(task)
        self._require_worker_owner_stopped(task_id)
        for child in self.repo.list(Task, parent_task_id=task_id):
            if child.status not in {"completed", "cancelled"}:
                await self.cancel_task(child.id, trust=trust)
        for schedule in [item for item in self.repo.schedules() if item.task_id == task_id]:
            self._save(schedule, next_at=None)
        for run in self.repo.list(Run, task_id=task_id):
            if run.status in {"pending", "running"}:
                try:
                    self.repo.finish_run(run.id, "cancelled")
                except ValueError:
                    pass
        task = self.repo.update_task(task_id, status="cancelled")
        if self.repo.thread_for_task(task_id) is None:
            for approval in self.repo.list(Approval, task_id=task_id, status="pending",
                                           tool_name=constants.WORKSPACE_DELIVERY_TOOL):
                self.repo.decide_approval(approval.id, "denied", trust="core")
        self.repo.append_event(task.conversation_id, "task.cancelled",
                               {"task_id": task.id}, trust)
        if task.parent_task_id is not None and is_delegated_child(self.repo, task):
            try:
                parent = self.repo.get(Task, task.parent_task_id)
            except KeyError:
                parent = None
            if parent is not None and parent.status != "cancelled":
                child_runs = self.repo.list(Run, task_id=task.id)
                if child_runs:
                    on_child_finished(
                        self.repo,
                        self.workspace,
                        task,
                        child_runs[-1],
                        status="cancelled",
                        reason="delegated child cancelled",
                    )
                self._wake_unread_leads(target_task_ids={task.parent_task_id})
        if self.usage_guard is not None:
            self.usage_guard.finish_cancel(task)
        return task

    def _require_worker_owner_stopped(self, task_id: str) -> None:
        if (worker_for_task(self.repo, task_id) is not None
                and self.repo.list(Run, task_id=task_id, status="running")):
            raise ValueError("Registered Worker process ownership is unconfirmed")

    async def cancel_run(self, task_id: str, *, expected_run_id: str | None = None) -> bool:
        """Stop active Runs without cancelling the Task or changing its schedule."""
        if not self.repo.thread_for_task(task_id):
            return await self._cancel_run_body(task_id, expected_run_id=expected_run_id)
        self._require_thread_owner(self.repo.get(Task, task_id))
        if task_id in self._stopping_tasks:
            raise ValueError("Thread is stopping")
        self._stopping_tasks[task_id] = 1
        try:
            return await self._cancel_run_body(task_id, expected_run_id=expected_run_id)
        finally:
            self._stopping_tasks.pop(task_id, None)
            if self._started:
                self._spawn_pending()

    async def _cancel_run_body(self, task_id: str, *, expected_run_id: str | None = None) -> bool:
        if task_id not in self._running and any(self.worker_runner.requires_confirmed_owner(run)
                for run in self.repo.list(Run, task_id=task_id, status="running")):
            raise ValueError("Cannot replace a Pi Run whose process owner is unconfirmed")
        if expected_run_id is not None and self.worker_runner.active_thread_run_id(task_id) != expected_run_id:
            raise ValueError("The targeted Run is no longer active")
        existing = self._running.get(task_id)
        had_running = existing is not None and not existing.done()
        cancelled = await self._stop_running(task_id)
        if self.repo.thread_for_task(task_id):
            self._require_thread_owner(self.repo.get(Task, task_id))
        self._require_worker_owner_stopped(task_id)
        runs = self.repo.list(Run, task_id=task_id)
        if ((cancelled or (had_running and self.repo.thread_for_task(task_id)))
                and self.repo.get(Task, task_id).status == "running"
                and (expected_run_id is None or (runs and runs[-1].id == expected_run_id))):
            self.repo.update_task(task_id, status="open")
        for run in runs:
            if expected_run_id is not None and run.id != expected_run_id:
                continue
            if run.status not in {"pending", "running"}:
                continue
            try:
                finished = self.repo.finish_run(run.id, "cancelled")
            except ValueError:
                continue
            task = self.repo.get(Task, task_id)
            self.repo.append_event(task.conversation_id, "run.cancelled",
                                   {"task_id": task_id, "run_id": run.id})
            on_child_finished(self.repo, self.workspace, task, finished,
                              status="cancelled", reason="delegated child cancelled")
            cancelled = True
        if cancelled or had_running:
            task = self.repo.get(Task, task_id)
            if is_delegated_child(self.repo, task):
                self._wake_unread_leads(target_task_ids={task.parent_task_id})
            else:
                recover_delegate_results(self.repo, self.workspace, task.id)
                if self._has_unread_delegate_result(task.id):
                    self._wake_unread_leads(target_task_ids={task.id})
            self._spawn_pending()
        return cancelled or had_running

    def _is_task_cancelled(self, task_id: str, cache: dict[str, bool] | None = None) -> bool:
        if cache is not None and task_id in cache:
            return cache[task_id]
        try:
            task = self.repo.get(Task, task_id)
        except KeyError:
            if cache is not None:
                cache[task_id] = True
            return True
        cancelled = task.status == "cancelled"
        if not cancelled and task.parent_task_id:
            cancelled = self._is_task_cancelled(task.parent_task_id, cache)
        if cache is not None:
            cache[task_id] = cancelled
        return cancelled

    def _counts_toward_slot_cap(
        self,
        task_id: str,
        *,
        cancelled_cache: dict[str, bool] | None = None,
        task_cache: dict[str, Task | None] | None = None,
    ) -> bool:
        if self._is_task_cancelled(task_id, cancelled_cache):
            return False
        task: Task | None
        if task_cache is not None and task_id in task_cache:
            task = task_cache[task_id]
        else:
            try:
                task = self.repo.get(Task, task_id)
            except KeyError:
                task = None
            if task_cache is not None:
                task_cache[task_id] = task
        return task is not None and task.kind != "multi_step"

    def _active_slot_task_ids(self) -> set[str]:
        active: set[str] = set()
        cancelled_cache: dict[str, bool] = {}
        task_cache: dict[str, Task | None] = {}
        for task_id, async_task in self._running.items():
            if not async_task.done():
                try:
                    task = self.repo.get(Task, task_id)
                except KeyError:
                    task = None
                if task is not None and task.kind != "multi_step":
                    active.add(task_id)
        for run in self.repo.list(Run, status="running"):
            if self._counts_toward_slot_cap(
                run.task_id, cancelled_cache=cancelled_cache, task_cache=task_cache
            ):
                active.add(run.task_id)
        return active

    def _spawn_pending(self) -> None:
        if self._closing or self._stopping_tasks:
            return
        pending = sorted(self.repo.list(Run, status="pending"), key=lambda run: run.created_at)
        for run in pending:
            task = self.repo.get(Task, run.task_id)
            if self._is_task_cancelled(task.id):
                self.repo.update_task(task.id, status="cancelled")
                try:
                    self.repo.finish_run(run.id, "cancelled")
                except ValueError:
                    pass
                continue
            self._spawn(run)

    def _registered_slot_available(self, lane: str) -> bool:
        active = dict(self._worker_slots)
        for row in self.repo.connection.execute(
            "SELECT DISTINCT workers.task_id, workers.executor FROM workers"
            " JOIN runs ON runs.task_id = workers.task_id WHERE runs.status = 'running'",
        ):
            active.setdefault(row["task_id"], "script" if row["executor"] == "script" else "model")
        active.update((row["task_id"], "model") for row in self.repo.connection.execute(
            "SELECT threads.task_id FROM threads WHERE EXISTS ("
            " SELECT 1 FROM runs WHERE runs.task_id = threads.task_id AND runs.status = 'running'"
            ") UNION SELECT threads.task_id FROM events JOIN threads"
            " ON threads.task_id = json_extract(events.payload, '$.task_id')"
            " WHERE events.kind = 'pi.owner_unconfirmed' AND events.trust = 'core'",
        ))
        limit = REGISTERED_SCRIPT_SLOTS if lane == "script" else REGISTERED_MODEL_SLOTS
        return (sum(slot == lane for slot in active.values()) < limit
                and (lane != "script" or monotonic() >= self._script_ready_at))

    def _spawn(self, run: Run) -> None:
        if self._closing or self._stopping_tasks:
            return
        try:
            stored = self.repo.get(Run, run.id)
        except KeyError:
            return
        if stored.status != "pending":
            return
        existing = self._running.get(run.task_id)
        if existing is not None and not existing.done():
            return
        task = self.repo.get(Task, run.task_id)
        if self._is_task_cancelled(task.id) or self._usage_paused(task.id):
            return
        if self.worker_runner.pi_owner_unconfirmed(task):
            return
        if self.repo.list(Run, task_id=task.id, status="running"):
            return
        brief = self.repo.current_brief(task.id) or self.repo.get(Brief, run.brief_id)
        worker = worker_for_task(self.repo, task.id)
        thread = self.repo.thread_for_task(task.id)
        lane = None
        if thread is not None:
            if any(a.arguments.get("thread_id") == thread["id"]
                   for a in self.repo.list(Approval, task_id=task.id, status="pending")):
                return
            lane = "model"
        elif worker is not None:
            if not worker.allows(task, brief):
                return
            lane = "script" if worker.executor == "script" else "model"
        if lane is not None and not self._registered_slot_available(lane):
            return
        if task.kind in {"single_step", "background"} and not self.worker_runner.subscription_allows(
                brief, scheduler=True, run_id=run.id):
            return
        if not self.worker_runner.outline_admitted(task) or not self.worker_runner.external_admitted(task, run, brief):
            return
        if task.kind != "multi_step" and len(self._active_slot_task_ids()) >= self.max_active_workers:
            return
        self._running[run.task_id] = asyncio.create_task(
            self._execute(stored), name=f"run:{run.id}")
        if lane is not None:
            self._worker_slots[task.id] = lane
            if lane == "script":
                self._script_ready_at = monotonic() + REGISTERED_SCRIPT_INTERVAL_S

    def _usage_paused(self, task_id: str) -> bool:
        return self.usage_guard is not None and self.usage_guard.is_paused(task_id)

    async def _execute(self, run: Run) -> None:
        task = self.repo.get(Task, run.task_id)
        try:
            if task.status == "cancelled" or (task.parent_task_id and
                    self.repo.get(Task, task.parent_task_id).status == "cancelled"):
                if self.repo.get(Run, run.id).status in {"pending", "running"}:
                    self.repo.finish_run(run.id, "cancelled")
                self.repo.update_task(task.id, status="cancelled")
                return
            if self._usage_paused(task.id):
                return
            if task.kind in {"single_step", "background"}:
                brief = self.repo.current_brief(task.id) or self.repo.get(Brief, run.brief_id)
                if self.worker_runner.subscription(brief) is not None:
                    await self.worker_runner.run(run, scheduler=True)
                else:
                    await self.worker_runner.run(run)
            elif task.kind == "multi_step":
                await self.multistep.run(run)
            else:
                await self.runner.run(run)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            self.last_error = exc
            try:
                task = self.repo.get(Task, run.task_id)
                current = self.repo.get(Run, run.id)
                if current.status in {"pending", "running"}:
                    if (task.id in self._worker_slots and current.status == "running"
                            and self.repo.thread_for_task(task.id) is None):
                        return  # An unexpected executor error does not confirm teardown.
                    if task.kind in {"single_step", "background"}:
                        self.worker_runner.expire(current, task, str(exc),
                                                  owner_gone=self.worker_runner.local_pi_owner_gone(current.id))
                    elif task.kind == "multi_step":
                        self.multistep._fail(run, task, str(exc), retryable=True)
                    else:
                        self.repo.finish_run(run.id, "failed")
                        self.repo.append_event(task.conversation_id, "run.failed", {
                            "task_id": task.id, "run_id": run.id, "reason": str(exc),
                        }, "untrusted")
                        self.repo.update_task(task.id, status="failed" if task.one_shot else "open")
            except Exception:
                pass
        finally:
            if self._running.get(run.task_id) is asyncio.current_task():
                self._running.pop(run.task_id)
                self._worker_slots.pop(run.task_id, None)
                publish_cards(self)
                if not self._closing:
                    if is_delegated_child(self.repo, task) and task.parent_task_id is not None:
                        self._wake_unread_leads(target_task_ids={task.parent_task_id})
                    else:
                        recover_delegate_results(self.repo, self.workspace, task.id)
                        if self._has_unread_delegate_result(task.id):
                            self._wake_unread_leads(target_task_ids={task.id})
                    self._spawn_pending()

    def _has_unread_delegate_result(self, task_id: str) -> bool:
        try:
            task = self.repo.get(Task, task_id)
        except KeyError:
            return False
        if task.parent_task_id is not None:
            return False
        return any(
            item.get("trust") == "core" and item.get("kind") == "delegate.result"
            for item in self.repo.inbox(task.id, task=task)
        )

    def _catch_up(self) -> None:
        now = self._now()
        for schedule in self.repo.schedules():
            task = self.repo.get(Task, schedule.task_id)
            config = self._config(task.id)
            if is_paid(self.repo.current_brief(task.id)) or config is None or config.schedule is None or (
                    task.status in {"cancelled", "completed", "failed"}):
                self._save(schedule, next_at=None)
                continue
            if not schedule.enabled:
                continue
            worker = worker_for_task(self.repo, task.id)
            if worker is not None and worker.status == "paused":
                continue
            if schedule.next_fire_at is not None and schedule.next_fire_at <= now:
                if self.worker_runner.pi_owner_unconfirmed(task):
                    self.repo.append_event(task.conversation_id, "schedule.skipped", {
                        "task_id": task.id, "reason": "pi_owner_unconfirmed",
                    })
                elif not self.worker_runner.subscription_allows(self.repo.current_brief(task.id), scheduler=True):
                    self.repo.append_event(task.conversation_id, "schedule.skipped", {
                        "task_id": task.id, "reason": "subscription_cooldown",
                    })
                elif worker is not None and self._busy(task.id):
                    self.repo.append_event(task.conversation_id, "schedule.skipped",
                                           {"task_id": task.id, "reason": "still_running"})
                elif config.misfire_policy == "run_once":
                    self._queue(task, scheduled_for=schedule.next_fire_at)
                else:
                    self.repo.append_event(task.conversation_id, "schedule.skipped",
                                           {"task_id": task.id, "reason": "misfire"})
                self._advance(schedule, config, now)
            else:
                self._save(schedule, next_at=next_fire(config.schedule, now))

    def _queue(self, task: Task, *, scheduled_for: datetime | None = None) -> Run:
        brief = self.repo.current_brief(task.id)
        if brief is None:
            raise ValueError(f"Task {task.id} has no Brief")
        if scheduled_for is not None and (worker := worker_for_task(self.repo, task.id)) is not None:
            if worker.kind == "schedule" and worker.trigger_ref == task.id:
                return self.repo.queue_worker_trigger(worker.id, due_at=scheduled_for)
        run = self.repo.add(Run(task_id=task.id, brief_id=brief.id, status="pending"))
        if scheduled_for is not None and pi_brief(brief):
            self.repo.append_event(task.conversation_id, "pi.subscription_update", {
                "task_id": task.id, "run_id": run.id, "scheduled_for": scheduled_for.isoformat(),
            })
        return run

    def _config(self, task_id: str) -> ScriptBrief | _SubscriptionConfig | None:
        brief = self.repo.current_brief(task_id)
        if brief is None:
            return None
        try:
            return ScriptBrief.model_validate(brief.context)
        except ValidationError:
            return _subscription_config(brief.context)

    def _busy(self, task_id: str) -> bool:
        if task_id in self._running:
            return True
        return any(run.status in {"pending", "running"} for run in self.repo.list(Run, task_id=task_id))

    def _save(self, schedule: Schedule, *, next_at, last_fire_at=None) -> None:
        self.repo.save_schedule(Schedule(
            task_id=schedule.task_id, next_fire_at=next_at,
            last_fire_at=last_fire_at if last_fire_at is not None else schedule.last_fire_at,
            enabled=next_at is not None,
        ))

    def _advance(self, schedule: Schedule, config: ScriptBrief | _SubscriptionConfig, now: datetime) -> None:
        next_at = next_fire(config.schedule, now) if config.schedule is not None else None
        self._save(schedule, next_at=next_at, last_fire_at=now)
