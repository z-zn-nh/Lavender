"""Desktop OAuth for Gmail, with an ephemeral IPv4 loopback callback."""

from __future__ import annotations

import asyncio
from base64 import urlsafe_b64encode
from contextlib import suppress
from dataclasses import dataclass, field
import hashlib
import os
from pathlib import Path
import secrets
from time import monotonic
from urllib.parse import parse_qs, urlencode, urlsplit

from .gmail_http import MailRequestError, token_request
from .mail_credentials import Credential, CredentialStore, valid_secret

CLIENT_ID_ENV = "LAVENDER_GMAIL_CLIENT_ID"
CLIENT_SECRET_ENV = "LAVENDER_GMAIL_CLIENT_SECRET"
SCOPE = "https://www.googleapis.com/auth/gmail.readonly"
AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
CALLBACK_PATH = "/oauth/gmail/callback"
AUTH_TIMEOUT = 300


class OAuthUnavailable(Exception):
    """An OAuth operation could not proceed; never include upstream details."""


@dataclass
class _Consent:
    state: str = field(repr=False)
    verifier: str = field(repr=False)
    server: asyncio.Server | None = field(default=None, repr=False)
    timer: asyncio.TimerHandle | None = field(default=None, repr=False)
    authority: str = ""

    @property
    def redirect(self) -> str:
        return f"http://{self.authority}{CALLBACK_PATH}"


