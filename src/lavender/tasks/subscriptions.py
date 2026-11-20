"""Durable, separate accounting for opt-in Pi subscriptions (single core loop)."""
from datetime import timedelta

from lavender.models import Run
from lavender.worker.pi_subscription import utc_time


class SubscriptionLedger:
    def __init__(self, repo, now, monotonic):
        self.repo, self.now, self.monotonic = repo, now, monotonic

    def state(self, identity):
        state = None
        for event in self.repo.subscription_events(identity=identity):
            p = event.payload
            if event.kind == "subscription.cooldown":
                state = {**p, "wait": False, "probe_run_id": None}
            elif state and p.get("episode") == state["episode"]:
                if event.kind == "subscription.wait":
                    state.update(wait=True, wait_run_id=p.get("wait_run_id"))
                elif event.kind == "subscription.started" and p.get("probe"):
                    state["probe_run_id"] = p["run_id"]
                elif event.kind == "subscription.reinforced" and state["probe_run_id"] is not None:
                    state["reinforced_after_probe"] = True
                elif event.kind == "subscription.reset":
                    state = None
        return state

    def can_start(self, subscription, *, scheduler=False, run_id=None):
        state = self.state(subscription.identity)
        if state is None:
            return True
        reset = utc_time(state["reset_at"])
        return bool(scheduler and state["wait"] and state["probe_run_id"] is None
                    and state.get("wait_run_id") in (None, run_id) and reset is not None and self.now() >= reset)

    def request_wait(self, identity, *, queue: Run | None = None):
        """Record a trusted wait decision, optionally reserving one particular Run."""
        state = self.state(identity)
        if not state or state["reset_at"] is None or state["probe_run_id"] is not None:
            return False
        if queue is not None:
            if state["wait"] or queue.task_id != state["task_id"]:
                return False
            self.repo.queue_subscription_wait(state, queue)
        else:
            self.repo.subscription_event_once(state["conversation_id"], "subscription.wait", state["episode"],
                                              {"identity": identity, "episode": state["episode"]})
        return True

    def begin(self, subscription, task, run, *, scheduler=False):
        if not self.can_start(subscription, scheduler=scheduler, run_id=run.id):
            return None
        state = self.state(subscription.identity)
        started_at, started_mono = self.now(), self.monotonic()
        payload = {"identity": subscription.identity, "task_id": task.id, "run_id": run.id,
                   "started_at": started_at.isoformat(), "probe": state is not None,
                   "episode": state["episode"] if state else None}
        event = self.repo.subscription_event_once(task.conversation_id, "subscription.started", run.id, payload)
        return SubscriptionRun(self, subscription, event, started_mono) if event else None

    def can_continue(self, started):
        """A replacement process may use the same still-valid probe admission."""
        p = started.payload
        state = self.state(p["identity"])
        return state is None or (state["episode"] == p["episode"]
                                 and state["probe_run_id"] == p["run_id"]
                                 and not state.get("reinforced_after_probe"))

    def _finish_probe(self, started, *, clean):
        p = started.payload
        if not p["probe"]:
            return
        state = self.state(p["identity"])
        if not state or state["episode"] != p["episode"] or state["probe_run_id"] != p["run_id"]:
            return  # The probe already opened a new cooldown or was finalized.
        payload = {"identity": p["identity"], "task_id": p["task_id"], "run_id": p["run_id"]}
        if clean and not state.get("reinforced_after_probe"):
            self.repo.subscription_event_once(started.conversation_id, "subscription.reset", p["episode"],
                                              {**payload, "episode": p["episode"]})
        else:
            # Keep the last known reset, but require a new wait decision for this episode.
            self.repo.subscription_event_once(started.conversation_id, "subscription.cooldown", p["run_id"], {
                **payload, "episode": p["run_id"], "previous_episode": state["episode"],
                "reason": state["reason"], "reset_at": state["reset_at"],
                "requires_config_fix": state["requires_config_fix"], "conversation_id": started.conversation_id,
            })

    def finish(self, started, *, duration_s, quality, duration_estimated=False, clean=False):
        self._finish_probe(started, clean=clean)
        p = started.payload
        observations = self.repo.subscription_events(run_id=p["run_id"])
        launches = sum(e.kind == "subscription.launch" for e in observations)
        attempts = [e for e in observations if e.kind == "subscription.attempt"]
        observed = sum(e.payload["observable"] for e in attempts)
        if quality == "observed" and any(not e.payload["observable"] for e in attempts):
            quality = "estimated"
        return self.repo.subscription_event_once(started.conversation_id, "subscription.usage", p["run_id"], {
            "identity": p["identity"], "task_id": p["task_id"], "run_id": p["run_id"],
            "started_at": p["started_at"], "duration_s": duration_s, "duration_estimated": duration_estimated,
            "launch_count": launches, "launch_count_estimated": duration_estimated,
            "model_attempt_count": len(attempts) if attempts or quality == "observed" else None,
            "observed_model_attempt_count": observed, "attempt_count_quality": quality,
        })

    def recover(self, live_tasks=()):
        events = self.repo.subscription_events()
        finished = {e.payload["run_id"] for e in events if e.kind == "subscription.usage"}
        resolved = {e.payload["run_id"] for e in events if e.kind in {"subscription.cooldown", "subscription.reset"}}
        for event in events:
            p = event.payload
            if (event.kind == "subscription.started" and p["task_id"] not in live_tasks
                    and (p["run_id"] not in finished or (p["probe"] and p["run_id"] not in resolved))):
                run = self.repo.get(Run, p["run_id"])
                if run.status == "pending" and p["run_id"] not in finished:
                    self.repo.finish_run(run.id, "failed")
                    self.repo.update_task(run.task_id, status="waiting_user")
                if run.status != "running":
                    if p["run_id"] in finished:
                        # Also repair a terminal probe recorded before this recovery rule existed.
                        self._finish_probe(event, clean=False)
                    else:
                        start = utc_time(p["started_at"])
                        self.finish(event, duration_s=max(0, (self.now() - start).total_seconds()),
                                    quality="unknown", duration_estimated=True)


