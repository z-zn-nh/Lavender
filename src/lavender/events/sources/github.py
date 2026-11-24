"""Read-only GitHub notifications, with a durable baseline and conditional polling."""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Mapping
from datetime import UTC, datetime, timedelta
from email.utils import format_datetime, parsedate_to_datetime
import json
import os
import re
from typing import TYPE_CHECKING
from urllib.parse import parse_qs, quote, unquote, urlencode, urlsplit
from weakref import WeakSet

from lavender.external_fetch import FetchResult, fetch_authenticated
from lavender.model.budget import BudgetBlocked
from lavender.model.rate_limit import ProviderWaitCancelled, TaskUsagePaused
from lavender.models.common import utcnow

from ..judge import Judge
from ..models import GitHubPollState, SourceEvent, SourceEventRecord, valid_github_thread
from ..pipeline import ingest

if TYPE_CHECKING:
    from lavender.db import Repository

TOKEN_ENV = "LAVENDER_GITHUB_TOKEN"
PARTICIPATING_ENV = "LAVENDER_GITHUB_PARTICIPATING"
ENDPOINT = "https://api.github.com/notifications"
MIN_INTERVAL = 60
MAX_PAGES = 20
Fetch = Callable[[str, dict[str, str]], FetchResult]
_in_flight: WeakSet[Repository] = WeakSet()


def fetch_response(url: str, headers: dict[str, str]) -> FetchResult:
    return fetch_authenticated(url, timeout=15, max_bytes=2 * 1024 * 1024, headers=headers,
                               return_statuses=frozenset({401, 403, 429}))


def _number(value: str | None) -> int | None:
    return int(value.strip()) if value and re.fullmatch(r"[0-9]{1,10}", value.strip()) else None


def _http_date(value: str | None) -> datetime | None:
    if not value or len(value) > 128 or any(not 32 <= ord(c) <= 126 for c in value):
        return None
    try:
        date = parsedate_to_datetime(value)
        return date.astimezone(UTC) if date.tzinfo else None
    except (TypeError, ValueError, OverflowError):
        return None


def _retry_at(response: FetchResult, now: datetime) -> datetime | None:
    header = response.headers.get("Retry-After")
    seconds = _number(header)
    if seconds is not None:
        return now + timedelta(seconds=seconds)
    retry = _http_date(header)
    if retry is not None:
        return retry
    if response.headers.get("X-RateLimit-Remaining") == "0":
        epoch = _number(response.headers.get("X-RateLimit-Reset"))
        if epoch is not None:
            retry = datetime(1970, 1, 1, tzinfo=UTC) + timedelta(seconds=epoch)
            if retry > now:
                return retry
    return None


def _next_page(response: FetchResult, page: int) -> bool:
    links = response.headers.get_all("Link", [])
    for header in links:
        match = re.search(r'<([^<>]+)>\s*;\s*rel="next"', header)
        if match:
            parsed = urlsplit(match[1])
            if (parsed.scheme, parsed.netloc, parsed.path) != ("https", "api.github.com", "/notifications"):
                raise ValueError("unexpected GitHub pagination origin")
            if parse_qs(parsed.query).get("page") != [str(page + 1)]:
                raise ValueError("unexpected GitHub page number")
            if page >= MAX_PAGES:
                raise ValueError("GitHub notification page limit reached")
            return True
    return False


def _string(value: object) -> str:
    return value if isinstance(value, str) else ""


