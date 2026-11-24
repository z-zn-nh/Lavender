"""Metadata-only Gmail REST implementation of the mail provider contract."""

from __future__ import annotations

import re

from .email import HistoryExpired, MailDelta, MailMetadata
from .gmail_http import MailRequestError, gmail_get
from .gmail_oauth import GmailOAuth

_MAX_HISTORY_PAGES = 100


def _string(value: object) -> str:
    return value if isinstance(value, str) else ""


def _identifier(value: object, pattern: str = r"[A-Za-z0-9_-]{1,128}") -> str:
    text = _string(value)
    if not re.fullmatch(pattern, text):
        raise MailRequestError()
    return text


def _items(value: object) -> list:
    if not isinstance(value, list):
        raise MailRequestError()
    return value


def _object(value: object) -> dict:
    if not isinstance(value, dict):
        raise MailRequestError()
    return value


class GmailProvider:
    def __init__(self, oauth: GmailOAuth) -> None:
        self._oauth = oauth

    @property
    def credential_id(self) -> str | None:
        return self._oauth.credential_id

    def redactions(self) -> tuple[str, ...]:
        return self._oauth.secrets()

    async def _get(self, credential_id: str, path: str, params: dict) -> dict:
        token = await self._oauth.access(credential_id)
        try:
            return await gmail_get(path, params, token)
        except MailRequestError as error:
            if error.status != 401:
                raise
        token = await self._oauth.access(credential_id, rejected=token)
        try:
            return await gmail_get(path, params, token)
        except MailRequestError as error:
            if error.status == 401:
                await self._oauth.invalidate(credential_id)
            raise

    async def establish_baseline(self, credential_id: str) -> str:
        # messages.list has no historyId; anchor at the mailbox's current position after listing.
        await self._get(credential_id, "/messages", {"maxResults": 1, "fields": "messages(id)"})
        profile = await self._get(credential_id, "/profile", {"fields": "historyId"})
        return _identifier(profile.get("historyId"), r"[0-9]{1,32}")

    async def list_incremental(self, credential_id: str, history_id: str) -> MailDelta:
        params = {"startHistoryId": _identifier(history_id, r"[0-9]{1,32}"), "historyTypes": "messageAdded",
                  "maxResults": 500, "fields": "history(messagesAdded(message(id)),id),historyId,nextPageToken"}
        seen: set[str] = set()
        messages: dict[str, None] = {}
        for _ in range(_MAX_HISTORY_PAGES):
            try:
                page = await self._get(credential_id, "/history", params)
            except MailRequestError as error:
                if error.status != 404:
                    raise
                break
            for change in _items(page.get("history", [])):
                for added in _items(_object(change).get("messagesAdded", [])):
                    message_id = _identifier(_object(_object(added).get("message")).get("id"))
                    messages[message_id] = None
            if "nextPageToken" not in page:
                cursor = _identifier(page.get("historyId"), r"[0-9]{1,32}")
                if int(cursor) < int(history_id):
                    raise MailRequestError()
                return MailDelta(cursor, tuple(messages))
            token = page["nextPageToken"]
            if not isinstance(token, str) or not 0 < len(token) <= 4096 or not token.isascii() or token in seen:
                raise MailRequestError()
            seen.add(token)
            params["pageToken"] = token
        else:
            raise MailRequestError()
        raise HistoryExpired()

    async def get_metadata(self, credential_id: str, message_id: str) -> MailMetadata | None:
        message_id = _identifier(message_id)
        try:
            data = await self._get(credential_id, f"/messages/{message_id}", {
                "format": "metadata", "metadataHeaders": ("From", "To", "Subject", "Date"),
                "fields": "id,threadId,labelIds,snippet,internalDate,payload(headers(name,value))",
            })
        except MailRequestError as error:
            if error.status == 404:
                return None  # Deleted between history and metadata retrieval.
            raise
        if data.get("id") != message_id:
            raise MailRequestError()
        thread_id = _identifier(data.get("threadId"))
        headers: dict[str, str] = {}
        for header in _items(_object(data.get("payload", {})).get("headers", [])):
            item = _object(header)
            headers.setdefault(_string(item.get("name")).lower(), _string(item.get("value")))
        return MailMetadata(
            message_id=message_id, thread_id=thread_id, sender=headers.get("from", ""),
            recipient=headers.get("to", ""), subject=headers.get("subject", ""), date=headers.get("date", ""),
            snippet=_string(data.get("snippet")), internal_date=_string(data.get("internalDate")),
            label_ids=tuple(item for item in _items(data.get("labelIds", [])) if isinstance(item, str)),
            url=f"https://mail.google.com/mail/u/0/#inbox/{thread_id}",
        )
