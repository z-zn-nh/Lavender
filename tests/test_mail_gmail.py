"""Offline Gmail coverage. Only the temporary IPv4 callback uses a real socket."""

import asyncio
from base64 import urlsafe_b64encode
from contextlib import closing
from datetime import UTC, datetime, timedelta
from email.utils import format_datetime
import hashlib
import json
import logging
import os
import stat
import subprocess
from urllib.parse import parse_qs, urlencode, urlsplit

import httpx
import pytest

from lavender.db import Repository
from lavender.db import schema
from lavender.events.sources import gmail_http, gmail_oauth
from lavender.events.sources.email import MailboxSource, SNIPPET_LIMIT
from lavender.events.sources.gmail import GmailProvider
from lavender.events.sources.gmail_oauth import CLIENT_ID_ENV, CLIENT_SECRET_ENV, GmailOAuth, SCOPE
from lavender.events.sources.mail_credentials import Credential, CredentialStore
from lavender.server import create_app
from lavender.tasks import Scheduler

from test_external_fetch import PUBLIC, fake_http, response

CLIENT_ID = "offline-gmail-client-id.apps.googleusercontent.com"
CLIENT_SECRET = "offline-gmail-client-secret"
REFRESH = "offline-refresh-token"
ACCESS = "offline-first-access-token"
SECOND = "offline-next-access-token"
CODE = "offline-auth-code/with+chars"
KEY = "a" * 32
NOW = datetime(2026, 1, 2, tzinfo=UTC)


@pytest.fixture(autouse=True)
def google_offline(fake_http):
    fake_http.answers.update({"gmail.googleapis.com": [PUBLIC], "oauth2.googleapis.com": [PUBLIC]})


@pytest.fixture
def directory(tmp_path):
    return tmp_path / ".lavender" / "gmail"


@pytest.fixture
async def authorized(directory):
    CredentialStore(directory).save(Credential(KEY, REFRESH))
    oauth = GmailOAuth(directory, CLIENT_ID, CLIENT_SECRET)
    try:
        yield oauth, MailboxSource(GmailProvider(oauth))
    finally:
        await oauth.close()


def at(seconds):
    return NOW + timedelta(seconds=seconds)


def wire(data=None, *, status=200, headers=()):
    return response(json.dumps({} if data is None else data).encode(), status=status, headers=headers)


def token(access=ACCESS, *, expires=3600, refresh=None, scope=SCOPE):
    return wire({"access_token": access, "expires_in": expires, "token_type": "Bearer", "scope": scope,
                 **({"refresh_token": refresh} if refresh else {})})


def profile(cursor):
    return wire({"historyId": cursor})


def history(cursor, *ids, page=None):
    return wire({"historyId": cursor, "history": [{"messagesAdded": [{"message": {"id": i}} for i in ids]}],
                 **({"nextPageToken": page} if page else {})})


def message(message_id, *, snippet="summary", subject="Subject", sender="Sender <me@example.test>"):
    return wire({"id": message_id, "threadId": "thread_42", "snippet": snippet,
                 "labelIds": ["INBOX"], "internalDate": "1767312000000",
                 "payload": {"headers": [{"name": key, "value": value} for key, value in (
                     ("From", sender), ("To", "to@example.test"), ("Subject", subject), ("Date", "Friday"))],
                     "body": {"data": "do not store the full body"}, "parts": [{"body": {"attachmentId": "sample"}}]}})


def sent(fake_http):
    """http.client may send the request head and form body separately."""
    requests = []
    for chunk in fake_http.sent:
        if chunk.startswith((b"POST /", b"GET /")):
            requests.append(chunk)
        else:
            requests[-1] += chunk
    for request in requests:
        header, body = request.decode("ascii").split("\r\n\r\n", 1)
        method, target, _ = header.splitlines()[0].split()
        url = urlsplit(target)
        yield method, url.path, parse_qs(url.query), parse_qs(body), header


async def callback(redirect, *, host=None, target=None, **query):
    uri = urlsplit(redirect)
    assert uri.scheme == "http" and uri.hostname == "127.0.0.1" and uri.port
    reader, writer = await asyncio.open_connection("127.0.0.1", uri.port)
    try:
        path = target or uri.path
        writer.write(f"GET {path}?{urlencode(query, doseq=True)} HTTP/1.1\r\n"
                     f"Host: {host or uri.netloc}\r\nConnection: close\r\n\r\n".encode("ascii"))
        await writer.drain()
        return await asyncio.wait_for(reader.read(), timeout=10)
    finally:
        writer.close()
        await writer.wait_closed()