def _web_url(repository: str, subject_url: str, kind: str) -> str:
    if not re.fullmatch(r"[\w.-]+/[\w.-]+", repository, re.ASCII) or any(
            part in {".", ".."} for part in repository.split("/")):
        return ""
    base = f"https://github.com/{repository}"
    fallback = {"Release": "/releases", "CheckSuite": "/actions", "CheckRun": "/actions",
                "WorkflowRun": "/actions", "RepositoryVulnerabilityAlert": "/security/dependabot"}
    try:
        url = urlsplit(subject_url)
    except ValueError:
        return base + fallback.get(kind, "")
    parts = url.path.split("/")
    if (url.scheme, url.netloc) == ("https", "api.github.com") and len(parts) >= 6 and (
            parts[:2] == ["", "repos"] and "/".join(parts[2:4]).lower() == repository.lower()):
        resource, ident = parts[4:6]
        if len(parts) == 6 and re.fullmatch(r"[0-9]+", ident):
            route = {"issues": "issues", "pulls": "pull", "discussions": "discussions", "advisories": "security/advisories"}
            if resource in route:
                return f"{base}/{route[resource]}/{ident}"
        if len(parts) == 6 and resource == "commits" and re.fullmatch(r"[a-fA-F0-9]{7,64}", ident):
            return f"{base}/commit/{ident}"
        if resource == "releases" and ident == "tags" and len(parts) >= 7:
            tag = unquote("/".join(parts[6:]))
            if tag and tag not in {".", ".."}:
                return f"{base}/releases/tag/{quote(tag, safe='')}"
        if resource == "actions" and ident == "runs" and len(parts) == 7 and re.fullmatch(r"[0-9]+", parts[6]):
            return f"{base}/actions/runs/{parts[6]}"
    return base + fallback.get(kind, "")


def _event(item: object, *, now: datetime, token: str) -> SourceEvent | None:
    if not isinstance(item, dict):
        return None
    thread = _string(item.get("id"))
    if not valid_github_thread(thread):
        return None
    try:
        updated = datetime.fromisoformat(_string(item.get("updated_at")))
        if updated.tzinfo is None:
            return None
        stamp = updated.astimezone(UTC).isoformat()
    except (ValueError, OverflowError):
        return None
    external_id = f"{thread}:{stamp}"
    if token in external_id:
        return None
    repo = item.get("repository")
    subject = item.get("subject")
    repository = _string(repo.get("full_name")) if isinstance(repo, dict) else ""
    subject = subject if isinstance(subject, dict) else {}
    kind, title = _string(subject.get("type")), _string(subject.get("title"))
    reason = _string(item.get("reason"))
    url = _web_url(repository, _string(subject.get("url")), kind)

    def clean(value: str, limit: int) -> str:
        return value.replace(token, "[redacted]")[:limit]

    url = "" if token in url or token in unquote(url) else url
    body = (f"Repository: {clean(repository, 300)}\nType: {clean(kind, 100)}\n"
            f"Reason: {clean(reason, 100)}\nUpdated: {stamp}")
    return SourceEvent(source="github", external_id=external_id, thread_key=thread,
                       title=clean(title, 600), body=body, url=url, received_at=now)