class GmailOAuth:
    def __init__(self, directory: Path, client_id: str | None = None, client_secret: str | None = None) -> None:
        self._client_id = client_id if valid_secret(client_id) else None
        self._client_secret = client_secret if valid_secret(client_secret) else None
        self._store = CredentialStore(directory)
        self._credential: Credential | None = None
        self._access: str | None = None
        self._expires_at = 0.0
        self._consent: _Consent | None = None
        self._exchanging = False
        self._connections: set[asyncio.StreamWriter] = set()
        self._lock = asyncio.Lock()
        self._closed = False
        self._state = "unconfigured"
        if self._client_id and self._client_secret:
            self._state = "unauthorized"
            try:
                self._credential = self._store.load()
            except OSError:
                self._state = "storage_error"

    @classmethod
    def from_env(cls, directory: Path) -> GmailOAuth:
        return cls(directory, os.environ.pop(CLIENT_ID_ENV, None), os.environ.pop(CLIENT_SECRET_ENV, None))

    @property
    def credential_id(self) -> str | None:
        return self._credential.id if self._credential is not None else None

    @property
    def status(self) -> str:
        if self._consent is not None or self._exchanging:
            return "authorizing"
        return "authorized" if self._credential is not None else self._state

    def secrets(self) -> tuple[str, ...]:
        return tuple(value for value in (self._client_id, self._client_secret, self._access,
                                         self._credential.refresh if self._credential else None) if value)

    def _end_consent(self, consent: _Consent) -> None:
        if consent.timer is not None:
            consent.timer.cancel()
        if consent.server is not None:
            consent.server.close()
        if self._consent is consent:
            self._consent = None

    async def start(self) -> str:
        async with self._lock:
            if self._closed or not self._client_id or not self._client_secret or self._credential is not None:
                raise OAuthUnavailable("mail authorization is not available")
            if self._consent is not None:
                self._end_consent(self._consent)
            consent = _Consent(secrets.token_urlsafe(32), secrets.token_urlsafe(48))

            async def callback(reader, writer):
                await self._callback(consent, reader, writer)

            try:
                consent.server = await asyncio.start_server(callback, "127.0.0.1", 0, limit=16 * 1024)
            except OSError:
                consent.server = None
            if consent.server is None:
                raise OAuthUnavailable("mail callback could not listen")
            consent.authority = f"127.0.0.1:{consent.server.sockets[0].getsockname()[1]}"
            consent.timer = asyncio.get_running_loop().call_later(AUTH_TIMEOUT, self._end_consent, consent)
            self._consent = consent
            self._state = "unauthorized"
            challenge = urlsafe_b64encode(hashlib.sha256(consent.verifier.encode("ascii")).digest()).rstrip(b"=")
            return f"{AUTH_URL}?" + urlencode({
                "client_id": self._client_id, "redirect_uri": consent.redirect, "response_type": "code",
                "scope": SCOPE, "access_type": "offline", "prompt": "consent", "state": consent.state,
                "code_challenge": challenge, "code_challenge_method": "S256",
            })

    async def _callback(self, consent: _Consent, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        self._connections.add(writer)
        try:
            status, text = "400 Bad Request", "Invalid mail authorization callback."
            try:
                async with asyncio.timeout(5):
                    request = await reader.readuntil(b"\r\n\r\n")
                params = _callback_params(request, consent)
                if params is not None:
                    async with self._lock:
                        if self._consent is consent and not self._closed:
                            self._end_consent(consent)  # One valid state, one exchange, even on failure.
                            code = params.get("code", [None])[0]
                            if "error" not in params and valid_secret(code):
                                self._exchanging = True
                                try:
                                    exchanged = await self._exchange(code, consent)
                                finally:
                                    self._exchanging = False
                                if exchanged:
                                    status, text = "200 OK", "Mail authorized. You can close this tab."
                                else:
                                    status, text = "502 Bad Gateway", "Mail authorization failed. Start again in Lavender."
                            else:
                                self._state = "unauthorized"
            except (OSError, ValueError, asyncio.IncompleteReadError, asyncio.LimitOverrunError):
                pass
            body = text.encode("ascii")
            writer.write((f"HTTP/1.1 {status}\r\nContent-Type: text/plain; charset=utf-8\r\n"
                          "Cache-Control: no-store\r\nReferrer-Policy: no-referrer\r\nConnection: close\r\n"
                          f"Content-Length: {len(body)}\r\n\r\n").encode("ascii") + body)
            with suppress(OSError):
                async with asyncio.timeout(2):
                    await writer.drain()
        except OSError:
            pass
        finally:
            self._connections.discard(writer)
            writer.close()

    async def _exchange(self, code: str, consent: _Consent) -> bool:
        try:
            value = await self._token({"grant_type": "authorization_code", "code": code,
                                       "redirect_uri": consent.redirect, "code_verifier": consent.verifier})
            refresh = value.get("refresh_token")
            if not valid_secret(refresh):
                raise MailRequestError()
            credential = Credential(secrets.token_hex(16), refresh)
            self._store.save(credential)
        except MailRequestError:
            self._state = "authorization_failed"
            return False
        except OSError:
            self._state = "storage_error"
            return False
        self._credential = credential
        self._cache_access(value)
        return True

    async def _token(self, fields: dict[str, str]) -> dict:
        value = await token_request({**fields, "client_id": self._client_id, "client_secret": self._client_secret})
        expires = value.get("expires_in")
        token_type = value.get("token_type")
        if (not valid_secret(value.get("access_token")) or type(expires) is not int or not 0 < expires <= 86400
                or not isinstance(token_type, str) or token_type.lower() != "bearer"
                or ("scope" in value and value["scope"] != SCOPE)):
            raise MailRequestError()
        return value

    def _cache_access(self, value: dict) -> str:
        self._access = value["access_token"]
        self._expires_at = monotonic() + max(1, value["expires_in"] - 30)
        return self._access

    async def access(self, credential_id: str, *, rejected: str | None = None) -> str:
        async with self._lock:
            credential = self._credential
            if self._closed or credential is None or credential.id != credential_id:
                raise MailRequestError()
            if self._access and self._access != rejected and monotonic() < self._expires_at:
                return self._access
            self._access = None
            try:
                value = await self._token({"grant_type": "refresh_token", "refresh_token": credential.refresh})
            except MailRequestError as exc:
                if exc.invalid_grant:
                    self._forget("reauthorization_required")
                raise
            if "refresh_token" in value:
                refresh = value["refresh_token"]
                if not valid_secret(refresh):
                    raise MailRequestError()
                rotated = Credential(credential.id, refresh)
                try:
                    self._store.save(rotated)
                except OSError:
                    self._state = "storage_error"
                    self._credential = None
                if self._credential is None:
                    raise MailRequestError()
                self._credential = rotated
            return self._cache_access(value)

    def _forget(self, state: str) -> None:
        self._credential = self._access = None
        self._state = state
        try:
            self._store.remove()
        except OSError:
            self._state = "storage_error"

    async def invalidate(self, credential_id: str) -> None:
        async with self._lock:
            if self.credential_id == credential_id:
                self._forget("reauthorization_required")

    async def revoke(self) -> bool:
        async with self._lock:
            if self._consent is not None:
                self._end_consent(self._consent)
            self._forget("unauthorized" if self._client_id and self._client_secret else "unconfigured")
            return self._state != "storage_error"

    async def close(self) -> None:
        async with self._lock:
            self._closed = True
            if self._consent is not None:
                self._end_consent(self._consent)
            for writer in self._connections:
                writer.close()
            self._access = None
            self._credential = None


def _callback_params(request: bytes, consent: _Consent) -> dict[str, list[str]] | None:
    first, *headers = request.decode("ascii").split("\r\n")
    method, target, version = first.split(" ")
    hosts = [line.partition(":")[2].strip() for line in headers
             if line.partition(":")[0].lower() == "host"]
    if (method != "GET" or version not in {"HTTP/1.0", "HTTP/1.1"} or hosts != [consent.authority]
            or any(not 33 <= ord(c) <= 126 for c in target)):
        return None
    parsed = urlsplit(target)
    if parsed.scheme or parsed.netloc or parsed.path != CALLBACK_PATH or parsed.fragment:
        return None
    params = parse_qs(parsed.query, keep_blank_values=True, max_num_fields=20)
    state = params.get("state", [])
    if (len(state) != 1 or not secrets.compare_digest(state[0].encode("utf-8"), consent.state.encode("ascii"))
            or any(len(params.get(key, [])) > 1 for key in ("code", "error"))
            or ("code" in params) == ("error" in params)):
        return None
    return params