async def test_authorize_pkce_loopback_rejects_wrong_state_host_path_and_replay(directory, fake_http):
    oauth = GmailOAuth(directory, CLIENT_ID, CLIENT_SECRET)
    try:
        auth = urlsplit(await oauth.start())
        query = {key: value[0] for key, value in parse_qs(auth.query).items()}
        state, redirect = query["state"], query["redirect_uri"]
        assert (auth.scheme, auth.netloc, auth.path) == ("https", "accounts.google.com", "/o/oauth2/v2/auth")
        assert query["scope"] == SCOPE and query["client_id"] == CLIENT_ID
        assert query["access_type"] == "offline" and query["response_type"] == "code"
        assert query["code_challenge_method"] == "S256" and CLIENT_SECRET not in auth.geturl()
        assert not fake_http.sent and oauth.status == "authorizing"
        for attempt in ({"state": "wrong"}, {"state": [state, state]}, {"state": state, "host": "evil.test"},
                        {"state": state, "target": "/wrong"}):
            rejected = await callback(redirect, code=CODE, **attempt)
            assert rejected.startswith(b"HTTP/1.1 400") and CODE.encode() not in rejected
        assert not fake_http.sent and oauth.status == "authorizing"
        fake_http.responses.append(token(refresh=REFRESH))
        accepted = await callback(redirect, state=state, code=CODE)
        assert accepted.startswith(b"HTTP/1.1 200") and b"Cache-Control: no-store" in accepted
        method, path, _, fields, _ = next(sent(fake_http))
        assert (method, path) == ("POST", "/token")
        verifier = fields.pop("code_verifier")[0]
        digest = urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
        assert query["code_challenge"] == digest and state != verifier and 43 <= len(verifier) <= 128
        assert fields == {"grant_type": ["authorization_code"], "code": [CODE], "redirect_uri": [redirect],
                          "client_id": [CLIENT_ID], "client_secret": [CLIENT_SECRET]}
        with pytest.raises(OSError):
            await callback(redirect, state=state, code=CODE)
        store = CredentialStore(directory)
        assert oauth.status == "authorized" and store.load().refresh == REFRESH
        assert all(secret.encode() not in store.path.read_bytes() for secret in (ACCESS, CODE, CLIENT_ID, CLIENT_SECRET))
        assert await oauth.revoke() and oauth.status == "unauthorized" and not store.path.exists()
        assert len(list(sent(fake_http))) == 1  # Local revocation never calls Google.
    finally:
        await oauth.close()


async def test_consent_expiry_and_denial(directory, fake_http, monkeypatch):
    oauth = GmailOAuth(directory, CLIENT_ID, CLIENT_SECRET)
    monkeypatch.setattr(gmail_oauth, "AUTH_TIMEOUT", 0.02)
    try:
        await oauth.start()
        await asyncio.sleep(0.05)
        assert oauth.status == "unauthorized"
        monkeypatch.setattr(gmail_oauth, "AUTH_TIMEOUT", 300)
        query = {key: value[0] for key, value in parse_qs(urlsplit(await oauth.start()).query).items()}
        result = await callback(query["redirect_uri"], state=query["state"], error="access_denied")
        assert result.startswith(b"HTTP/1.1 400") and b"access_denied" not in result
        assert oauth.status == "unauthorized" and not fake_http.sent
    finally:
        await oauth.close()


async def test_token_refresh_expiry_401_retry_and_invalid_grant(authorized, repo, fake_http, directory, monkeypatch):
    oauth, source = authorized
    clock = [1000]
    monkeypatch.setattr(gmail_oauth, "monotonic", lambda: clock[0])
    rotated = "offline-rotated-refresh-token"
    fake_http.responses.extend([token(expires=120), wire(), profile("10"), token(SECOND, refresh=rotated),
                                wire(status=401), wire({"error": "invalid_grant", "error_description": REFRESH},
                                                      status=400)])
    await source.poll(repo, now=NOW)
    assert repo.mail_poll_state().history_id == "10"
    clock[0] += 90
    assert await source.poll(repo, now=at(60)) == []
    requests = list(sent(fake_http))
    assert requests[3][3]["refresh_token"] == [REFRESH]
    assert requests[4][1].endswith("/history") and f"Bearer {SECOND}" in requests[4][4]
    assert requests[5][3]["refresh_token"] == [rotated]
    assert oauth.status == "reauthorization_required" and not CredentialStore(directory).path.exists()
    assert repo.mail_poll_state().history_id == "10" and not source.due(repo, at(999))