class GitHubNotificationsSource:
    name = "github"

    def __init__(self, token: str | None = None, *, participating: bool = False,
                 fetch: Fetch | None = None) -> None:
        self._token = token if token and all(33 <= ord(c) <= 126 for c in token) else None
        self._disabled = "invalid_token_config" if token else "missing_token"
        self.participating = participating
        self.fetch = fetch

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None, *, fetch: Fetch | None = None
                 ) -> GitHubNotificationsSource:
        values = os.environ if env is None else env
        participating = values.get(PARTICIPATING_ENV, "").strip().lower() in {"1", "true", "yes", "on"}
        return cls(values.get(TOKEN_ENV), participating=participating, fetch=fetch)

    def status(self, repo: Repository) -> dict:
        if self._token is None:
            return {"enabled": False, "status": "disabled", "reason": self._disabled,
                    "participating": self.participating}
        state = repo.github_poll_state(self.participating)
        return {"enabled": True, "participating": self.participating,
                **state.model_dump(mode="json", exclude={"baseline", "last_modified", "failures"})}

    def due(self, repo: Repository, now: datetime) -> bool:
        if self._token is None or repo in _in_flight:
            return False
        # The validator and baseline belong to the filter; GitHub throttles the account.
        deadlines = [state.next_poll_at for state in
                     (repo.github_poll_state(False), repo.github_poll_state(True))
                     if state.next_poll_at is not None]
        return not deadlines or now >= max(deadlines)

    async def poll(self, repo: Repository, *, judge: Judge | None = None, main_judge: Judge | None = None,
                   now: datetime | None = None, should_continue: Callable[[], bool] = lambda: True
                   ) -> list[SourceEventRecord]:
        token = self._token
        now = now or utcnow()
        if token is None or not should_continue() or not self.due(repo, now):
            return []
        participating = self.participating
        state = repo.github_poll_state(participating)
        interval = state.poll_interval

        def save(**changes) -> None:
            repo.save_github_poll_state(participating, state.model_copy(update=changes))

        def backoff(code: int | None = None, retry: datetime | None = None) -> None:
            delay = min(3600, MIN_INTERVAL * 2 ** min(state.failures, 6))
            deadline = max(now + timedelta(seconds=interval), retry or now + timedelta(seconds=delay))
            save(status="backoff" if code in {403, 429} else "failed", http_status=code,
                 poll_interval=interval, next_poll_at=deadline, failures=state.failures + 1)

        save(status="interrupted", http_status=None, next_poll_at=now + timedelta(seconds=interval))
        _in_flight.add(repo)
        transfer: asyncio.Task[FetchResult] | None = None
        results: list[SourceEventRecord] = []
        try:
            events: dict[str, SourceEvent] = {}
            validator = None
            page = 1
            while should_continue():
                params = urlencode({"participating": str(participating).lower(), "per_page": 50, "page": page})
                url = f"{ENDPOINT}?{params}"
                headers = {"Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json",
                           "X-GitHub-Api-Version": "2022-11-28"}
                if page == 1 and state.last_modified:
                    headers["If-Modified-Since"] = state.last_modified
                transfer = asyncio.create_task(asyncio.to_thread(self.fetch or fetch_response, url, headers))
                response = await asyncio.shield(transfer)
                if not should_continue():
                    return results
                advertised = _number(response.headers.get("X-Poll-Interval"))
                if advertised is not None:
                    interval = max(MIN_INTERVAL, advertised) if page == 1 else max(interval, advertised)
                if response.status == 304 or response.not_modified:
                    if page != 1 or not state.last_modified or state.baseline is None:
                        raise ValueError("unexpected GitHub 304")
                    save(status="unchanged", http_status=304, poll_interval=interval, failures=0,
                         next_poll_at=now + timedelta(seconds=interval))
                    return []
                if response.status != 200:
                    backoff(response.status, _retry_at(response, now))
                    return []
                if page == 1:
                    modified = _http_date(response.headers.get("Last-Modified"))
                    validator = format_datetime(modified, usegmt=True) if modified else None
                items = json.loads(response.body)
                if not isinstance(items, list) or response.truncated:
                    raise ValueError("invalid GitHub notification list")
                for item in items:
                    event = _event(item, now=now, token=token)
                    if event is not None:
                        events.setdefault(event.external_id, event)
                if not _next_page(response, page):
                    break
                page += 1
            if not should_continue():
                return results
            status = "baseline"
            baseline = state.baseline
            if baseline is None:
                baseline = sorted(events)
            else:
                old = set(baseline)
                for key, event in events.items():
                    if not should_continue():
                        return results
                    if key in old:
                        continue
                    try:
                        record = await ingest(repo, event, judge=judge, main_judge=main_judge, now=now,
                                              _github_thread=event.thread_key)
                    except (BudgetBlocked, ProviderWaitCancelled, TaskUsagePaused):
                        continue  # The shared inbox already holds the explicit retry.
                    if record.stage != "dropped":
                        results.append(record)
                status = "processed" if results else "unchanged"
            save(status=status, baseline=baseline, http_status=200, last_modified=validator,
                 poll_interval=interval, next_poll_at=now + timedelta(seconds=interval), failures=0)
            return results
        except Exception:
            if should_continue():
                backoff()  # Do not propagate transport exceptions, headers, or response bodies.
            return results
        finally:
            if transfer is not None and not transfer.done():
                def release(done: asyncio.Task[FetchResult]) -> None:
                    _in_flight.discard(repo)
                    if not done.cancelled():
                        done.exception()
                transfer.add_done_callback(release)
            else:
                _in_flight.discard(repo)