class SubscriptionRun:
    def __init__(self, ledger, subscription, started, started_mono):
        self.ledger, self.subscription, self.started = ledger, subscription, started
        self.started_mono = started_mono
        self.launches = self.attempts = 0
        self.failure_seen = False
        self.stream_complete = False
        self.drained_at = None
        self.usage = None  # In-memory token/cost guards only; never persisted as API usage.

    def _event(self, kind, key, **data):
        p = self.started.payload
        return self.ledger.repo.subscription_event_once(self.started.conversation_id, "subscription." + kind,
            key, {"identity": p["identity"], "run_id": p["run_id"], "task_id": p["task_id"], **data})

    def launched(self):
        self.launches += 1
        self.stream_complete = False
        self.drained_at = None
        self._event("launch", f'{self.started.payload["run_id"]}:{self.launches}')

    def attempt(self, kind, observable):
        self.attempts += 1
        self._event("attempt", f'{self.started.payload["run_id"]}:{self.attempts}',
                    attempt=kind, observable=observable)

    def failed(self, reason, reset_hint):
        if self.failure_seen:
            return
        self.failure_seen = True
        state = self.ledger.state(self.subscription.identity)
        p = self.started.payload
        if state and state["probe_run_id"] != p["run_id"]:
            self._event("reinforced", p["run_id"], episode=state["episode"], reason=reason)
            return
        now = self.ledger.now()
        reset = self.subscription.reset_at
        if reset is None or reset <= now:
            hint = utc_time(reset_hint)
            reset = hint if hint is not None and now < hint <= now + timedelta(days=31) else None
        config_fix = reason in {"401", "403"} and reset is None
        if reset is None and not config_fix and self.subscription.cooldown_s is not None:
            reset = now + timedelta(seconds=self.subscription.cooldown_s)
        self._event("cooldown", p["run_id"], episode=p["run_id"], reason=reason,
                    previous_episode=state["episode"] if state else None,
                    reset_at=reset.isoformat() if reset is not None else None,
                    requires_config_fix=config_fix, conversation_id=self.started.conversation_id)

    def drained(self):
        self.drained_at = self.ledger.monotonic()

    def can_continue(self):
        return self.ledger.can_continue(self.started)

    def finish(self, *, clean=False, owner_gone=True):
        end = self.drained_at if self.drained_at is not None else self.ledger.monotonic()
        quality = "observed" if owner_gone and (self.stream_complete or not self.launches) else "unknown"
        self.ledger.finish(self.started, duration_s=max(0, end - self.started_mono) if owner_gone else None,
                           quality=quality, clean=clean and owner_gone and not self.failure_seen)