@pytest.mark.parametrize("retry_status", [200, 401])
async def test_unexpired_401_forces_one_refresh_and_retry(authorized, repo, fake_http, retry_status):
    oauth, source = authorized
    fake_http.responses.extend([token(), wire(), profile("10"), wire(status=401), token(SECOND),
                                history("12") if retry_status == 200 else wire(status=401)])
    await source.poll(repo, now=NOW)
    await source.poll(repo, now=at(60))
    requests = list(sent(fake_http))
    assert f"Bearer {ACCESS}" in requests[3][4] and f"Bearer {SECOND}" in requests[5][4]
    assert requests[3][1:3] == requests[5][1:3] and requests[4][3]["grant_type"] == ["refresh_token"]
    assert repo.mail_poll_state().history_id == ("12" if retry_status == 200 else "10")
    assert oauth.status == ("authorized" if retry_status == 200 else "reauthorization_required")


async def test_metadata_baseline_history_pagination_dedup_restart_and_inbox(authorized, tmp_path, fake_http, directory):
    _, source = authorized
    db = tmp_path / "gmail.db"
    snippet = "hello\x00\n\x85\u202e" + "x" * 500
    fake_http.responses.extend([
        token(), wire({"messages": [{"id": "existing"}]}), profile("100"),
        history("111", "m1", page="p+/2"), history("112", "m1", "gone"),
        message("m1", snippet=snippet), wire(status=404), token(SECOND),
        history("115", "m1", "m2"), message("m1"), message("m2"),
    ])
    with closing(Repository(db)) as repo:
        assert await source.poll(repo, now=NOW) == []
        assert repo.mail_poll_state().status == "baseline" and not repo.source_events()
        assert await source.poll(repo, now=at(59)) == []
        first, = await source.poll(repo, now=at(60))
        assert first.source == "email" and first.external_id == "m1"
        assert first.payload["body"].startswith("hello    x") and len(first.payload["body"]) == SNIPPET_LIMIT
        assert first.payload["author"] == "Sender <me@example.test>" and first.payload["title"] == "Subject"
        assert first.payload["url"] == "https://mail.google.com/mail/u/0/#inbox/thread_42"
        inbox, = [event for event in repo.events() if event.kind == "external.inbox_pending"]
        assert inbox.trust == "untrusted"
        assert repo.mail_poll_state().history_id == "112"
    replacement = GmailOAuth(directory, CLIENT_ID, CLIENT_SECRET)
    try:
        with closing(Repository(db)) as repo:
            resumed = MailboxSource(GmailProvider(replacement))
            assert not await resumed.poll(repo, now=at(119))
            new, = await resumed.poll(repo, now=at(120))
            assert new.external_id == "m2" and len(repo.source_events()) == 2
            assert repo.mail_poll_state().history_id == "115"
            assert "do not store the full body" not in "\n".join(repo.connection.iterdump())
            app = create_app()
            app.state.repo = repo
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1") as client:
                assert (await client.get("/inbox")).json()["external_events"][0]["url"] == first.payload["url"]
    finally:
        await replacement.close()
    requests = list(sent(fake_http))
    assert requests[1][2] == {"maxResults": ["1"], "fields": ["messages(id)"]}
    assert requests[2][2] == {"fields": ["historyId"]}
    assert requests[3][2]["startHistoryId"] == ["100"] and requests[3][2]["historyTypes"] == ["messageAdded"]
    assert requests[4][2]["pageToken"] == ["p+/2"] and requests[8][2]["startHistoryId"] == ["112"]
    metadata = requests[5][2]
    assert metadata["format"] == ["metadata"] and metadata["metadataHeaders"] == ["From", "To", "Subject", "Date"]
    assert metadata["fields"] == ["id,threadId,labelIds,snippet,internalDate,payload(headers(name,value))"]
    assert all(method == "GET" or path == "/token" for method, path, *_ in requests)


