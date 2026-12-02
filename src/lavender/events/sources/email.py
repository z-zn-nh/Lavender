"""Read-only mail events over the shared external receipt pipeline."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
import re
from typing import TYPE_CHECKING, Protocol
import unicodedata

from lavender.model.budget import BudgetBlocked
from lavender.model.rate_limit import ProviderWaitCancelled, TaskUsagePaused
from lavender.models.common import utcnow

from ..judge import Judge
from ..models import MailPollState, SourceEvent, SourceEventRecord
from ..pipeline import ingest
from .gmail_http import MailRequestError

if TYPE_CHECKING:
    from lavender.db import Repository

MIN_INTERVAL = 60
SNIPPET_LIMIT = 400


@dataclass(frozen=True)
class MailDelta:
    history_id: str
    message_ids: tuple[str, ...]


@dataclass(frozen=True)
class MailMetadata:
    message_id: str
    thread_id: str
    sender: str = ""
    recipient: str = ""
    subject: str = ""
    date: str = ""
    snippet: str = ""
    label_ids: tuple[str, ...] = ()
    internal_date: str = ""
    url: str = ""


class HistoryExpired(Exception):
    pass


class MailProvider(Protocol):
    @property
    def credential_id(self) -> str | None: ...

    def redactions(self) -> tuple[str, ...]: ...

    async def establish_baseline(self, credential_id: str) -> str: ...

    async def list_incremental(self, credential_id: str, history_id: str) -> MailDelta: ...

    async def get_metadata(self, credential_id: str, message_id: str) -> MailMetadata | None: ...


def _safe_text(value: str, secrets: set[str], limit: int) -> str:
    sensitive = sorted(secrets, key=len, reverse=True)
    pattern = "|".join(re.escape(secret) for secret in sensitive)
    if pattern:
        value = re.sub(pattern, "[redacted]", value)
    value = "".join(" " if unicodedata.category(c) in {"Cc", "Cf", "Cs", "Zl", "Zp"} else c for c in value)
    return value.strip()[:limit]


class MailboxSource:
    name = "email"

    def __init__(self, provider: MailProvider) -> None:
        self.provider = provider
        self._polling = False

    def status(self, repo: Repository, auth_status: str) -> dict:
        credential_id = self.provider.credential_id
        if credential_id is None:
            return {"enabled": False, "status": "disabled", "authorization": auth_status}
        state = repo.mail_poll_state()
        if state.credential_id != credential_id:
            state = MailPollState(next_poll_at=state.next_poll_at)
        return {"enabled": True, "authorization": auth_status,
                **state.model_dump(mode="json", exclude={"credential_id", "history_id", "failures"})}

    def due(self, repo: Repository, now: datetime) -> bool:
        if self.provider.credential_id is None or self._polling:
            return False
        deadline = repo.mail_poll_state().next_poll_at
        return deadline is None or now >= deadline

    async def poll(self, repo: Repository, *, judge: Judge | None = None, main_judge: Judge | None = None,
                   now: datetime | None = None, clock: Callable[[], datetime] = utcnow,
                   should_continue: Callable[[], bool] = lambda: True) -> list[SourceEventRecord]:
        started = now or clock()
        credential_id = self.provider.credential_id
        if credential_id is None or not should_continue() or not self.due(repo, started):
            return []
        state = repo.mail_poll_state()
        if state.credential_id != credential_id:
            state = MailPollState(credential_id=credential_id)
        secrets = set(self.provider.redactions())
        results: list[SourceEventRecord] = []

        def active() -> bool:
            return should_continue() and self.provider.credential_id == credential_id

        def save(**changes) -> None:
            repo.save_mail_poll_state(state.model_copy(update=changes))

        def backoff(error: MailRequestError) -> None:
            finished = now or clock()
            delay = min(3600, MIN_INTERVAL * 2 ** min(state.failures, 6))
            deadline = finished + timedelta(seconds=delay)
            retry = error.retry_after
            if isinstance(retry, timedelta):
                retry = finished + retry
            save(status="backoff" if error.limited or error.status == 429 or
                 (error.status is not None and 500 <= error.status < 600) else "failed",
                 http_status=error.status, failures=state.failures + 1,
                 next_poll_at=max(deadline, retry) if retry is not None else deadline)

        self._polling = True
        try:
            save(status="interrupted", http_status=None, next_poll_at=started + timedelta(seconds=MIN_INTERVAL))
            history_id = state.history_id
            status = "baseline"
            delta = None
            if history_id is not None:
                try:
                    delta = await self.provider.list_incremental(credential_id, history_id)
                    history_id = delta.history_id
                    status = "unchanged"
                except HistoryExpired:
                    history_id = None
                    status = "rebaselined"
            if not active():
                return results
            if history_id is None:
                history_id = await self.provider.establish_baseline(credential_id)
            secrets.update(self.provider.redactions())
            if any(secret in history_id for secret in secrets):
                raise MailRequestError()
            if delta is not None:
                for message_id in dict.fromkeys(delta.message_ids):
                    if not active():
                        return results
                    metadata = await self.provider.get_metadata(credential_id, message_id)
                    if not active():
                        return results
                    secrets.update(self.provider.redactions())
                    if metadata is None or any(secret in message_id for secret in secrets):
                        continue
                    event = SourceEvent(
                        source=self.name, external_id=message_id, received_at=started,
                        author=_safe_text(metadata.sender, secrets, 300),
                        title=_safe_text(metadata.subject, secrets, 600),
                        body=_safe_text(metadata.snippet, secrets, SNIPPET_LIMIT),
                        url=metadata.url if not any(secret in metadata.url for secret in secrets) else "",
                    )
                    try:
                        record = await ingest(repo, event, judge=judge, main_judge=main_judge, now=started,
                                              _delivery_allowed=lambda: self.provider.credential_id == credential_id)
                    except (BudgetBlocked, ProviderWaitCancelled, TaskUsagePaused):
                        continue  # The pipeline already recorded an explicit retry in the inbox.
                    if not active():
                        return results
                    if record.stage != "dropped":
                        results.append(record)
                status = "processed" if results else "unchanged"
            if active():
                save(history_id=history_id, status=status, http_status=200, failures=0,
                     next_poll_at=(now or clock()) + timedelta(seconds=MIN_INTERVAL))
        except MailRequestError as error:
            if active():
                backoff(error)
        except Exception:
            # Never propagate provider response text into scheduler diagnostics.
            if active():
                backoff(MailRequestError())
        finally:
            self._polling = False
        return results
