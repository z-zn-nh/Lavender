"""Fixed Google endpoints over Lavender's pinned, bounded HTTPS transport."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
from email.utils import parsedate_to_datetime
import json
import re
from urllib.parse import urlencode

from lavender.external_fetch import fetch_authenticated

TOKEN_URL = "https://oauth2.googleapis.com/token"
GMAIL_URL = "https://gmail.googleapis.com/gmail/v1/users/me"


class MailRequestError(Exception):
    def __init__(self, status: int | None = None, *, limited: bool = False, invalid_grant: bool = False,
                 retry_after: timedelta | datetime | None = None) -> None:
        super().__init__("mail request failed")
        self.status = status
        self.limited = limited
        self.invalid_grant = invalid_grant
        self.retry_after = retry_after


def _retry_after(raw: str | None) -> timedelta | datetime | None:
    value = (raw or "").strip()
    if re.fullmatch(r"[0-9]{1,10}", value):
        return timedelta(seconds=int(value))
    if not value or len(value) > 128 or not value.isascii():
        return None
    try:
        stamp = parsedate_to_datetime(value)
        return stamp.astimezone(UTC) if stamp.tzinfo else None
    except (TypeError, ValueError, OverflowError):
        return None


def _object(body: bytes) -> dict | None:
    try:
        value = json.loads(body)
        return value if isinstance(value, dict) else None
    except (ValueError, RecursionError):
        return None


def _request(url: str, *, token: str | None, form: dict[str, str] | None) -> dict:
    headers = {"Accept": "application/json"}
    if token is not None:
        headers["Authorization"] = f"Bearer {token}"
    if form is not None:
        headers["Content-Type"] = "application/x-www-form-urlencoded"
    try:
        response = fetch_authenticated(
            url, timeout=15, max_bytes=64 * 1024 if form is not None else 2 * 1024 * 1024,
            headers=headers, form=urlencode(form).encode("ascii") if form is not None else None,
            return_statuses=frozenset({400, 401, 403, 404, 429, *range(500, 600)}),
            read_error_statuses=frozenset({400} if form is not None else {403}),
        )
    except Exception:
        response = None  # Drop wire exceptions (which may include headers, URLs or credentials).
    if response is None:
        raise MailRequestError()
    value = None if response.truncated else _object(response.body)
    if response.status == 200 and value is not None:
        return value
    error = (value or {}).get("error")
    reasons = error.get("errors") if isinstance(error, dict) else None
    limited = response.status == 403 and isinstance(reasons, list) and any(
        isinstance(reason, dict) and reason.get("reason") in ("rateLimitExceeded", "userRateLimitExceeded")
        for reason in reasons)
    raise MailRequestError(response.status, limited=limited,
                           invalid_grant=form is not None and response.status == 400 and error == "invalid_grant",
                           retry_after=_retry_after(response.headers.get("Retry-After")))


async def token_request(form: dict[str, str]) -> dict:
    return await asyncio.to_thread(_request, TOKEN_URL, token=None, form=form)


async def gmail_get(path: str, params: dict, token: str) -> dict:
    url = f"{GMAIL_URL}{path}?{urlencode(params, doseq=True)}"
    return await asyncio.to_thread(_request, url, token=token, form=None)