async def test_history_404_discards_partial_pages_and_only_rebaselines(authorized, repo, fake_http):
    _, source = authorized
    fake_http.responses.extend([token(), wire(), profile("10"), history("20", "partial", page="more"),
                                wire(status=404), wire({"messages": [{"id": "already-there"}]}), profile("30"),
                                history("31", "later"), message("later")])
    await source.poll(repo, now=NOW)
    assert await source.poll(repo, now=at(60)) == [] and not repo.source_events()
    assert repo.mail_poll_state().status == "rebaselined" and repo.mail_poll_state().history_id == "30"
    later, = await source.poll(repo, now=at(120))
    assert later.external_id == "later"
    assert [path.split("/")[-1] for _, path, *_ in sent(fake_http)] == [
        "token", "messages", "profile", "history", "history", "messages", "profile", "history", "later"]


async def test_partial_metadata_failure_keeps_cursor_and_deduplicates_recovery(authorized, repo, fake_http):
    _, source = authorized
    fake_http.responses.extend([token(), wire(), profile("10"), history("11", "first", "second"),
                                message("first"), wire(status=503), history("12", "first", "second"),
                                message("first"), message("second")])
    await source.poll(repo, now=NOW)
    first, = await source.poll(repo, now=at(60))
    assert first.external_id == "first" and repo.mail_poll_state().history_id == "10"
    second, = await source.poll(repo, now=at(120))
    assert second.external_id == "second" and repo.mail_poll_state().history_id == "12"
    assert len(repo.source_events()) == 2
    assert [query["startHistoryId"] for _, path, query, *_ in sent(fake_http)
            if path.endswith("/history")] == [["10"], ["10"]]


async def test_reauthorization_gets_fresh_cursor_and_rejects_broader_scope(authorized, repo, fake_http):
    oauth, source = authorized
    fake_http.responses.extend([token(), wire(), profile("100"),
                                token(refresh=REFRESH, scope=SCOPE + " https://mail.google.com/"),
                                token(refresh=REFRESH), wire({"messages": [{"id": "other-account"}]}), profile("2")])
    await source.poll(repo, now=NOW)
    assert await oauth.revoke()
    for expected in (502, 200):
        query = parse_qs(urlsplit(await oauth.start()).query)
        result = await callback(query["redirect_uri"][0], state=query["state"][0], code=CODE)
        assert result.startswith(f"HTTP/1.1 {expected}".encode())
        if expected == 502:
            assert oauth.status == "authorization_failed" and oauth.credential_id is None
    assert source.status(repo, oauth.status)["status"] == "idle"
    assert await source.poll(repo, now=at(60)) == [] and not repo.source_events()
    assert repo.mail_poll_state().credential_id != KEY and repo.mail_poll_state().history_id == "2"
    assert not any(path.endswith("/history") for _, path, *_ in sent(fake_http))


async def test_retry_after_is_floor_on_exponential_backoff_and_resets(authorized, repo, fake_http):
    _, source = authorized
    fake_http.responses.extend([token(), wire(status=429, headers=[("Retry-After", "150")]),
                                wire({"error": {"errors": [{"reason": "rateLimitExceeded"}]}}, status=403,
                                     headers=[("Retry-After", "2")]),
                                wire(status=503, headers=[("Retry-After", format_datetime(at(550), usegmt=True))]),
                                wire(), profile("10"), wire(status=500)])
    for start, deadline, failures, status, code in [(0, 150, 1, "backoff", 429), (150, 270, 2, "backoff", 403),
                                                    (270, 550, 3, "backoff", 503), (550, 610, 0, "baseline", 200),
                                                    (610, 670, 1, "backoff", 500)]:
        assert await source.poll(repo, now=at(start)) == []
        saved = repo.mail_poll_state()
        assert (saved.next_poll_at, saved.failures, saved.status, saved.http_status) == (at(deadline), failures, status, code)
        assert not source.due(repo, at(deadline - 1))


async def test_unconfigured_scheduler_silent_and_routes_require_local_user(directory, repo, fake_http, caplog):
    oauth = GmailOAuth.from_env(directory)
    app = create_app()
    scheduler = Scheduler(repo)
    scheduler.mail_source = MailboxSource(GmailProvider(oauth))
    app.state.repo, app.state.scheduler, app.state.mail_oauth = repo, scheduler, oauth
    try:
        with caplog.at_level(logging.DEBUG):
            scheduler.tick(NOW)
        assert not caplog.records and not fake_http.sent and not scheduler._source_polls and not directory.exists()
        transport = httpx.ASGITransport(app=app, client=("127.0.0.1", 8899))
        async with httpx.AsyncClient(transport=transport, base_url="http://127.0.0.1") as client:
            status = await client.get("/sources/mail/status")
            assert status.json() == {"enabled": False, "status": "disabled", "authorization": "unconfigured"}
            assert (await client.post("/sources/mail/authorize")).status_code == 409
            assert (await client.post("/sources/mail/revoke", headers={"Origin": "https://evil.test"})).status_code == 403
            assert (await client.get("http://evil.test/sources/mail/status")).status_code == 403
    finally:
        await scheduler.close()
        await oauth.close()


async def test_routes_env_consumption_and_shared_scheduler_slot(directory, repo, fake_http, monkeypatch):
    monkeypatch.setenv(CLIENT_ID_ENV, CLIENT_ID)
    monkeypatch.setenv(CLIENT_SECRET_ENV, CLIENT_SECRET)
    oauth = GmailOAuth.from_env(directory)
    assert not {CLIENT_ID_ENV, CLIENT_SECRET_ENV} & os.environ.keys()
    app = create_app()
    scheduler = Scheduler(repo)
    scheduler.mail_source = MailboxSource(GmailProvider(oauth))
    app.state.repo, app.state.scheduler, app.state.mail_oauth = repo, scheduler, oauth
    try:
        transport = httpx.ASGITransport(app=app, client=("127.0.0.1", 8899))
        async with httpx.AsyncClient(transport=transport, base_url="http://127.0.0.1") as client:
            issued = await client.post("/sources/mail/authorize")
            assert issued.status_code == 200 and issued.headers["Cache-Control"] == "no-store"
            assert CLIENT_SECRET not in issued.text and not fake_http.sent
            query = parse_qs(urlsplit(issued.json()["authorization_url"]).query)
            fake_http.responses.extend([token(refresh=REFRESH), wire(), profile("10")])
            assert (await callback(query["redirect_uri"][0], state=query["state"][0], code=CODE)).startswith(b"HTTP/1.1 200")
            scheduler.tick(NOW)
            assert list(scheduler._source_polls) == [("email", "gmail")]
            scheduler.tick(NOW)
            await asyncio.gather(*scheduler._source_polls.values())
            status = (await client.get("/sources/mail/status")).json()
            assert status["status"] == "baseline" and status["authorization"] == "authorized"
            assert (await client.post("/sources/mail/revoke")).json() == {"revoked": True}
            scheduler.tick(at(120))
            assert not scheduler._source_polls and len(list(sent(fake_http))) == 3
    finally:
        await scheduler.close()
        await oauth.close()


async def test_secrets_not_in_status_exceptions_logs_or_database(authorized, repo, fake_http, caplog, monkeypatch):
    oauth, source = authorized
    fake_http.responses.extend([token(), wire(), profile("1"), history("2", "unsafe"),
                                message("unsafe", sender=REFRESH, subject=CLIENT_SECRET,
                                        snippet=f"{ACCESS} {CLIENT_ID}")])
    await source.poll(repo, now=NOW)
    record, = await source.poll(repo, now=at(60))
    assert record.payload["body"] == "[redacted] [redacted]"
    assert record.payload["author"] == record.payload["title"] == "[redacted]"

    def echo(*args, **kwargs):
        raise OSError(" ".join((CLIENT_SECRET, REFRESH, ACCESS)))

    monkeypatch.setattr(gmail_http, "fetch_authenticated", echo)
    with caplog.at_level(logging.DEBUG):
        await source.poll(repo, now=at(120))
        with pytest.raises(gmail_http.MailRequestError) as fail:
            await gmail_http.gmail_get("/profile", {"fields": "historyId"}, ACCESS)
    assert fail.value.__context__ is None
    inspection = "\n".join([caplog.text, str(fail.value), repr(source.status(repo, oauth.status)),
                            record.model_dump_json(), *repo.connection.iterdump()])
    assert all(value not in inspection for value in (CLIENT_ID, CLIENT_SECRET, ACCESS, REFRESH))


async def test_token_request_never_follows_redirect(authorized, repo, fake_http):
    _, source = authorized
    fake_http.responses.append(wire(status=307, headers=[("Location", "https://evil.test/token")]))
    assert await source.poll(repo, now=NOW) == []
    assert repo.mail_poll_state().status == "failed"
    assert fake_http.resolved == [("oauth2.googleapis.com", 443)] and len(list(sent(fake_http))) == 1


def test_migration_27_preserves_p4_rows(tmp_path, monkeypatch):
    db = tmp_path / "upgrade.db"
    with monkeypatch.context() as patch:
        patch.setattr(schema, "MIGRATIONS", schema.MIGRATIONS[:26])
        with closing(Repository(db)) as repo:
            repo.connection.execute("INSERT INTO browser_connectors VALUES ('test.example', '2026-01-02', 'test', 'logged_in')")
            repo.connection.commit()
    with closing(Repository(db)) as repo:
        assert repo.connection.execute("SELECT max(version) FROM schema_version").fetchone()[0] == len(schema.MIGRATIONS)
        assert repo.connection.execute("SELECT site FROM browser_connectors").fetchone()[0] == "test.example"
        assert repo.mail_poll_state().history_id is None


def test_refresh_file_current_user_only(directory):
    store = CredentialStore(directory)
    store.save(Credential(KEY, REFRESH))
    assert store.load() == Credential(KEY, REFRESH)
    if os.name == "nt":
        env = {**os.environ, "P5_ACL_DIR": str(directory), "P5_ACL_FILE": str(store.path)}
        # Inspect actual DACLs, not just Windows' POSIX-emulated mode bits.
        check = subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", """
$sid = [Security.Principal.WindowsIdentity]::GetCurrent().User.Value
foreach ($path in @($env:P5_ACL_DIR, $env:P5_ACL_FILE)) {
    $acl = Get-Acl -LiteralPath $path
    $rules = @($acl.GetAccessRules($true, $true, [Security.Principal.SecurityIdentifier]))
    if (!$acl.AreAccessRulesProtected -or $rules.Count -ne 1 -or
        $rules[0].IdentityReference.Value -ne $sid -or $rules[0].IsInherited -or
        $rules[0].AccessControlType -ne 'Allow') { exit 1 }
}
"""], env=env, capture_output=True, timeout=15, check=False)
        assert check.returncode == 0, check.stderr.decode(errors="replace")
    else:
        assert stat.S_IMODE(directory.stat().st_mode) == 0o700
        assert stat.S_IMODE(store.path.stat().st_mode) == 0o600


async def test_local_cancel_closes_pending_oauth_and_refreshes_status(directory, repo, fake_http):
    oauth = GmailOAuth(directory, CLIENT_ID, CLIENT_SECRET)
    app = create_app()
    scheduler = Scheduler(repo)
    scheduler.mail_source = MailboxSource(GmailProvider(oauth))
    app.state.repo, app.state.scheduler, app.state.mail_oauth = repo, scheduler, oauth
    transport = httpx.ASGITransport(app=app, client=("127.0.0.1", 8899))
    try:
        async with httpx.AsyncClient(transport=transport, base_url="http://127.0.0.1") as client:
            issued = await client.post("/sources/mail/authorize")
            query = parse_qs(urlsplit(issued.json()["authorization_url"]).query)
            assert (await client.get("/sources/mail/status")).json()["authorization"] == "authorizing"
            assert (await client.post("/sources/mail/revoke")).json() == {"revoked": True}
            assert (await client.get("/sources/mail/status")).json()["authorization"] == "unauthorized"
            with pytest.raises(OSError):
                await callback(query["redirect_uri"][0], state=query["state"][0], code=CODE)
            assert not fake_http.sent and not directory.exists()
    finally:
        await scheduler.close()
        await oauth.close()


async def test_revoke_while_screening_prevents_pending_mail_delivery(authorized, repo, fake_http):
    from test_task28_d import _screening_rule

    oauth, source = authorized
    _screening_rule(repo, source="email", include=["Subject"])
    fake_http.responses.extend([token(), wire(), profile("10"), history("11", "new_mail"), message("new_mail")])
    await source.poll(repo, now=NOW)
    entered, release = asyncio.Event(), asyncio.Event()

    class Judge:
        async def screen(self, event, candidates):
            assert event.external_id == "new_mail" and len(candidates) == 1
            entered.set()
            await release.wait()
            return frozenset({1})

    polling = asyncio.create_task(source.poll(repo, now=at(120), judge=Judge()))
    try:
        await asyncio.wait_for(entered.wait(), 5)
        assert await oauth.revoke()
    finally:
        release.set()
        delivered = await asyncio.wait_for(polling, 5)
    assert not delivered and source.status(repo, oauth.status)["enabled"] is False
    assert repo.mail_poll_state().history_id == "10"
    receipt, = repo.source_events()
    assert receipt.stage == "ignored" and receipt.verdict == "source authorization ended before delivery"
    assert not repo.external_inbox(receipt.id)
    assert not any(event.kind == "automation.fired" for event in repo.events())
